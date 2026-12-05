"""Shared REST metadata transport for GitHub reads."""

from collections import OrderedDict
from copy import deepcopy
import hashlib
import json
import logging
import math
import re
import threading
import time
from urllib.parse import urlsplit

import requests

API = "https://api.github.com"
_MAX_METADATA_BYTES = 2 * 1024 * 1024
_FETCH_SLOTS = threading.BoundedSemaphore(2)
_RATE_LOCK = threading.Lock()
_rate_pause_until = 0.0
_token_pauses = {}
_VALIDATOR_LOCK = threading.Lock()
_validators = OrderedDict()
_LOG = logging.getLogger(__name__)


class GitHubMetadataError(ValueError):
    """An upstream metadata failure with a user-facing message."""

    def __init__(self):
        super().__init__("Update check failed")


class GitHubMetadataRateLimited(GitHubMetadataError):
    """A confirmed upstream rate limit with a server-provided retry time."""

    def __init__(self, retry_after):
        super().__init__()
        self.retry_after = max(1, math.ceil(retry_after))

class GitHubMetadataBusy(ValueError):
    """A temporary local fetch limit, distinct from a GitHub response."""


def _github_failure(url, reason, response=None):
    headers = getattr(response, "headers", {}) or {}
    path = urlsplit(url).path
    parts = path.split("/", 4)
    repository = "/".join(parts[2:4]) if len(parts) >= 4 and parts[1] == "repos" else "-"
    operation = "/" + parts[4] if repository != "-" and len(parts) == 5 else path

    def rate_field(name):
        value = headers.get(name, "")
        return value if isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value) else "-"

    _LOG.warning(
        "GitHub metadata lookup failed repository=%s operation=%s status=%s reason=%s "
        "rate_limit_remaining=%s rate_limit_reset=%s retry_after=%s",
        repository, operation, getattr(response, "status_code", "-"), reason,
        rate_field("X-RateLimit-Remaining"), rate_field("X-RateLimit-Reset"),
        rate_field("Retry-After"),
    )
    return GitHubMetadataError()


def _observe_rate_limit(response, credential, *, secondary=False):
    """Pause new metadata calls for GitHub's stated quota window."""
    global _rate_pause_until
    headers = getattr(response, "headers", {}) or {}

    def seconds(header):
        value = headers.get(header, "")
        return int(value) if isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value) else 0

    exhausted = headers.get("X-RateLimit-Remaining") == "0"
    retry_after = seconds("Retry-After")
    if not (exhausted or response.status_code == 429 or
            response.status_code == 403 and (retry_after or secondary)):
        return
    reset = seconds("X-RateLimit-Reset") - time.time() if exhausted else 0
    wait = max(retry_after, reset)
    with _RATE_LOCK:
        now = time.monotonic()
        until = now + (wait if wait > 0 else 60)
        if credential is None:
            _rate_pause_until = max(_rate_pause_until, until)
        else:
            expired = [key for key, end in _token_pauses.items() if end <= now]
            for key in expired:
                del _token_pauses[key]
            _token_pauses[credential] = max(_token_pauses.get(credential, 0), until)
    if response.status_code in (403, 429):
        return GitHubMetadataRateLimited(until - now)
    return None


def _pause_remaining(credential):
    with _RATE_LOCK:
        deadline = _rate_pause_until if credential is None else _token_pauses.get(credential, 0)
    return deadline - time.monotonic()


def _secondary_limit(payload):
    if not isinstance(payload, dict):
        return False
    return "secondary rate limit" in str(payload.get("message", "")).lower()


def _remember_validator(key, response, payload, *, size):
    headers = getattr(response, "headers", {}) or {}
    etag = headers.get("ETag")
    with _VALIDATOR_LOCK:
        if (size > _MAX_METADATA_BYTES or "no-store" in headers.get("Cache-Control", "").lower() or
                not isinstance(etag, str) or not 0 < len(etag) < 512 or "\r" in etag or "\n" in etag):
            _validators.pop(key, None)
            return
        _validators[key] = (etag, deepcopy(payload))
        _validators.move_to_end(key)
        while len(_validators) > 24:
            _validators.popitem(last=False)


def _conditional(key, headers):
    with _VALIDATOR_LOCK:
        cached = _validators.get(key)
    headers.pop("If-None-Match", None)
    if cached is not None:
        headers["If-None-Match"] = cached[0]
    return cached


def _request_details(url, supplied_headers):
    """Restrict destinations and keep representations and credentials separate."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != "api.github.com" or not parsed.path or parsed.fragment:
        raise ValueError("Expected a GitHub API metadata URL")
    headers = requests.structures.CaseInsensitiveDict({
        "Accept": "application/vnd.github+json", "User-Agent": "ROMarr",
    })
    headers.update(supplied_headers or {})
    token = headers.get("Authorization", "").removeprefix("Bearer ")
    credential = hashlib.sha256(token.encode()).digest() if token else None
    return headers, (credential, url, headers["Accept"], headers.get("X-GitHub-Api-Version", ""))


def request_response(url, *, timeout=10, headers=None):
    """Get GitHub metadata for callers that handle HTTP statuses themselves."""
    headers, key = _request_details(url, headers)
    credential = key[0]
    if not _FETCH_SLOTS.acquire(blocking=False):
        raise GitHubMetadataBusy("Another update metadata check is running; retry shortly")
    try:
        paused = _pause_remaining(credential)
        if paused > 0:
            raise GitHubMetadataRateLimited(paused)
        cached = _conditional(key, headers)
        response = requests.get(url, timeout=timeout, headers=headers, allow_redirects=False)
        limited = _observe_rate_limit(response, credential)
        if limited is None and response.status_code == 403:
            try:
                secondary = _secondary_limit(response.json())
            except (ValueError, AttributeError):
                secondary = False
            if secondary:
                limited = _observe_rate_limit(response, credential, secondary=True)
        if limited is not None:
            _github_failure(url, "rate_limited", response)
            raise limited
        if response.status_code == 304 and cached is not None:
            cached_response = requests.Response()
            cached_response.status_code = 200
            cached_response.url = url
            cached_response._content = json.dumps(cached[1]).encode()
            return cached_response
        if response.status_code == 200:
            response_headers = getattr(response, "headers", {}) or {}
            size = len(response.content) if isinstance(response, requests.Response) else 0
            if response_headers.get("ETag") and size <= _MAX_METADATA_BYTES:
                try:
                    payload = response.json()
                except ValueError:
                    pass
                else:
                    _remember_validator(key, response, payload, size=size)
            else:
                with _VALIDATOR_LOCK:
                    _validators.pop(key, None)
        return response
    finally:
        _FETCH_SLOTS.release()


def read_json(url, *, timeout=10, headers=None):
    """Read bounded JSON metadata, revalidating any saved response with GitHub."""
    headers, key = _request_details(url, headers)
    credential = key[0]
    if not _FETCH_SLOTS.acquire(blocking=False):
        raise GitHubMetadataBusy("Another GitHub metadata request is running")
    try:
        paused = _pause_remaining(credential)
        if paused > 0:
            raise GitHubMetadataRateLimited(paused)
        cached = _conditional(key, headers)
        with requests.get(url, headers=headers, timeout=timeout, stream=True, allow_redirects=False) as response:
            limited = _observe_rate_limit(response, credential)
            if limited is not None:
                _github_failure(url, "rate_limited", response)
                raise limited
            if response.status_code == 304 and cached is not None:
                return deepcopy(cached[1])
            if response.status_code not in (200, 403):
                raise _github_failure(url, "http_error", response)
            raw = bytearray()
            for chunk in response.iter_content(65536):
                raw.extend(chunk)
                if len(raw) > _MAX_METADATA_BYTES:
                    raise _github_failure(url, "response_too_large", response)
            try:
                payload = json.loads(raw)
            except (ValueError, UnicodeError) as exc:
                raise _github_failure(url, type(exc).__name__, response) from None
            if response.status_code == 403:
                if _secondary_limit(payload):
                    limited = _observe_rate_limit(response, credential, secondary=True)
                    _github_failure(url, "rate_limited", response)
                    raise limited
                raise _github_failure(url, "request_denied", response)
            _remember_validator(key, response, payload, size=len(raw))
            return payload
    except requests.RequestException as exc:
        raise _github_failure(url, type(exc).__name__) from None
    finally:
        _FETCH_SLOTS.release()
