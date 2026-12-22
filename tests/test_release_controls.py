"""Channel ranking and owner-confirmed PR metadata boundaries."""
from concurrent.futures import Future, ThreadPoolExecutor
import json
import os
import threading
import time
import pytest
from types import SimpleNamespace
from romarr import release_controls as controls


@pytest.mark.parametrize("bad", ["", "v2", "1.2.3-preview", "1.2.3-rc", "1.2.3-beta.x", "01.2.3", "1.2.3;echo bad"])
def test_unrecognized_versions_are_not_release_targets(bad):
    assert controls.version_key(bad) is None


def test_semver_stability_and_numeric_preview_order():
    versions = ["v1.10.0-alpha.2", "v1.10.0-alpha.11", "v1.10.0-beta.1", "v1.10.0-rc.1", "v1.10.0", "v1.11.0-alpha.1"]
    assert sorted(reversed(versions), key=controls.version_key) == versions


@pytest.mark.parametrize("channel,expected", [
    ("stable", ["v1.9.0"]),
    ("rc", ["v1.10.0-rc.1", "v1.9.0"]),
    ("beta", ["v1.10.0-rc.1", "v1.10.0-beta.1", "v1.9.0"]),
    ("alpha", ["v1.10.0-rc.1", "v1.10.0-beta.1", "v1.10.0-alpha.1", "v1.9.0"])])
def test_channels_exclude_less_stable_releases(channel, expected, monkeypatch):
    rows = [{"tag_name": t, "prerelease": "-" in t} for t in ["v1.9.0", "v1.10.0-alpha.1", "v1.10.0-beta.1", "v1.10.0-rc.1"]]
    rows += [{"tag_name": "v9.0.0", "draft": True}, {"tag_name": "v8.0.0", "prerelease": True}]
    monkeypatch.setattr(controls, "_get", lambda path: rows)
    assert [r["tag"] for r in controls.releases(channel)] == expected


@pytest.fixture
def catalogue_clock(monkeypatch):
    clock = SimpleNamespace(monotonic=1000, epoch=2000)
    fake_time = SimpleNamespace(monotonic=lambda: clock.monotonic, time=lambda: clock.epoch)
    monkeypatch.setattr(controls, "time", fake_time)
    monkeypatch.setattr(controls.github_metadata, "time", fake_time)
    monkeypatch.setattr(controls, "_catalogue", None)
    monkeypatch.setattr(controls, "_catalogue_retry_at", 0.0)
    monkeypatch.setattr(controls, "_catalogue_retry_seconds", 60)
    monkeypatch.setattr(controls, "_catalogue_rate_limited", False)
    return clock


def test_browsing_reuses_one_catalogue_but_install_lookup_stays_live(monkeypatch, catalogue_clock):
    calls = []
    def read(path):
        calls.append(path)
        return [{"tag_name": "v1.10.0"}, {"tag_name": "v1.11.0-beta.1", "prerelease": True}]
    monkeypatch.setattr(controls, "_get", read)
    items = controls.browse_releases("beta")["items"]
    items[0]["tag"] = "caller mutation"
    assert [item["tag"] for item in controls.browse_releases("alpha")["items"]] == ["v1.11.0-beta.1", "v1.10.0"]
    assert [item["tag"] for item in controls.browse_releases("stable")["items"]] == ["v1.10.0"]
    assert len(calls) == 1
    assert controls.releases("stable")[0]["tag"] == "v1.10.0"
    assert len(calls) == 2
    catalogue_clock.monotonic += controls._CATALOGUE_FRESH_SECONDS
    assert controls.browse_releases("stable")["items"][0]["tag"] == "v1.10.0"
    assert len(calls) == 3


def test_concurrent_cold_browsers_share_one_upstream_fetch(monkeypatch, catalogue_clock):
    entered, release, contending = threading.Event(), threading.Event(), threading.Event()
    lock = threading.Lock()
    calls = []

    def acquire(*args, **kwargs):
        if lock.locked():
            contending.set()
        return lock.acquire(*args, **kwargs)

    monkeypatch.setattr(controls, "_CATALOGUE_LOCK",
                        SimpleNamespace(acquire=acquire, release=lock.release))
    def read(path):
        calls.append(path)
        entered.set()
        assert release.wait(3)
        return [{"tag_name": "v1.10.0"}]
    monkeypatch.setattr(controls, "_get", read)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(controls.browse_releases, "alpha")
        assert entered.wait(3)
        second = pool.submit(controls.browse_releases, "stable")
        try:
            assert contending.wait(3)
        finally:
            release.set()
        assert first.result(4) == second.result(4)
    assert len(calls) == 1


def test_cold_catalogue_preserves_rate_limit_and_remaining_wait(monkeypatch, catalogue_clock):
    calls = []

    def read(channel):
        calls.append(channel)
        raise controls.github_metadata.GitHubMetadataRateLimited(90)

    monkeypatch.setattr(controls, "releases", read)
    with pytest.raises(controls.github_metadata.GitHubMetadataRateLimited):
        controls.browse_releases()
    catalogue_clock.monotonic += 45
    with pytest.raises(controls.github_metadata.GitHubMetadataRateLimited) as error:
        controls.browse_releases()
    assert error.value.retry_after == 45
    assert calls == ["alpha"]


def test_browse_uses_stale_catalogue_and_backs_off_after_failures(monkeypatch, catalogue_clock):
    calls = []
    def read(path):
        calls.append(path)
        if len(calls) > 1:
            raise controls.GitHubMetadataError()
        return [{"tag_name": "v1.10.0"}]
    monkeypatch.setattr(controls, "_get", read)
    expected = controls.browse_releases("stable")
    assert expected["stale"] is False
    saved = {**expected, "stale": True}
    catalogue_clock.monotonic += controls._CATALOGUE_FRESH_SECONDS
    assert controls.browse_releases("stable") == saved
    catalogue_clock.monotonic += 59
    assert controls.browse_releases("stable") == saved
    assert len(calls) == 2
    catalogue_clock.monotonic += 1
    assert controls.browse_releases("stable") == saved
    assert len(calls) == 3
    catalogue_clock.monotonic += 119
    assert controls.browse_releases("stable") == saved
    assert len(calls) == 3
    catalogue_clock.monotonic += controls._CATALOGUE_STALE_SECONDS
    with pytest.raises(controls.GitHubMetadataError):
        controls.browse_releases("stable")


@pytest.mark.parametrize(("status", "headers", "delay"), [
    (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "2600"}, 600),
    (429, {"Retry-After": "90"}, 90),
    (429, {}, 60),
    (403, {"Retry-After": "60"}, 60),
    (200, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "2600"}, 600),
])
def test_rate_backoff_blocks_new_metadata_until_github_window_ends(
        monkeypatch, catalogue_clock, status, headers, delay):
    calls = []
    class Reply:
        status_code = status
        def __enter__(self):
            self.headers = headers
            return self
        def __exit__(self, *args):
            pass
        def iter_content(self, size):
            yield b'[{"tag_name":"v1.10.0"}]'
    def fetch(url, deadline, request_headers, validator):
        calls.append(url)
        reply = Reply()
        reply.headers = headers
        return reply

    monkeypatch.setattr(controls.github_metadata, "_fetch_response", fetch)
    if status == 200:
        assert controls.browse_releases("stable")["items"][0]["tag"] == "v1.10.0"
    else:
        with pytest.raises(controls.GitHubMetadataError):
            controls.browse_releases("stable")
        with pytest.raises(controls.GitHubMetadataError):
            controls.browse_releases("beta")
    # A live check still obeys the pause rather than treating cached data as live.
    catalogue_clock.monotonic += delay - 1
    with pytest.raises(controls.GitHubMetadataError):
        controls._get("/commits/main")
    assert len(calls) == 1
    catalogue_clock.monotonic += 1
    if status == 200:
        controls._get("/commits/main")
    else:
        with pytest.raises(controls.GitHubMetadataError):
            controls._get("/commits/main")
    assert len(calls) == 2


def test_deadline_releases_caller_but_keeps_the_in_flight_slot(monkeypatch):
    slot = threading.Lock()
    entered, release = threading.Event(), threading.Event()

    def read(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return {}

    class StartedFuture(Future):
        def result(self, timeout=None):
            assert entered.wait(3)
            return super().result(timeout=timeout)

    monkeypatch.setattr(controls.github_metadata, "_android_runtime", lambda: True)
    monkeypatch.setattr(controls.github_metadata, "_FETCH_SLOT", slot)
    monkeypatch.setattr(controls.github_metadata, "_fetch_response", read)
    monkeypatch.setattr(controls.github_metadata, "Future", StartedFuture)
    try:
        with pytest.raises(controls.GitHubMetadataError):
            controls._get("/commits/main", deadline=time.monotonic() + 0.2)
        assert entered.is_set()
        with pytest.raises(controls.GitHubMetadataBusy):
            controls._get("/commits/main")
    finally:
        release.set()
        assert slot.acquire(timeout=5)
        slot.release()


def test_authenticated_request_has_its_own_pause_and_does_not_follow_redirects(monkeypatch):
    calls = []
    class Reply:
        status_code = 302
        headers = {"X-RateLimit-Remaining": "0"}
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass

    def get(url, **kwargs):
        calls.append((url, kwargs))
        return Reply()

    monkeypatch.setattr(controls.github_metadata, "_rate_pause_until", time.monotonic() + 60)
    monkeypatch.setattr(controls.requests, "get", get)
    for _ in range(2):
        with pytest.raises(controls.GitHubMetadataError):
            controls._get("/commits/main", repository="example/plugins", token="hub-token")
    assert len(calls) == 1
    url, options = calls[0]
    assert url == "https://api.github.com/repos/example/plugins/commits/main"
    assert options["headers"]["Authorization"] == "Bearer hub-token"
    assert options["allow_redirects"] is False


@pytest.mark.parametrize("legacy_transport", [False, True])
def test_deadline_reader_checks_between_partial_reads(monkeypatch, catalogue_clock, legacy_transport):
    def partial_read(size, *, decode_content):
        assert size == 65536 and decode_content
        catalogue_clock.monotonic += 1
        return b"{"

    class Reply:
        status_code = 200
        headers = {}
        raw = SimpleNamespace() if legacy_transport else SimpleNamespace(read1=partial_read)
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def iter_content(self, size):
            assert legacy_transport and size == 1
            catalogue_clock.monotonic += 1
            yield b"{"

    def get(url, **kwargs):
        assert kwargs["timeout"] == 1
        return Reply()

    monkeypatch.setattr(controls.requests, "get", get)
    with pytest.raises(controls.GitHubMetadataError):
        controls._read("/commits/main", repository="example/plugins", token="",
                       deadline=catalogue_clock.monotonic + 1)


def metadata(monkeypatch, *, checks=None, draft=False, state="open", repo=controls.REPO):
    row = {"number": 201, "title": "Fixture PR", "state": state, "draft": draft,
           "user": {"login": "fixture"}, "head": {"sha": "a" * 40},
           "base": {"sha": "b" * 40, "ref": "main", "repo": {"full_name": repo}}}
    checks = checks if checks is not None else [{"name": "test", "status": "completed", "conclusion": "success"}]
    monkeypatch.setattr(controls, "_get", lambda path: row if path.startswith("/pulls/") else
                        {"statuses": [], "state": "pending", "total_count": 0} if "/status?" in path else
                        {"check_runs": checks, "total_count": len(checks)})
    return row


def test_pr_identity_and_ci_are_explicit(monkeypatch):
    metadata(monkeypatch)
    result = controls.inspect_pr(201)
    assert result["head"] == "a" * 40 and result["base"] == "b" * 40
    assert result["checks_passed"] and result["source_ref"] == "refs/pull/201/head"


@pytest.mark.parametrize("field", ["head", "base"])
def test_pr_rejects_numeric_sha_even_when_it_has_forty_digits(monkeypatch, field):
    """Reject malformed GitHub data before requesting checks or using a revision."""
    row = metadata(monkeypatch)
    row[field]["sha"] = 10**39
    with pytest.raises(ValueError, match="GitHub did not return exact source identities"):
        controls.inspect_pr(201)


@pytest.mark.parametrize("checks", [[], [{"name": "CodeRabbit", "status": "completed", "conclusion": "success"}],
    [{"name": "test", "status": "completed", "conclusion": "failure"}],
    [{"name": "test", "status": "in_progress", "conclusion": None}]])
def test_missing_failed_pending_or_bot_only_checks_never_qualify(checks, monkeypatch):
    metadata(monkeypatch, checks=checks)
    assert not controls.inspect_pr(201)["checks_passed"]


@pytest.mark.parametrize("number", [True, 0, -1, 1.2, "201", "1;echo bad", 1000000])
def test_only_bounded_numeric_prs_are_accepted(number):
    with pytest.raises(ValueError): controls.inspect_pr(number)


def test_other_repository_cannot_supply_preview_code(monkeypatch):
    metadata(monkeypatch, repo="other/project")
    with pytest.raises(ValueError): controls.inspect_pr(201)


def test_changed_source_or_missing_consent_blocks_before_source_mutation(monkeypatch):
    metadata(monkeypatch)
    service = SimpleNamespace()
    for payload in [{}, {"confirm": True, "number": 201, "head": "c" * 40, "base": "b" * 40},
                    {"confirm": True, "number": 201, "head": "a" * 40, "base": "b" * 40, "acknowledgement": "yes"}]:
        with pytest.raises(ValueError): controls.apply_pr(service, payload)


def test_immutable_install_reports_guidance_without_launch(monkeypatch):
    metadata(monkeypatch)
    monkeypatch.setattr(controls.selfupdate, "detect", lambda: SimpleNamespace(can_apply=False, detail="Bundled app"))
    result = controls.apply_pr(SimpleNamespace(), {"confirm": True, "number": 201, "head": "a" * 40,
        "base": "b" * 40, "acknowledgement": "APPLY PR #201"})
    assert not result["ok"] and "separately built" in result["guidance"]



def test_malformed_catalogue_records_a_controlled_channel_check_failure(monkeypatch):
    monkeypatch.setattr(controls, "_get", lambda path: {"unexpected": "object"})
    observed = []
    service = SimpleNamespace(_record_update_check=lambda *args, **kwargs: observed.append((args, kwargs)))
    assert controls.check_channel(service, "rc", "1.0.0")["ok"] is False
    assert observed[0][0] == ("error", "release_catalogue_unavailable")
    assert observed[0][1]["checked_channel"] == "rc"


def test_release_catalogue_checks_later_pages_for_eligible_stable(monkeypatch):
    """A first page full of prereleases must not hide an older stable publication."""
    calls = []
    def pages(path):
        calls.append(path)
        return ([{"tag_name": "v1.11.0-alpha.%s" % i, "prerelease": True} for i in range(60)]
                if "page=1" in path else [{"tag_name": "v1.10.0", "prerelease": False}])
    monkeypatch.setattr(controls, "_get", pages)
    assert controls.releases("stable")[0]["tag"] == "v1.10.0"
    assert len(calls) == 2


@pytest.mark.parametrize("state", ["failure", "error", "pending"])
def test_failing_or_pending_commit_status_blocks_otherwise_green_checks(monkeypatch, state):
    metadata(monkeypatch)
    original = controls._get
    monkeypatch.setattr(controls, "_get", lambda path:
        {"statuses": [{"state": state}], "state": state, "total_count": 1}
        if "/status?" in path else original(path))
    assert not controls.inspect_pr(201)["checks_passed"]


def test_busy_worker_cannot_remove_existing_preview_marker(tmp_path, monkeypatch):
    """A refused launch must never touch provenance owned by an existing updater."""
    metadata(monkeypatch)
    monkeypatch.setattr(controls.selfupdate, "detect", lambda: SimpleNamespace(can_apply=True))
    monkeypatch.setattr(controls.selfupdate, "queue_busy", lambda queue: False)
    invoked = []
    def busy(*args, prepare=None, **kwargs):
        invoked.append(prepare)
        return {"ok": False, "busy": True}
    monkeypatch.setattr(controls.update_safety, "launch", busy)
    import threading
    service = SimpleNamespace(_lock=threading.Lock(), queue=[])
    result = controls.apply_pr(service, {"confirm": True, "number": 201, "head": "a" * 40,
        "base": "b" * 40, "acknowledgement": "APPLY PR #201"})
    assert result["busy"] and invoked and callable(invoked[0])


def test_transport_errors_never_echo_authentication_values(monkeypatch):
    def denied(path, *, repository, token, deadline):
        raise controls.requests.exceptions.InvalidHeader("invalid private-fixture-key")
    monkeypatch.setattr(controls, "_read", denied)
    with pytest.raises(ValueError) as caught:
        controls._get("/releases?per_page=60&page=1")
    assert "private-fixture-key" not in str(caught.value)


@pytest.mark.parametrize("status", [200, 302, 403])
def test_preview_revision_checks_the_named_github_repository(monkeypatch, status, caplog):
    """Reuse the bounded GitHub reader and deny redirects for authenticated requests."""
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic-secret-marker")
    payload = {"number": 42, "state": "open", "head": {"sha": "a" * 40}}

    class GitHubReply:
        status_code = status
        headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1234567890",
                   "Retry-After": "60"} if status == 403 else {}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def iter_content(self, chunk_size):
            assert 0 < chunk_size <= 65536
            yield json.dumps(payload).encode()

    def get(url, *, headers, timeout, stream, allow_redirects):
        assert url == "https://api.github.com/repos/Example/romarr/pulls/42"
        assert headers["Authorization"] == "Bearer synthetic-secret-marker"
        assert 0 < timeout <= 10 and stream and not allow_redirects
        return GitHubReply()

    monkeypatch.setattr(controls.requests, "get", get)
    if status == 200:
        assert controls.preview_revision("Example/romarr", 42, "head") == ("open", "a" * 40)
    else:
        with pytest.raises(controls.GitHubMetadataError) as caught:
            controls.preview_revision("Example/romarr", 42, "head")
        assert caught.value.reason == ("rate_limited" if status == 403 else "http_error")
        assert f"repository=Example/romarr operation=/pulls/42 status={status}" in caplog.text
        if status == 403:
            assert "rate_limit_remaining=0 rate_limit_reset=1234567890 retry_after=60" in caplog.text
        assert "synthetic-secret-marker" not in caplog.text


@pytest.mark.parametrize("mergeable,expected", [(True, "b" * 40), (False, None), (None, None)])
def test_preview_merge_does_not_fall_back_to_the_pr_head(monkeypatch, mergeable, expected):
    """Use GitHub's generated merge revision only after GitHub verifies it."""
    monkeypatch.setattr(controls, "_get", lambda path, *, repository, deadline: {
        "number": 42, "state": "open", "head": {"sha": "a" * 40},
        "mergeable": mergeable, "merge_commit_sha": "b" * 40,
    })
    assert controls.preview_revision("Example/romarr", 42, "merge") == (
        "pending" if mergeable is None else "open", expected)


@pytest.mark.parametrize("value", [[], None, 42, {"head": 1},
    {"head": "a" * 40, "backup_id": 1}, {"number": True, "head": "a" * 40}])
def test_malformed_preview_marker_is_not_active(tmp_path, value):
    root = tmp_path / "repo"; (root / ".git").mkdir(parents=True)
    (root / ".git/romarr-preview.json").write_text(json.dumps(value))
    assert controls.active_preview(SimpleNamespace(repo=str(root))) is None


@pytest.mark.parametrize("path,value", [("/pulls/201", []), ("/pulls/201", {"number": 201, "head": []}),
    ("/check-runs?", []), ("/check-runs?", {"check_runs": [None], "total_count": 1}),
    ("/check-runs?", {"check_runs": [{"conclusion": []}], "total_count": 1}),
    ("/status?", []), ("/status?", {"statuses": [None], "total_count": 1})])
def test_malformed_metadata_fails_with_validation_error(monkeypatch, path, value):
    metadata(monkeypatch)
    actual = controls._get
    monkeypatch.setattr(controls, "_get", lambda requested: value if path in requested else actual(requested))
    with pytest.raises(ValueError): controls.inspect_pr(201)


def test_pr_catalogue_only_offers_inspectable_targets(monkeypatch):
    """Use the official base filter and exclude unsupported catalogue rows."""
    eligible = metadata(monkeypatch)
    rows = [eligible, {**eligible, "number": 202, "draft": True},
            {**eligible, "number": 203, "state": "closed"},
            {**eligible, "number": 204, "base": {**eligible["base"], "ref": "develop"}},
            {**eligible, "number": 205, "base": {**eligible["base"], "repo": {"full_name": "other/project"}}},
            {**eligible, "number": 206, "head": {"sha": "invalid"}},
            {**eligible, "number": 1000000}]
    def read_catalogue(path):
        assert path == "/pulls?state=open&base=main&per_page=30"
        return rows
    monkeypatch.setattr(controls, "_get", read_catalogue)
    result = controls.list_prs()
    assert [row["number"] for row in result["items"]] == [201, 202]
    assert result["next_page"] is None


def test_pr_catalogue_keeps_next_page_when_some_rows_are_filtered(monkeypatch):
    eligible = metadata(monkeypatch)
    rows = [eligible] + [{**eligible, "state": "closed"}] * 29

    def read_catalogue(path):
        assert path == "/pulls?state=open&base=main&per_page=30&page=2"
        return rows

    monkeypatch.setattr(controls, "_get", read_catalogue)
    result = controls.list_prs(2)
    assert [row["number"] for row in result["items"]] == [201]
    assert result["next_page"] == 3


@pytest.mark.parametrize("state,branch,message", [
    ("closed", "main", "PR #201 is closed"),
    ("open", "develop", "Choose a pull request targeting official ROMarr’s main branch."),
])
def test_pr_inspection_explains_ineligible_target(monkeypatch, state, branch, message):
    """Explain why an existing PR cannot be inspected."""
    row = metadata(monkeypatch, state=state)
    row["base"]["ref"] = branch
    with pytest.raises(ValueError, match=message):
        controls.inspect_pr(201)

def test_release_highlights_use_published_notes(monkeypatch):
    monkeypatch.setattr(controls, "_get", lambda path: [{
        "tag_name": "v1.9.0",
        "body": "Download instructions\n\n<!--\n## Highlights\n- Internal note\n-->\n## Highlights\n"
                "- Better [release browsing](https://example.com)\n"
                "- Clearer update status\n\n## Contributors\n- Example",
    }])
    rows = controls.releases("stable")
    assert rows[0]["highlights"] == ["Better release browsing", "Clearer update status"]


def test_preview_commit_dates_share_the_remaining_budget(monkeypatch):
    """Optional dates cannot extend a PR check past its overall deadline."""
    now = 100
    deadlines = []

    def get(path, *, repository, deadline):
        nonlocal now
        deadlines.append(deadline)
        now = deadline
        raise controls.GitHubMetadataError()

    monkeypatch.setattr(controls.time, "monotonic", lambda: now)
    monkeypatch.setattr(controls, "_get", get)
    assert controls.preview_commit_time("Example/romarr", "b" * 40, deadline=102) == ""
    assert controls.preview_commit_time("Example/romarr", "a" * 40, deadline=102) == ""
    assert deadlines == [102]


@pytest.mark.parametrize("encrypted", [False, True])
def test_a_preview_backs_up_the_state_the_database_holds(tmp_path, monkeypatch, encrypted):
    """Of now, not of the file from before the move; and none in the clear when it is encrypted."""
    from romarr import state_crypto
    from romarr.state_db import StateDatabase, parse_url
    from romarr.store import Store
    env = {}
    if encrypted:
        pytest.importorskip("cryptography")
        if os.name == "nt":
            pytest.skip("encrypted state needs POSIX")
        keys = tmp_path / "keys"
        keys.mkdir(mode=0o700)
        state_crypto.create_key(keys)
        env = {"ROMARR_ENCRYPT_STATE": "1", "ROMARR_KEYS_DIR": str(keys)}
    store = Store(tmp_path / "romarr.json",
                  StateDatabase(parse_url(f"sqlite:///{tmp_path / 'state.db'}")), env=env)
    store.settings["_api_key"] = "fixture-secret"
    store.save(raise_on_error=True)

    metadata(monkeypatch)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setattr(controls.selfupdate, "detect", lambda: SimpleNamespace(can_apply=True, repo=str(repo)))
    monkeypatch.setattr(controls.selfupdate, "queue_busy", lambda queue: False)
    monkeypatch.setattr(controls.update_safety, "_cmd", lambda *args, **_kwargs: "a" * 40)
    monkeypatch.setattr(controls.update_safety, "launch", lambda *_args, prepare, **_kwargs: prepare(
        {"gitdir": repo / ".git", "repo": repo, "commit": "c" * 40, "branch": "main"}) or {"ok": True})
    service = SimpleNamespace(_lock=threading.Lock(), queue=[], store=store)
    body = {"confirm": True, "number": 201, "head": "a" * 40, "base": "b" * 40,
            "acknowledgement": "APPLY PR #201"}
    backups = repo / ".git" / "romarr-preview-backups"
    try:
        if encrypted:
            with pytest.raises(ValueError, match="Encrypted database state"):
                controls.apply_pr(service, body)
            assert not backups.exists()
        else:
            controls.apply_pr(service, body)
            backup, = backups.glob("*.config.json")
            assert json.loads(backup.read_text(encoding="utf-8")) == json.loads(store.document_text())
            assert "fixture-secret" in backup.read_text(encoding="utf-8")
    finally:
        store.close()
