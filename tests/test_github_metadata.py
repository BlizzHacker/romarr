"""Regression coverage for authenticated revalidation and shared cooldowns."""

from concurrent.futures import Future, ThreadPoolExecutor, wait
import json
import sys
from threading import Event, Thread
import time
from types import SimpleNamespace

import pytest

from romarr import github_metadata
from romarr.github_metadata import _fetch_response as subprocess_fetch

REPO = github_metadata.API + "/repos/BlizzHacker/romarr"
MAIN = REPO + "/commits/main"
AUTH = {"Authorization": "Bearer release-reader"}


def _github_reply(status, payload=None, headers=None):
    reply = github_metadata.requests.Response()
    reply.status_code = status
    reply.headers.update(headers or {})
    reply._content = json.dumps(payload).encode()
    reply._content_consumed = True
    return reply


@pytest.fixture
def standalone_transport(monkeypatch):
    if sys.platform == "android" or not sys.executable:
        pytest.skip("Requires a standalone Python interpreter")
    monkeypatch.setattr(github_metadata, "_android_runtime", lambda: False)
    monkeypatch.setattr(github_metadata, "_fetch_response", subprocess_fetch)


@pytest.mark.parametrize("seconds,text", [(652, "11 min"), (36, "36 sec")])
def test_rate_limit_message_displays_compact_retry_time(seconds, text):
    error = github_metadata.GitHubMetadataRateLimited(seconds)
    assert error.retry_after == seconds
    assert str(error) == f"GitHub rate limit · Retry in {text}"


def test_read_revalidates_etag_across_update_callers(monkeypatch):
    request_headers = []
    outcomes = iter([
        _github_reply(200, {"sha": "first"}, {"ETag": '"main-1"'}),
        _github_reply(304),
        _github_reply(200, {"sha": "second"}, {"ETag": '"main-2"'}),
    ])

    def get(url, **kwargs):
        request_headers.append(kwargs["headers"])
        return next(outcomes)

    monkeypatch.setattr(github_metadata.requests, "get", get)
    assert github_metadata.read_json(MAIN, headers=AUTH) == {"sha": "first"}
    assert github_metadata.request_response(MAIN, headers=AUTH).json() == {"sha": "first"}
    assert github_metadata.read_json(MAIN, headers={"Authorization": "Bearer different-reader"}) == {"sha": "second"}
    assert [row.get("If-None-Match") for row in request_headers] == [None, '"main-1"', None]


def test_permission_denial_does_not_block_next_request(monkeypatch):
    outcomes = iter([_github_reply(403, {"message": "Resource not accessible"}),
                     _github_reply(200, {"sha": "current"})])
    monkeypatch.setattr(github_metadata.requests, "get", lambda *a, **kw: next(outcomes))
    with pytest.raises(github_metadata.GitHubMetadataError) as error:
        github_metadata.read_json(MAIN)
    assert error.value.reason == "request_denied"
    assert github_metadata.read_json(MAIN) == {"sha": "current"}


def test_secondary_limit_blocks_other_metadata_for_same_token(monkeypatch):
    clock = SimpleNamespace(monotonic=lambda: 1000, time=lambda: 2000)
    monkeypatch.setattr(github_metadata, "time", clock)
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        return _github_reply(403, {"message": "You have exceeded a secondary rate limit"})

    monkeypatch.setattr(github_metadata.requests, "get", get)
    with pytest.raises(github_metadata.GitHubMetadataRateLimited):
        github_metadata.read_json(REPO + "/pulls", headers=AUTH)
    with pytest.raises(github_metadata.GitHubMetadataRateLimited) as error:
        github_metadata.request_response(MAIN, headers=AUTH)
    assert error.value.retry_after == 60
    assert len(calls) == 1


def test_rejects_a_different_host_before_sending_authorization(monkeypatch):
    """A metadata call must never forward its credential to another host."""
    monkeypatch.setattr(github_metadata.requests, "get", lambda *args, **kwargs: pytest.fail("unexpected request"))
    with pytest.raises(ValueError, match="Expected a GitHub API"):
        github_metadata.request_response("https://api.github.com.example.test/repos/example/project", headers=AUTH)


def test_no_store_replaces_previous_validator(monkeypatch):
    """A repository that disables storage must lose its old validator."""
    answers = iter([_github_reply(200, {"sha": "first"}, {"ETag": '"first"'}),
                    _github_reply(200, {"sha": "second"}, {"ETag": '"second"', "Cache-Control": "no-store"}),
                    _github_reply(200, {"sha": "third"})])
    conditional = []

    def get(url, **kwargs):
        conditional.append(kwargs["headers"].get("If-None-Match"))
        return next(answers)

    monkeypatch.setattr(github_metadata.requests, "get", get)
    for sha in ("first", "second", "third"):
        assert github_metadata.read_json(MAIN) == {"sha": sha}
    assert conditional == [None, '"first"', None]


@pytest.mark.parametrize("read", [github_metadata.request_response, github_metadata.read_json])
@pytest.mark.parametrize("failure", ["invalid_json", "response_too_large"])
def test_no_store_evicts_validator_when_response_body_fails(monkeypatch, read, failure):
    cached = _github_reply(200, {"sha": "first"}, {"ETag": '"first"'})
    failed = _github_reply(200, headers={"ETag": '"second"', "Cache-Control": "no-store"})
    failed._content = b"{"
    if failure == "response_too_large":
        failed._metadata_error = failure
    current = _github_reply(200, {"sha": "third"}, {"ETag": '"third"'})
    outcomes = iter([cached, failed, current])
    validators = []

    def get(url, **kwargs):
        validators.append(kwargs["headers"].get("If-None-Match"))
        return next(outcomes)

    monkeypatch.setattr(github_metadata.requests, "get", get)
    assert github_metadata.read_json(MAIN) == {"sha": "first"}
    if read is github_metadata.request_response and failure == "invalid_json":
        with pytest.raises(ValueError):
            read(MAIN).json()
    else:
        with pytest.raises(github_metadata.GitHubMetadataError):
            read(MAIN)
    assert github_metadata.read_json(MAIN) == {"sha": "third"}
    assert validators == [None, '"first"', None]


def test_revalidation_preserves_pagination_and_pins_api_version(monkeypatch):
    page = REPO + "/pulls?per_page=50&page=1"
    next_page = REPO + "/pulls?per_page=50&page=2"
    payload = [{"number": 85}]
    outcomes = iter([
        _github_reply(200, payload, {"ETag": '"pulls-1"', "Link": f'<{next_page}>; rel="next"'}),
        _github_reply(304),
    ])
    requests = []

    def get(url, **kwargs):
        requests.append((url, kwargs["headers"]))
        return next(outcomes)

    monkeypatch.setattr(github_metadata.requests, "get", get)
    assert github_metadata.read_json(page, headers=AUTH) == payload
    response = github_metadata.request_response(page, headers=AUTH)
    assert response.json() == payload
    assert response.links["next"]["url"] == next_page
    assert response.headers["ETag"] == '"pulls-1"'
    assert [url for url, _ in requests] == [page, page]
    assert all(headers["X-GitHub-Api-Version"] == "2022-11-28" for _, headers in requests)
    assert requests[1][1]["If-None-Match"] == '"pulls-1"'


def test_manual_and_scheduled_requests_share_one_in_flight_slot(monkeypatch):
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        with pytest.raises(github_metadata.GitHubMetadataBusy):
            github_metadata.read_json(REPO + "/pulls")
        return _github_reply(200, {"sha": "current"})

    monkeypatch.setattr(github_metadata.requests, "get", get)
    assert github_metadata.request_response(MAIN, headers=AUTH).json() == {"sha": "current"}
    assert calls == [MAIN]


def test_secondary_backoff_honors_github_and_resets_after_success(monkeypatch):
    now = 1000
    clock = SimpleNamespace(monotonic=lambda: now, time=lambda: now)
    monkeypatch.setattr(github_metadata, "time", clock)
    outcomes = iter([
        _github_reply(429, headers={"Retry-After": "30"}),
        _github_reply(200, {"pulls": []}),
        _github_reply(403, {"message": "You have exceeded a secondary rate limit"}),
        _github_reply(429, headers={"Retry-After": "1200"}),
        _github_reply(304),
        _github_reply(429),
    ])
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        return next(outcomes)

    monkeypatch.setattr(github_metadata.requests, "get", get)
    for expected in (30, 120, 1200):
        with pytest.raises(github_metadata.GitHubMetadataRateLimited) as error:
            github_metadata.request_response(MAIN, headers=AUTH)
        assert error.value.retry_after == expected
        count = len(calls)
        with pytest.raises(github_metadata.GitHubMetadataRateLimited):
            github_metadata.read_json(REPO + "/pulls", headers=AUTH)
        assert len(calls) == count
        now += expected
        if expected == 30:
            assert github_metadata.read_json(REPO + "/pulls", headers=AUTH) == {"pulls": []}
    assert github_metadata.request_response(MAIN, headers=AUTH).status_code == 304
    with pytest.raises(github_metadata.GitHubMetadataRateLimited) as error:
        github_metadata.request_response(MAIN, headers=AUTH)
    assert error.value.retry_after == 60
    assert len(calls) == 6



@pytest.mark.parametrize("read", [github_metadata.request_response, github_metadata.read_json])
def test_slow_response_body_is_closed_at_deadline(monkeypatch, read):
    now = 1000
    clock = SimpleNamespace(monotonic=lambda: now, time=lambda: now)
    monkeypatch.setattr(github_metadata, "time", clock)
    received = []
    closed = []
    response = _github_reply(200)
    response._content = False
    response._content_consumed = False

    def read1(size, *, decode_content):
        nonlocal now
        now += 4
        received.append(size)
        return b"x"

    response.raw = SimpleNamespace(read1=read1, close=lambda: closed.append(True))
    monkeypatch.setattr(github_metadata.requests, "get", lambda *a, **kw: response)
    with pytest.raises(github_metadata.GitHubMetadataError):
        read(MAIN, timeout=10)
    assert github_metadata._FETCH_SLOT.acquire(timeout=5)
    github_metadata._FETCH_SLOT.release()
    assert len(received) == 3
    assert closed == [True]


@pytest.mark.parametrize("read", [github_metadata.request_response, github_metadata.read_json])
def test_response_body_cap_rejects_partial_payload_and_releases_slot(monkeypatch, read):
    monkeypatch.setattr(github_metadata, "_MAX_METADATA_BYTES", 24)
    body = _github_reply(200, headers={"ETag": '"oversized"'})
    body._content = False
    body._content_consumed = False
    chunks = iter([b'{"name":"', b"too long for this test", b'"}'])
    closed = []
    body.raw = SimpleNamespace(
        read1=lambda size, *, decode_content: next(chunks, b""),
        close=lambda: closed.append(True),
    )
    outcomes = iter([body, _github_reply(200, {"ok": True})])
    sent_headers = []

    def get(url, **kwargs):
        sent_headers.append(kwargs["headers"])
        return next(outcomes)

    monkeypatch.setattr(github_metadata.requests, "get", get)
    with pytest.raises(github_metadata.GitHubMetadataError) as error:
        read(MAIN, headers=AUTH)

    assert error.value.reason == "response_too_large"
    assert closed == [True]
    assert github_metadata.read_json(MAIN, headers=AUTH) == {"ok": True}
    assert all("If-None-Match" not in headers for headers in sent_headers)


def test_android_metadata_uses_embedded_transport(monkeypatch):
    """Keep both readers functional without a standalone Android interpreter."""
    monkeypatch.setenv("ROMARR_ANDROID", "1")
    monkeypatch.setattr(github_metadata, "_fetch_response", subprocess_fetch)
    monkeypatch.setattr(github_metadata.subprocess, "run",
                        lambda *args, **kwargs: pytest.fail("Android launched Python"))
    requests = []

    def get(session, url, **kwargs):
        assert kwargs["stream"] and not kwargs["allow_redirects"]
        assert kwargs["headers"]["Authorization"] == AUTH["Authorization"]
        requests.append(url)
        return _github_reply(200, {"sha": "current"})

    monkeypatch.setattr(github_metadata._MetadataSession, "get", get)
    assert github_metadata.request_response(MAIN, headers=AUTH).json() == {"sha": "current"}
    assert github_metadata.read_json(MAIN, headers=AUTH) == {"sha": "current"}
    assert requests == [MAIN, MAIN]


def test_stalled_worker_is_reaped_before_next_transport(monkeypatch, tmp_path, standalone_transport):
    """Stop a waiting worker at the deadline and allow the next metadata request."""
    worker = tmp_path / "transport.py"
    started = tmp_path / "transport.ready"
    (tmp_path / "collections.py").write_text("raise AssertionError('module shadowing')\n", encoding="utf-8")
    worker.write_text(
        "import json, pathlib, sys, time\n"
        "url, _, _, _ = json.load(sys.stdin)\n"
        "if url.endswith('/commits/main'):\n"
        "    pathlib.Path(__file__).with_suffix('.ready').touch()\n"
        "    time.sleep(60)\n"
        "else:\n"
        "    sys.stdout.buffer.write(json.dumps([200, 'utf-8', {}, url]).encode() + b'\\n')\n"
        "    sys.stdout.buffer.write(b'ok\\n' + json.dumps({'ok': True}).encode())\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(github_metadata, "_WORKER_PATH", worker)
    errors = []

    def request():
        try:
            github_metadata.request_response(MAIN, timeout=3)
        except github_metadata.GitHubMetadataError as error:
            errors.append(error.reason)

    thread = Thread(target=request, daemon=True)
    thread.start()
    try:
        poll_until = time.monotonic() + 2
        while not started.exists() and time.monotonic() < poll_until:
            time.sleep(0.02)
        assert started.exists()
        with pytest.raises(github_metadata.GitHubMetadataBusy):
            github_metadata.request_response(REPO + "/pulls")
    finally:
        thread.join(5)
    assert not thread.is_alive()
    assert errors == ["deadline_exceeded"]
    assert github_metadata.request_response(REPO + "/pulls").json() == {"ok": True}


@pytest.mark.parametrize("read_first", [github_metadata.request_response, github_metadata.read_json])
def test_repeated_304_updates_and_evicts_validator(monkeypatch, read_first):
    """Keep refreshed pagination and drop the validator after a no-store response."""
    page = REPO + "/pulls?per_page=50&page=1"
    old_link = f'<{REPO}/pulls?page=2>; rel="next"'
    new_link = f'<{REPO}/pulls?page=3>; rel="next"'
    payload = [{"number": 85}]
    responses = iter([
        _github_reply(200, payload, {"ETag": '"page"', "Link": old_link}),
        _github_reply(304, headers={"ETag": '"page"', "Link": new_link}),
        _github_reply(304),
        _github_reply(304, headers={"Cache-Control": "max-age=0, no-store"}),
        _github_reply(200, payload),
    ])
    validators = []

    def get(url, **kwargs):
        validators.append(kwargs["headers"].get("If-None-Match"))
        return next(responses)

    monkeypatch.setattr(github_metadata.requests, "get", get)
    read_first(page, headers=AUTH)
    read_first(page, headers=AUTH)
    refreshed = github_metadata.request_response(page, headers=AUTH)
    assert refreshed.json() == payload and refreshed.headers["Link"] == new_link
    read_first(page, headers=AUTH)
    assert github_metadata.request_response(page, headers=AUTH).json() == payload
    assert validators == [None, '"page"', '"page"', '"page"', None]


@pytest.mark.parametrize("read", [github_metadata.request_response, github_metadata.read_json])
def test_late_rate_limit_response_still_sets_cooldown(monkeypatch, read):
    now = 1000
    clock = SimpleNamespace(monotonic=lambda: now, time=lambda: now)
    monkeypatch.setattr(github_metadata, "time", clock)
    calls = []

    def get(url, **kwargs):
        nonlocal now
        calls.append(url)
        now += 11
        return _github_reply(429, headers={"Retry-After": "90"})

    monkeypatch.setattr(github_metadata.requests, "get", get)
    with pytest.raises(github_metadata.GitHubMetadataError):
        read(MAIN, headers=AUTH, timeout=10)
    assert github_metadata._FETCH_SLOT.acquire(timeout=5)
    github_metadata._FETCH_SLOT.release()
    with pytest.raises(github_metadata.GitHubMetadataRateLimited) as error:
        github_metadata.request_response(REPO + "/pulls", headers=AUTH)
    assert error.value.retry_after == 90
    assert calls == [MAIN]


@pytest.mark.parametrize("read", [github_metadata.request_response, github_metadata.read_json])
def test_worker_timeout_preserves_no_store_headers(monkeypatch, tmp_path, read, standalone_transport):
    """Clear a validator even when the real worker pipe only returns headers."""
    worker = tmp_path / "transport.py"
    worker.write_text(
        "import json, sys, time\n"
        "url, _, _, validator = json.load(sys.stdin)\n"
        "out = sys.stdout.buffer\n"
        "if validator:\n"
        "    out.write(json.dumps([200, 'utf-8', {'Cache-Control': 'no-store'}, url]).encode() + b'\\n' )\n"
        "    out.flush()\n"
        "    time.sleep(60)\n"
        "else:\n"
        "    out.write(json.dumps([200, 'utf-8', {}, url]).encode() + b'\\nok\\n{\"fresh\": true}' )\n",
        encoding="utf-8",
    )
    cached = _github_reply(200, {"old": True}, {"ETag": '"before"'})
    _, key = github_metadata._request_details(MAIN, None)
    github_metadata._remember_validator(key, cached, cached.content)
    monkeypatch.setattr(github_metadata, "_WORKER_PATH", worker)

    with pytest.raises(github_metadata.GitHubMetadataError, match="Update check failed") as failure:
        read(MAIN, timeout=1)
    assert failure.value.reason == "deadline_exceeded"
    assert key not in github_metadata._validators
    assert github_metadata.read_json(MAIN, timeout=3) == {"fresh": True}


@pytest.mark.parametrize("read", [github_metadata.request_response, github_metadata.read_json])
def test_unreadable_plain_forbidden_response_keeps_denial(monkeypatch, read):
    """Transport failures after plain HTTP 403 preserve permission denial."""
    denied = _github_reply(403)
    denied._metadata_error = "deadline_exceeded"
    monkeypatch.setattr(github_metadata, "_fetch_response", lambda *args: denied)

    with pytest.raises(github_metadata.GitHubMetadataError, match="denied") as failure:
        read(MAIN)
    assert failure.value.reason == "request_denied"


@pytest.mark.parametrize("read", [github_metadata.request_response, github_metadata.read_json])
def test_embedded_deadline_preserves_forbidden_headers(monkeypatch, read):
    body_started, release_body = Event(), Event()

    def read_body(*_args):
        body_started.set()
        assert release_body.wait(5)
        return b"{}"

    monkeypatch.setattr(github_metadata, "_android_runtime", lambda: True)
    monkeypatch.setattr(github_metadata, "_fetch_response", subprocess_fetch)
    monkeypatch.setattr(github_metadata._MetadataSession, "get", lambda *_a, **_kw: _github_reply(403))
    monkeypatch.setattr(github_metadata, "_read_body", read_body)
    try:
        with pytest.raises(github_metadata.GitHubMetadataError) as error:
            read(MAIN, timeout=0.5)
        assert body_started.is_set()
        assert error.value.reason == "request_denied"
        with pytest.raises(github_metadata.GitHubMetadataBusy):
            read(MAIN)
    finally:
        release_body.set()
        assert github_metadata._FETCH_SLOT.acquire(timeout=5)
        github_metadata._FETCH_SLOT.release()


def test_rate_limit_reports_retry_after_without_deadline_rounding(monkeypatch):
    clock = SimpleNamespace(monotonic=lambda: 38.009)
    monkeypatch.setattr(github_metadata, "time", clock)
    response = _github_reply(429, headers={"Retry-After": "90"})

    error = github_metadata._observe_rate_limit(response, (None, MAIN))

    assert error.retry_after == 90
    assert github_metadata._rate_pause_until == clock.monotonic() + 90


def test_android_timeout_still_returns_an_observed_rate_limit(monkeypatch):
    """Preserve the observed delay, including at a floating-point boundary."""
    clock = SimpleNamespace(monotonic=lambda: 999.9999999999999, time=time.time)
    monkeypatch.setattr(github_metadata, "time", clock)
    entered_log, release_log = Event(), Event()
    original_failure = github_metadata._github_failure

    # Trigger the caller's timeout only after the worker has published the response.
    class DeadlineAfterResponse(Future):
        def result(self, timeout=None):
            if timeout is not None:
                assert entered_log.wait(5)
                return super().result(timeout=0)
            return super().result()

    def blocked_log(url, reason, response=None):
        if reason == "rate_limited":
            entered_log.set()
            assert release_log.wait(5)
        return original_failure(url, reason, response)

    monkeypatch.setattr(github_metadata, "Future", DeadlineAfterResponse)
    monkeypatch.setattr(github_metadata, "_android_runtime", lambda: True)
    monkeypatch.setattr(github_metadata, "_fetch_response", subprocess_fetch)
    monkeypatch.setattr(github_metadata, "_github_failure", blocked_log)
    monkeypatch.setattr(github_metadata._MetadataSession, "get", lambda *_args, **_kwargs:
                        _github_reply(429, headers={"Retry-After": "90"}))
    try:
        with pytest.raises(github_metadata.GitHubMetadataRateLimited) as error:
            github_metadata.read_json(MAIN)
        assert entered_log.is_set()
        assert error.value.retry_after == 90
    finally:
        release_log.set()
        assert github_metadata._FETCH_SLOT.acquire(timeout=5)
        github_metadata._FETCH_SLOT.release()


def test_metadata_follows_only_bounded_api_redirects(monkeypatch):
    calls = []
    canonical = github_metadata.API + "/repositories/123/commits/main"

    def get(_session, url, **kwargs):
        calls.append((url, kwargs["headers"]["Authorization"],
                      kwargs["headers"].get("If-None-Match")))
        if url == MAIN:
            return _github_reply(301, headers={"Location": "/repositories/123/commits/main"})
        return _github_reply(200, {"sha": "canonical"})

    monkeypatch.setattr(github_metadata._MetadataSession, "get", get)
    with github_metadata._MetadataSession() as session:
        result = github_metadata._open_response(
            session, MAIN, time.monotonic() + 5, AUTH, (MAIN, '"original"'))
    assert result.json() == {"sha": "canonical"}
    assert calls == [(MAIN, AUTH["Authorization"], '"original"'),
                     (canonical, AUTH["Authorization"], None)]

    for target, reason, count in (("https://example.invalid/new", "invalid_redirect", 1),
                                  (MAIN, "too_many_redirects", github_metadata._MAX_REDIRECTS + 1)):
        requests = []

        def redirect(_session, url, **_kwargs):
            requests.append(url)
            return _github_reply(302, headers={"Location": target})

        monkeypatch.setattr(github_metadata._MetadataSession, "get", redirect)
        with github_metadata._MetadataSession() as session:
            with pytest.raises(github_metadata.GitHubMetadataError) as error:
                github_metadata._open_response(session, MAIN, time.monotonic() + 5, AUTH)
        assert error.value.reason == reason
        assert requests == [MAIN] * count



@pytest.mark.parametrize("read", [github_metadata.request_response, github_metadata.read_json])
def test_redirect_revalidates_only_at_terminal_url(monkeypatch, read):
    monkeypatch.setattr(github_metadata, "_android_runtime", lambda: True)
    monkeypatch.setattr(github_metadata, "_fetch_response", subprocess_fetch)
    canonical = github_metadata.API + "/repositories/123/commits/main"
    calls = []

    def get(_session, url, **kwargs):
        etag = kwargs["headers"].get("If-None-Match")
        calls.append((url, etag))
        if url == MAIN:
            return _github_reply(301, headers={"Location": canonical})
        if etag == '"terminal"':
            return _github_reply(304)
        return _github_reply(200, {"sha": "canonical"}, {"ETag": '"terminal"'})

    monkeypatch.setattr(github_metadata._MetadataSession, "get", get)
    read(MAIN, headers=AUTH)
    assert github_metadata.read_json(MAIN, headers=AUTH) == {"sha": "canonical"}
    assert calls == [(MAIN, None), (canonical, None), (MAIN, None), (canonical, '"terminal"')]


def test_embedded_dns_timeout_does_not_hold_request_slot(monkeypatch):
    """A stalled platform DNS lookup cannot keep all metadata callers busy."""
    from threading import Event

    started, resume, complete = Event(), Event(), Event()

    def resolve(*_args, **_kwargs):
        started.set()
        try:
            resume.wait(5)
            return []
        finally:
            complete.set()

    monkeypatch.setattr(github_metadata, "_android_runtime", lambda: True)
    monkeypatch.setattr(github_metadata, "_resolving", None)
    monkeypatch.setattr(github_metadata.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(github_metadata, "_fetch_response",
                        lambda url, deadline, headers, validator:
                            github_metadata._resolve_before("api.github.com", 443, deadline))
    try:
        with pytest.raises(github_metadata.GitHubMetadataError) as failure:
            github_metadata.read_json(MAIN, timeout=0.2)
        assert failure.value.reason == "deadline_exceeded"
        assert started.is_set()
        assert github_metadata._FETCH_SLOT.acquire(timeout=0.75)
        github_metadata._FETCH_SLOT.release()
    finally:
        resume.set()
        if started.is_set():
            assert complete.wait(1)



@pytest.mark.parametrize("first_fails", [False, True])
def test_overlapping_dns_for_two_forges_waits_for_the_resolver(monkeypatch, first_fails):
    """A second forge uses the same resolver slot after the first completes."""
    first = "git.romarr.app"
    second = "git.moveweight.com"
    started, waiting, release = Event(), Event(), Event()
    calls = []
    monkeypatch.setattr(github_metadata, "_resolving", None)

    def resolve(host, port, *, type):
        calls.append((host, port))
        if host == first:
            started.set()
            if not release.wait(3):
                raise OSError("DNS fixture did not release the first host")
            if first_fails:
                raise OSError("first host did not resolve")
        return [host]

    def wait_for_slot(futures, *, timeout):
        waiting.set()
        return wait(futures, timeout=timeout)

    monkeypatch.setattr(github_metadata.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(github_metadata, "wait", wait_for_slot)
    with ThreadPoolExecutor(max_workers=2) as pool:
        deadline = time.monotonic() + 4
        primary = pool.submit(github_metadata._resolve_before, first, 443, deadline)
        try:
            assert started.wait(1)
            secondary = pool.submit(github_metadata._resolve_before, second, 443, deadline)
            assert waiting.wait(1)
            assert calls == [(first, 443)]
        finally:
            release.set()
        if first_fails:
            with pytest.raises(OSError, match="first host did not resolve"):
                primary.result(timeout=1)
        else:
            assert primary.result(timeout=1) == [first]
        assert secondary.result(timeout=1) == [second]
    assert calls == [(first, 443), (second, 443)]


def test_second_dns_host_respects_its_deadline_without_starting_a_lookup(monkeypatch):
    active = Future()
    monkeypatch.setattr(github_metadata, "_resolving", (("git.romarr.app", 443), active))
    monkeypatch.setattr(github_metadata.socket, "getaddrinfo",
                        lambda *_a, **_kw: pytest.fail("Started a second native DNS lookup"))
    with pytest.raises(TimeoutError, match="DNS deadline exceeded"):
        github_metadata._resolve_before("git.moveweight.com", 443, time.monotonic() + 0.05)
    assert not active.done()


def test_cached_response_reuses_the_original_utf8_bytes(monkeypatch):
    reply = _github_reply(200, headers={"ETag": '"emoji"'})
    raw = json.dumps("😀" * 400_000, ensure_ascii=False).encode()
    reply._content = raw
    reply.encoding = "utf-8"
    responses = iter((reply, _github_reply(304)))
    monkeypatch.setattr(github_metadata.requests, "get", lambda *_args, **_kwargs: next(responses))

    assert github_metadata.request_response(MAIN).content == raw
    cached = github_metadata.request_response(MAIN)
    assert cached.content == raw
    assert cached.encoding == "utf-8"


@pytest.mark.parametrize("failure", ["deadline_exceeded", "response_too_large"])
def test_public_metadata_read_closes_failed_responses(monkeypatch, failure):
    """Bound a public metadata read by elapsed time and bytes and close its response."""
    deadline = github_metadata.time.monotonic() + 2
    closed = []

    class Raw:
        """Expose one partial chunk and observe closure."""

        def read1(self, size, *, decode_content):
            """Simulate a read that consumes the deadline or exceeds the byte cap."""
            if failure == "deadline_exceeded":
                monkeypatch.setattr(github_metadata.time, "monotonic", lambda: deadline)
                return b"x"
            return b"xxxxx"

        def close(self):
            """Record transport cleanup."""
            closed.append(True)

    def get(session, url, **kwargs):
        """Return a streamed response without using a network connection."""
        assert not session.trust_env and kwargs["stream"] and not kwargs["allow_redirects"]
        response = github_metadata.requests.Response()
        response.status_code = 200
        response.raw = Raw()
        return response

    monkeypatch.setattr(github_metadata._MetadataSession, "get", get)
    monkeypatch.setattr(github_metadata, "_MAX_METADATA_BYTES", 4)
    with pytest.raises(github_metadata.GitHubMetadataError) as caught:
        github_metadata.read_public_https_json("https://git.romarr.app/meta", params={}, deadline=deadline)
    assert caught.value.reason == failure
    assert closed == [True]
