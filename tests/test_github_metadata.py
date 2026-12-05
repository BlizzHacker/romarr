"""Regression coverage for authenticated revalidation and shared cooldowns."""

import json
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
