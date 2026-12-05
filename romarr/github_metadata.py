"""Shared REST metadata transport for GitHub reads."""

from collections import OrderedDict
from concurrent.futures import Future
from contextvars import copy_context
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
from urllib3.exceptions import HTTPError as Urllib3HTTPError

API = "https://api.github.com"
_API_VERSION = "2022-11-28"
_MAX_METADATA_BYTES = 2 * 1024 * 1024
_FETCH_SLOT = threading.Lock()
_SECONDARY_MIN_DELAY = 60
_SECONDARY_MAX_DELAY = 15 * 60
_RATE_LOCK = threading.Lock()
_rate_pause_until = 0.0
_token_pauses = {}
_secondary_backoff = OrderedDict()
_VALIDATOR_LOCK = threading.Lock()
_validators = OrderedDict()
_LOG = logging.getLogger(__name__)


class GitHubMetadataError(ValueError):
    """An upstream metadata failure with a user-facing message."""

    def __init__(self):
        super().__init__("Update check failed")


class GitHubMetadataRateLimited(GitHubMetadataError):
    """A confirmed upstream rate limit with a retry time in seconds."""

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
    status = response.status_code
    secondary = secondary or (
        not exhausted and (status == 429 or status == 403 and retry_after > 0)
    )
    if not (exhausted or secondary):
        if status in (200, 304):
            with _RATE_LOCK:
                _secondary_backoff.pop(credential, None)
        return None

    reset = seconds("X-RateLimit-Reset") - time.time() if exhausted else 0
    wait = max(retry_after, reset)
    with _RATE_LOCK:
        now = time.monotonic()
        if secondary:
            previous_delay, expires = _secondary_backoff.get(credential, (0, 0))
            if expires <= now:
                previous_delay = 0
            minimum = min(_SECONDARY_MAX_DELAY, max(_SECONDARY_MIN_DELAY, 2 * previous_delay))
            if previous_delay or not wait:
                wait = max(wait, minimum)
            _secondary_backoff[credential] = (minimum, now + wait + _SECONDARY_MAX_DELAY)
            _secondary_backoff.move_to_end(credential)
            while len(_secondary_backoff) > 128:
                _secondary_backoff.popitem(last=False)
        until = now + (wait if wait > 0 else _SECONDARY_MIN_DELAY)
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
        _validators[key] = (etag, deepcopy(payload), headers.get("Link"))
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
        "X-GitHub-Api-Version": _API_VERSION, "Accept-Encoding": "identity",
    })
    headers.update(supplied_headers or {})
    token = headers.get("Authorization", "").removeprefix("Bearer ")
    credential = hashlib.sha256(token.encode()).digest() if token else None
    return headers, (credential, url, headers["Accept"], headers["X-GitHub-Api-Version"])


def _run_request(url, timeout, read):
    """Bound caller wait and keep the slot until the transport has closed."""
    deadline = time.monotonic() + timeout
    if not _FETCH_SLOT.acquire(blocking=False):
        raise GitHubMetadataBusy("Another GitHub metadata check is running")
    result = Future()

    def run():
        try:
            value = read(deadline)
        except BaseException as exc:
            _FETCH_SLOT.release()
            result.set_exception(exc)
        else:
            _FETCH_SLOT.release()
            result.set_result(value)

    try:
        context = copy_context()
        threading.Thread(target=context.run, args=(run,), name="romarr-github-metadata", daemon=True).start()
    except RuntimeError:
        _FETCH_SLOT.release()
        raise
    try:
        return result.result(timeout=max(0, deadline - time.monotonic()))
    except TimeoutError:
        raise _github_failure(url, "deadline_exceeded") from None


def _remaining(url, deadline, response=None):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _github_failure(url, "deadline_exceeded", response)
    return remaining


def _read_body(url, response, deadline):
    """Read partial chunks so a slow response cannot hide inside a full buffer."""
    raw = bytearray()
    read_partial = getattr(getattr(response, "raw", None), "read1", None)
    if read_partial is None:
        chunks = iter(response.iter_content(1))
    else:
        chunks = iter(lambda: read_partial(65536, decode_content=True), b"")
    while True:
        _remaining(url, deadline, response)
        chunk = next(chunks, None)
        if chunk is None:
            break
        raw.extend(chunk)
        if len(raw) > _MAX_METADATA_BYTES:
            raise _github_failure(url, "response_too_large", response)
    _remaining(url, deadline, response)
    return bytes(raw)


def _fetch_response(url, deadline, headers):
    return requests.get(url, timeout=_remaining(url, deadline), headers=headers,
                        stream=True, allow_redirects=False)


def _request_response(url, deadline, headers, key):
    credential = key[0]
    paused = _pause_remaining(credential)
    if paused > 0:
        raise GitHubMetadataRateLimited(paused)
    cached = _conditional(key, headers)
    response = _fetch_response(url, deadline, headers)
    try:
        limited = _observe_rate_limit(response, credential)
        _remaining(url, deadline, response)
        if limited is None and response.status_code in (200, 403):
            if isinstance(response, requests.Response) and response._content is False:
                response._content = _read_body(url, response, deadline)
                response._content_consumed = True
            if response.status_code == 403:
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
            cached_response.headers["ETag"] = response.headers.get("ETag", cached[0])
            link = response.headers.get("Link", cached[2])
            if link is not None:
                cached_response.headers["Link"] = link
            cached_response.encoding = "utf-8"
            cached_response._content = json.dumps(cached[1]).encode()
            cached_response._content_consumed = True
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
        if isinstance(response, requests.Response):
            response.close()


def request_response(url, *, timeout=10, headers=None):
    """Get bounded GitHub metadata for callers that handle HTTP statuses."""
    headers, key = _request_details(url, headers)
    try:
        return _run_request(url, timeout, lambda deadline: _request_response(url, deadline, headers, key))
    except (requests.RequestException, Urllib3HTTPError) as exc:
        raise _github_failure(url, type(exc).__name__) from None


def _read_json(url, deadline, headers, key):
    credential = key[0]
    paused = _pause_remaining(credential)
    if paused > 0:
        raise GitHubMetadataRateLimited(paused)
    cached = _conditional(key, headers)
    with _fetch_response(url, deadline, headers) as response:
        limited = _observe_rate_limit(response, credential)
        _remaining(url, deadline, response)
        if limited is not None:
            _github_failure(url, "rate_limited", response)
            raise limited
        if response.status_code == 304 and cached is not None:
            return deepcopy(cached[1])
        if response.status_code not in (200, 403):
            raise _github_failure(url, "http_error", response)
        raw = _read_body(url, response, deadline)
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


def read_json(url, *, timeout=10, headers=None):
    """Read bounded JSON metadata, revalidating any saved response with GitHub."""
    headers, key = _request_details(url, headers)
    try:
        return _run_request(url, timeout, lambda deadline: _read_json(url, deadline, headers, key))
    except (requests.RequestException, Urllib3HTTPError) as exc:
        raise _github_failure(url, type(exc).__name__) from None
