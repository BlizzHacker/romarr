"""Regression coverage for authenticated revalidation and shared cooldowns."""

import json
from threading import Event
from types import SimpleNamespace

import pytest

from romarr import github_metadata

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
    assert not isinstance(error.value, github_metadata.GitHubMetadataRateLimited)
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
    assert github_metadata.request_response(MAIN, headers=AUTH).status_code == 304
    with pytest.raises(github_metadata.GitHubMetadataRateLimited) as error:
        github_metadata.request_response(MAIN, headers=AUTH)
    assert error.value.retry_after == 60
    assert len(calls) == 5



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


def test_caller_times_out_without_starting_a_second_transport(monkeypatch):
    unblock = Event()
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        assert unblock.wait(5)
        return _github_reply(200)

    monkeypatch.setattr(github_metadata.requests, "get", get)
    try:
        with pytest.raises(github_metadata.GitHubMetadataError):
            github_metadata.request_response(MAIN, timeout=0.1)
        with pytest.raises(github_metadata.GitHubMetadataBusy):
            github_metadata.read_json(REPO + "/pulls")
        assert calls == [MAIN]
    finally:
        unblock.set()
        assert github_metadata._FETCH_SLOT.acquire(timeout=5)
        github_metadata._FETCH_SLOT.release()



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
