"""Bounded REST metadata transport for GitHub and public HTTPS reads."""

from collections import OrderedDict
from concurrent.futures import Future, wait
from contextvars import ContextVar, copy_context
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
import time
from typing import NamedTuple
from urllib.parse import urljoin, urlsplit

import requests
from urllib3.connection import HTTPSConnection
from urllib3.connectionpool import HTTPSConnectionPool
from urllib3.exceptions import HTTPError as Urllib3HTTPError

API = "https://api.github.com"
_API_VERSION = "2022-11-28"
_MAX_METADATA_BYTES = 2 * 1024 * 1024
_MAX_REDIRECTS = 3
_WORKER_PATH = Path(__file__).resolve()
_RESPONSE_HEADERS = ("Cache-Control", "Content-Type", "ETag", "Link", "Retry-After",
                     "X-RateLimit-Remaining", "X-RateLimit-Reset")
_FETCH_SLOT = threading.Lock()
_RESOLVER_LOCK = threading.Lock()
_resolving = None
_SECONDARY_MIN_DELAY = 60
_SECONDARY_MAX_DELAY = 15 * 60
_RATE_LOCK = threading.Lock()
_rate_pause_until = 0.0
_token_pauses = {}
# Preserve a limited request's backoff across successful reads of other URLs.
_secondary_backoff = OrderedDict()
_VALIDATOR_LOCK = threading.Lock()
_validators = OrderedDict()
_ANDROID_OBSERVATION = ContextVar("github_metadata_android_observation", default=None)
_LOG = logging.getLogger(__name__)


class GitHubMetadataError(ValueError):
    """An upstream metadata failure with a user-facing message."""

    def __init__(self, reason="request_failed", message=None, *, status_code=None):
        super().__init__(message or ("GitHub denied the update check (HTTP 403)"
                                    if reason == "request_denied" else "Update check failed"))
        self.reason = reason
        self.status_code = status_code


class GitHubMetadataRateLimited(GitHubMetadataError):
    """A confirmed upstream rate limit with a retry time in seconds."""

    status_message = "GitHub rate limit reached."

    def __init__(self, retry_after):
        self.retry_after = max(1, math.ceil(retry_after))
        wait = (f"{self.retry_after} sec" if self.retry_after < 60
                else f"{math.ceil(self.retry_after / 60)} min")
        super().__init__("rate_limited", f"GitHub rate limit · Retry in {wait}")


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
    return GitHubMetadataError(reason, status_code=getattr(response, "status_code", None))


def _observe_rate_limit(response, key, *, secondary=False):
    """Pause new metadata calls for GitHub's stated quota window."""
    global _rate_pause_until
    headers = getattr(response, "headers", {}) or {}
    credential = key[0]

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
                _secondary_backoff.pop(key, None)
        return None

    reset = seconds("X-RateLimit-Reset") - time.time() if exhausted else 0
    wait = max(retry_after, reset)
    with _RATE_LOCK:
        now = time.monotonic()
        if secondary:
            previous_delay, expires = _secondary_backoff.get(key, (0, 0))
            if expires <= now:
                previous_delay = 0
            minimum = min(_SECONDARY_MAX_DELAY, max(_SECONDARY_MIN_DELAY, 2 * previous_delay))
            if previous_delay or not wait:
                wait = max(wait, minimum)
            _secondary_backoff[key] = (minimum, now + wait + _SECONDARY_MAX_DELAY)
            _secondary_backoff.move_to_end(key)
            while len(_secondary_backoff) > 128:
                _secondary_backoff.popitem(last=False)
        delay = wait if wait > 0 else _SECONDARY_MIN_DELAY
        until = now + delay
        if credential is None:
            _rate_pause_until = max(_rate_pause_until, until)
        else:
            expired = [key for key, end in _token_pauses.items() if end <= now]
            for key in expired:
                del _token_pauses[key]
            _token_pauses[credential] = max(_token_pauses.get(credential, 0), until)
    if response.status_code in (403, 429):
        return GitHubMetadataRateLimited(delay)
    return None


def _pause_remaining(credential):
    with _RATE_LOCK:
        deadline = _rate_pause_until if credential is None else _token_pauses.get(credential, 0)
    return deadline - time.monotonic()


def _secondary_limit(payload):
    if not isinstance(payload, dict):
        return False
    return "secondary rate limit" in str(payload.get("message", "")).lower()


def _no_store(headers):
    return any(directive.strip().lower() == "no-store"
               for directive in headers.get("Cache-Control", "").split(","))


def _valid_etag(etag):
    return isinstance(etag, str) and 0 < len(etag) < 512 and "\r" not in etag and "\n" not in etag


class _Validator(NamedTuple):
    url: str
    etag: str
    body: bytes
    encoding: str | None
    link: str | None


def _remember_validator(key, response, body):
    headers = getattr(response, "headers", {}) or {}
    etag = headers.get("ETag")
    with _VALIDATOR_LOCK:
        if len(body) > _MAX_METADATA_BYTES or _no_store(headers) or not _valid_etag(etag):
            _validators.pop(key, None)
            return
        _validators[key] = _Validator(response.url or key[1], etag, body, response.encoding,
                                      headers.get("Link"))
        _validators.move_to_end(key)
        while len(_validators) > 24:
            _validators.popitem(last=False)


def _freshen_validator(key, cached, response):
    """Reuse this payload and retain the updated metadata for later revalidation."""
    etag = response.headers.get("ETag", cached.etag)
    if not _valid_etag(etag):
        etag = cached.etag
    refreshed = cached._replace(etag=etag, link=response.headers.get("Link", cached.link))
    with _VALIDATOR_LOCK:
        if _no_store(response.headers):
            _validators.pop(key, None)
        else:
            _validators[key] = refreshed
            _validators.move_to_end(key)
    return refreshed


def _validator(key):
    with _VALIDATOR_LOCK:
        return _validators.get(key)


def _conditional_headers(headers, target, validator):
    hop_headers = headers.copy()
    hop_headers.pop("If-None-Match", None)
    if validator is not None and validator[0] == target:
        hop_headers["If-None-Match"] = validator[1]
    return hop_headers


def _matches_validator(response, url, validator):
    return validator is not None and validator.url == (response.url or url)


def _validate_url(url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != "api.github.com" or not parsed.path or parsed.fragment:
        raise ValueError("Expected a GitHub API metadata URL")


def _request_details(url, supplied_headers):
    """Restrict destinations and keep representations and credentials separate."""
    _validate_url(url)
    headers = requests.structures.CaseInsensitiveDict({
        "Accept": "application/vnd.github+json", "User-Agent": "ROMarr",
        "X-GitHub-Api-Version": _API_VERSION, "Accept-Encoding": "identity",
    })
    headers.update(supplied_headers or {})
    token = headers.get("Authorization", "").removeprefix("Bearer ")
    credential = hashlib.sha256(token.encode()).digest() if token else None
    return headers, (credential, url, headers["Accept"], headers["X-GitHub-Api-Version"])


def _android_runtime():
    return sys.platform == "android" or os.environ.get("ROMARR_ANDROID") == "1"


def _run_request(url, timeout, key, read):
    """Hold the request slot through transport cleanup and bound caller wait."""
    deadline = time.monotonic() + timeout
    if not _FETCH_SLOT.acquire(blocking=False):
        raise GitHubMetadataBusy("Another GitHub metadata check is running")

    def read_then_release():
        try:
            return read(deadline)
        finally:
            _FETCH_SLOT.release()

    if not _android_runtime():
        return read_then_release()

    # Embedded Android Python has no standalone interpreter to reap.
    result = Future()
    observation = Future()
    context = copy_context()
    context.run(_ANDROID_OBSERVATION.set, (key, observation))

    def run():
        try:
            result.set_result(context.run(read_then_release))
        except BaseException as exc:
            result.set_exception(exc)

    try:
        threading.Thread(target=run, name="romarr-github-metadata", daemon=True).start()
    except RuntimeError:
        _FETCH_SLOT.release()
        raise
    try:
        return result.result(timeout=max(0, deadline - time.monotonic()))
    except TimeoutError:
        if observation.done():
            response, limited = observation.result()
            if limited is not None:
                raise limited from None
            if response.status_code == 403:
                raise _github_failure(url, "request_denied", response) from None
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


class _MetadataSession(requests.Session):
    """Keep explicit credentials and avoid buffering redirect responses."""

    def get_redirect_target(self, response):
        return None


def _open_response(session, url, deadline, headers, validator=None):
    # An explicit auth handler prevents netrc from replacing the selected credential.
    session.auth = lambda request: request
    target = url
    for redirects in range(_MAX_REDIRECTS + 1):
        response = session.get(target, timeout=_remaining(url, deadline),
                               headers=_conditional_headers(headers, target, validator), stream=True, allow_redirects=False)
        if not response.is_redirect:
            response.url = target
            return response
        response.close()
        if redirects == _MAX_REDIRECTS:
            raise _github_failure(url, "too_many_redirects", response)
        try:
            target = urljoin(target, response.headers["Location"])
            _validate_url(target)
        except ValueError:
            raise _github_failure(url, "invalid_redirect", response) from None


def _resolve_before(host, port, deadline):
    """Share a native DNS lookup and wait for other hosts within the caller’s deadline."""
    global _resolving
    key = (host, port)
    while time.monotonic() < deadline:
        with _RESOLVER_LOCK:
            if _resolving is None or _resolving[1].done():
                future = Future()

                def resolve(result):
                    try:
                        result.set_result(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
                    except OSError as error:
                        result.set_exception(error)

                _resolving = key, future
                try:
                    threading.Thread(target=resolve, args=(future,), name="romarr-github-dns", daemon=True).start()
                except RuntimeError:
                    _resolving = None
                    raise
            active_key, future = _resolving
        remaining = max(0, deadline - time.monotonic())
        if active_key == key:
            return future.result(timeout=remaining)
        # Only completion matters here. A DNS error for the other host
        # must not stop this host from attempting its own lookup.
        if not wait((future,), timeout=remaining).done:
            break
    raise TimeoutError("GitHub metadata DNS deadline exceeded")


class _DeadlineAdapter(requests.adapters.HTTPAdapter):
    """Keep the normal HTTPS stack and interrupt it at an absolute deadline."""

    def __init__(self, deadline):
        self.deadline = deadline
        self.sockets = []
        super().__init__()

    def _install_pool(self, manager):
        adapter = self

        class DeadlineConnection(HTTPSConnection):
            def _new_conn(self):
                return adapter.connect(self._dns_host, self.port, self.source_address, self.socket_options)

        class DeadlinePool(HTTPSConnectionPool):
            ConnectionCls = DeadlineConnection

        manager.pool_classes_by_scheme = {**manager.pool_classes_by_scheme, "https": DeadlinePool}

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self._install_pool(self.poolmanager)

    def proxy_manager_for(self, proxy, **proxy_kwargs):
        manager = super().proxy_manager_for(proxy, **proxy_kwargs)
        if proxy.lower().startswith("socks"):
            raise OSError("SOCKS proxies are unsupported by embedded GitHub metadata")
        self._install_pool(manager)
        return manager

    def connect(self, host, port, source_address, options):
        error = OSError("No address for GitHub metadata")
        for family, kind, proto, _, address in _resolve_before(host, port, self.deadline):
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("GitHub metadata connection deadline exceeded")
            sock = socket.socket(family, kind, proto)
            try:
                sock.settimeout(remaining)
                for level, option, value in options or ():
                    sock.setsockopt(level, option, value)
                if source_address:
                    sock.bind(source_address)
                sock.connect(address)
                # SSL takes ownership of the original descriptor. Keep a separate
                # handle so shutdown still interrupts it during headers or body.
                interrupt = sock.dup()
                timer = threading.Timer(max(0, self.deadline - time.monotonic()),
                                        self._interrupt, (interrupt,))
                timer.daemon = True
                try:
                    timer.start()
                except RuntimeError:
                    interrupt.close()
                    raise
                self.sockets.append((timer, interrupt))
                return sock
            except OSError as failure:
                error = failure
                sock.close()
            except BaseException:
                sock.close()
                raise
        raise error

    @staticmethod
    def _interrupt(sock):
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def close(self):
        try:
            super().close()
        finally:
            for timer, sock in self.sockets:
                timer.cancel()
                sock.close()
            self.sockets.clear()


def read_public_https_json(url, *, params, deadline):
    """Read a bounded HTTPS JSON response without ambient credentials or redirects."""
    target = urlsplit(url)
    if target.scheme != "https" or not target.hostname or target.username is not None:
        raise ValueError("Invalid public metadata URL")
    try:
        with _MetadataSession() as session:
            session.trust_env = False
            session.mount("https://", _DeadlineAdapter(deadline))
            with session.get(url, params=params, timeout=_remaining(url, deadline),
                             headers={"Accept-Encoding": "identity"}, stream=True,
                             allow_redirects=False) as response:
                if response.status_code != 200:
                    raise ValueError("Could not read public metadata")
                return json.loads(_read_body(url, response, deadline))
    except (requests.RequestException, Urllib3HTTPError, OSError) as exc:
        raise ValueError("Could not read public metadata") from exc


def _embedded_response(url, deadline, headers, validator):
    """Read metadata without starting a Python process on Android."""
    with _MetadataSession() as session:
        session.mount("https://", _DeadlineAdapter(deadline))
        with _open_response(session, url, deadline, headers, validator) as response:
            observation = _ANDROID_OBSERVATION.get()
            if observation is not None:
                key, observed = observation
                _check_response_headers(url, response, key, observed=observed)
                response._metadata_headers_checked = True
            if response.status_code in (200, 403):
                try:
                    response._content = _read_body(url, response, deadline)
                    response._content_consumed = True
                except GitHubMetadataError as exc:
                    response._metadata_error = exc.reason
                except (requests.RequestException, Urllib3HTTPError) as exc:
                    response._metadata_error = type(exc).__name__
            return response


def _worker():
    """Return bounded metadata through pipes and keep credentials out of argv."""
    url, timeout, supplied_headers, validator = json.load(sys.stdin)
    headers, _ = _request_details(url, supplied_headers)
    deadline = time.monotonic() + timeout
    output = sys.stdout.buffer
    try:
        with _MetadataSession() as session:
            with _open_response(session, url, deadline, headers, validator) as response:
                selected = {name: response.headers[name] for name in _RESPONSE_HEADERS
                            if name in response.headers}
                output.write(json.dumps([response.status_code, response.encoding, selected, response.url]).encode() + b"\n")
                output.flush()
                body = b""
                if response.status_code in (200, 403):
                    body = _read_body(url, response, deadline)
                output.write(b"ok\n" + body)
    except GitHubMetadataError as exc:
        output.write(exc.reason.encode("ascii") + b"\n")
    except (requests.RequestException, Urllib3HTTPError) as exc:
        output.write(type(exc).__name__.encode("ascii") + b"\n")


def _fetch_response(url, deadline, headers, validator=None):
    """Use a cancellable subprocess when a standalone interpreter is available."""
    if _android_runtime():
        return _embedded_response(url, deadline, headers, validator)
    remaining = _remaining(url, deadline)
    conditional = validator[:2] if validator is not None else None
    request = json.dumps([url, remaining, dict(headers), conditional]).encode()
    timed_out = False
    try:
        completed = subprocess.run(
            [sys.executable, "-P", "-u", str(_WORKER_PATH)], input=request,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=remaining,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True,
        )
        output = completed.stdout
    except subprocess.TimeoutExpired as exc:
        output = exc.output or b""
        timed_out = True
    except (OSError, subprocess.CalledProcessError) as exc:
        raise _github_failure(url, type(exc).__name__) from None

    head, _, rest = output.partition(b"\n")
    try:
        status, encoding, response_headers, terminal_url = json.loads(head)
    except (TypeError, ValueError):
        if timed_out:
            raise _github_failure(url, "deadline_exceeded") from None
        reason = head.decode("ascii", "replace")
        raise _github_failure(url, reason if re.fullmatch(r"[A-Za-z_]+", reason) else "transport_failed") from None

    state, _, body = rest.partition(b"\n")
    response = requests.Response()
    response.status_code = status
    response.url = terminal_url
    response.encoding = encoding
    response.headers.update(response_headers)
    response._content = body
    response._content_consumed = True
    if timed_out:
        response._metadata_error = "deadline_exceeded"
    elif state != b"ok":
        reason = state.decode("ascii", "replace")
        response._metadata_error = reason if re.fullmatch(r"[A-Za-z_]+", reason) else "transport_failed"
    return response


def _check_response_headers(url, response, key, *, observed=None):
    """Apply response headers even if receiving the body failed."""
    if _no_store(getattr(response, "headers", {}) or {}):
        with _VALIDATOR_LOCK:
            _validators.pop(key, None)
    limited = _observe_rate_limit(response, key)
    if observed is not None:
        observed.set_result((response, limited))
    if limited is not None:
        _github_failure(url, "rate_limited", response)
        raise limited


def _check_response(url, deadline, response, key):
    if not getattr(response, "_metadata_headers_checked", False):
        _check_response_headers(url, response, key)
    failure = getattr(response, "_metadata_error", None)
    if response.status_code == 403 and (failure or time.monotonic() >= deadline):
        raise _github_failure(url, "request_denied", response)
    if failure:
        raise _github_failure(url, failure, response)
    _remaining(url, deadline, response)


def _request_response(url, deadline, headers, key):
    credential = key[0]
    paused = _pause_remaining(credential)
    if paused > 0:
        raise GitHubMetadataRateLimited(paused)
    cached = _validator(key)
    response = _fetch_response(url, deadline, headers, cached)
    try:
        _check_response(url, deadline, response, key)
        if response.status_code in (200, 403):
            if isinstance(response, requests.Response) and response._content is False:
                response._content = _read_body(url, response, deadline)
                response._content_consumed = True
            if response.status_code == 403:
                try:
                    secondary = _secondary_limit(response.json())
                except (ValueError, AttributeError):
                    secondary = False
                if secondary:
                    limited = _observe_rate_limit(response, key, secondary=True)
                    _github_failure(url, "rate_limited", response)
                    raise limited
        if response.status_code == 304 and _matches_validator(response, url, cached):
            refreshed = _freshen_validator(key, cached, response)
            cached_response = requests.Response()
            cached_response.status_code = 200
            cached_response.url = refreshed.url
            cached_response.headers["ETag"] = refreshed.etag
            if refreshed.link is not None:
                cached_response.headers["Link"] = refreshed.link
            cached_response.encoding = refreshed.encoding
            cached_response._content = refreshed.body
            cached_response._content_consumed = True
            return cached_response
        if response.status_code == 200:
            response_headers = getattr(response, "headers", {}) or {}
            size = len(response.content) if isinstance(response, requests.Response) else 0
            if response_headers.get("ETag") and size <= _MAX_METADATA_BYTES:
                try:
                    json.loads(response.content)
                except ValueError:
                    pass
                else:
                    _remember_validator(key, response, response.content)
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
        return _run_request(url, timeout, key, lambda deadline: _request_response(url, deadline, headers, key))
    except (requests.RequestException, Urllib3HTTPError, OSError) as exc:
        reason = "deadline_exceeded" if isinstance(exc, TimeoutError) else type(exc).__name__
        raise _github_failure(url, reason) from None


def _read_json(url, deadline, headers, key):
    credential = key[0]
    paused = _pause_remaining(credential)
    if paused > 0:
        raise GitHubMetadataRateLimited(paused)
    cached = _validator(key)
    with _fetch_response(url, deadline, headers, cached) as response:
        _check_response(url, deadline, response, key)
        if response.status_code == 304 and _matches_validator(response, url, cached):
            return json.loads(_freshen_validator(key, cached, response).body)
        if response.status_code not in (200, 403):
            raise _github_failure(url, "http_error", response)
        raw = response.content if getattr(response, "_content_consumed", False) else _read_body(url, response, deadline)
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            reason = "request_denied" if response.status_code == 403 else type(exc).__name__
            raise _github_failure(url, reason, response) from None
        if response.status_code == 403:
            if _secondary_limit(payload):
                limited = _observe_rate_limit(response, key, secondary=True)
                _github_failure(url, "rate_limited", response)
                raise limited
            raise _github_failure(url, "request_denied", response)
        _remember_validator(key, response, raw)
        return payload


def read_json(url, *, timeout=10, headers=None):
    """Read bounded JSON metadata, revalidating any saved response with GitHub."""
    headers, key = _request_details(url, headers)
    try:
        return _run_request(url, timeout, key, lambda deadline: _read_json(url, deadline, headers, key))
    except (requests.RequestException, Urllib3HTTPError, OSError) as exc:
        reason = "deadline_exceeded" if isinstance(exc, TimeoutError) else type(exc).__name__
        raise _github_failure(url, reason) from None


if __name__ == "__main__":
    _worker()
