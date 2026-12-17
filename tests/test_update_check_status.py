"""Update-check status and manual safety regressions at the service boundary."""

from datetime import datetime, timezone
import threading
from contextvars import ContextVar

import pytest
import requests

from romarr import github_metadata, nightly, selfupdate
from romarr.app import ROMarr
from romarr.scheduler import RetryJobSoon, Scheduler
from romarr.version import UNKNOWN_VERSION


@pytest.fixture(autouse=True)
def _service_defaults(monkeypatch):
    """Run disposable services without a scheduler or an inherited release channel."""
    monkeypatch.setattr(Scheduler, "start", lambda self: None)
    monkeypatch.setattr("romarr.app.INSTALLED_VERSION", UNKNOWN_VERSION)
    monkeypatch.setattr(nightly, "git_checkout_revision", lambda env: "")


def _svc(tmp_path):
    """Create a service with a disposable state file and a stopped scheduler."""
    return ROMarr(env={"ROMARR_DATA": str(tmp_path / "romarr.json")})


class Release:
    """Simulate a successful GitHub latest-release JSON response."""

    status_code = 200
    headers = {}

    def raise_for_status(self):
        """Emulate the no-error path of requests.Response."""
        return None

    def json(self):
        """Provide a fixed, parseable release newer than the pinned test build."""
        return {"tag_name": "v1.8.2", "html_url": "https://example.test/release"}


def test_initial_status_is_never_checked_even_with_legacy_cached_flag(tmp_path):
    """Ignore legacy cached availability until a validated comparison exists."""
    svc = _svc(tmp_path)
    svc.store.settings["_latest_version"] = "9.9.9"
    svc.store.settings["_update_available"] = True
    status = svc.update_status()
    assert status["check_status"]["state"] == "never_checked"
    assert status["update_available"] is False
    assert svc.stats()["update_available"] is False


def test_failed_checks_keep_the_last_successful_channel_and_version(tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    svc._record_update_check("available", "stable_release_version",
                             checked_channel="stable", latest="1.8.2")
    stamp = svc.update_status()["check_status"]["last_success_at"]
    assert stamp
    svc._record_update_check("error", "request_failed", checked_channel="stable",
                             latest="9.9.9", error="test failure")
    status = svc.update_status()
    check = status["check_status"]
    assert check["state"] == "error" and not status["update_available"]
    assert (check["last_success_channel"], check["last_success_version"],
            check["last_success_at"]) == ("stable", "1.8.2", stamp)


def test_successful_checks_have_distinct_ids_at_the_same_timestamp(tmp_path, monkeypatch):
    """Preserve the last successful ID through failures and distinguish fast checks."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    class FixedTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 29, tzinfo=timezone.utc)

    monkeypatch.setattr("romarr.app.datetime", FixedTime)

    def record(state, request_id=""):
        svc._record_update_check(state, "test", checked_channel="stable", latest="1.8.2",
                                 request_id=request_id)
        return svc.update_status()["check_status"]

    first = record("available", "a" * 32)
    failed = record("error", "b" * 32)
    second = record("available")
    assert first["last_success_request_id"] == failed["last_success_request_id"] == "a" * 32
    assert second["last_success_request_id"] == ""
    assert first["last_success_at"] == second["last_success_at"]
    assert failed["last_success_id"] == first["last_success_id"]
    assert first["last_success_id"] and second["last_success_id"]
    assert second["last_success_id"] != first["last_success_id"]


@pytest.mark.parametrize("daily_checks", [True, False])
def test_manual_command_cannot_notify_or_auto_apply(tmp_path, monkeypatch, daily_checks):
    """Allow Check now either way, without notifying or applying an update."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    svc.store.update_settings({"auto_update": True, "update_check": daily_checks})
    monkeypatch.setattr(requests, "get", lambda *a, **kw: Release())
    notified, applied = [], []
    monkeypatch.setattr(svc, "notify", lambda *a: notified.append(a))
    monkeypatch.setattr(svc, "apply_update", lambda: applied.append(True))
    out = svc.run_command("UpdateCheck")
    assert out["ok"] and out["state"] == "available"
    assert notified == [] and applied == []
    status = svc.update_status()
    assert status["check_status"]["state"] == "available"
    assert status["check_status"]["last_success_at"]
    assert status["check_status"]["last_attempt_at"]


def test_scheduled_check_preserves_opted_in_apply_and_notify_once(tmp_path, monkeypatch):
    """Preserve scheduled application and one notification per release."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    svc.store.settings["auto_update"] = True
    monkeypatch.setattr(requests, "get", lambda *a, **kw: Release())
    notified, applied = [], []
    monkeypatch.setattr(svc, "notify", lambda *a: notified.append(a))
    monkeypatch.setattr(svc, "apply_update", lambda **kwargs: applied.append(kwargs)
                        or {"ok": True, "message": "started"})
    assert svc.check_update()["ok"]
    assert svc.check_update()["ok"]
    assert len(notified) == 1
    assert len(applied) == 2  # Existing once-per-daily-sweep apply semantics.
    assert applied == [
        {"expected_channel": "stable", "expected_release": "1.8.2"},
        {"expected_channel": "stable", "expected_release": "1.8.2"},
    ]


def test_failed_check_clears_availability_without_erasing_last_success(
        tmp_path, monkeypatch):
    """Keep the previous successful comparison while recording network failure."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    monkeypatch.setattr(svc, "notify", lambda *a: [])
    monkeypatch.setattr(requests, "get", lambda *a, **kw: Release())
    assert svc.run_command("UpdateCheck")["ok"]
    before = svc.update_status()["check_status"]["last_success_at"]
    assert svc.update_status()["update_available"]
    monkeypatch.setattr(requests, "get", lambda *a, **kw: (_ for _ in ()).throw(
        requests.ConnectionError("offline")))
    out = svc.run_command("UpdateCheck")
    status = svc.update_status()
    assert out["ok"] is False
    assert status["check_status"]["state"] == "error"
    assert status["check_status"]["reason"] == "request_failed"
    assert status["check_status"]["last_success_at"] == before
    assert status["check_status"]["last_error"]
    assert any("operation=/releases/latest" in row["message"]
               for row in svc.logring.tail(level="WARNING")["items"])
    assert status["latest_version"] == "1.8.2"
    assert status["update_available"] is False
    assert svc.stats()["update_available"] is False


def test_worker_status_failure_is_logged_once_until_recovery(tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    monkeypatch.setattr(selfupdate, "worker_reserved", lambda _: None)
    for _ in range(2):
        assert svc.update_status()["worker_reserved"] is None
    def warning_count():
        return sum(row["message"] == "Could not verify Git updater status"
                   for row in svc.logring.tail(level="WARNING")["items"])

    assert warning_count() == 1

    monkeypatch.setattr(selfupdate, "worker_reserved", lambda _: False)
    assert svc.update_status()["worker_reserved"] is False
    monkeypatch.setattr(selfupdate, "worker_reserved", lambda _: None)
    assert svc.update_status()["worker_reserved"] is None
    assert warning_count() == 2


def test_unknown_build_has_unknown_state_not_current(tmp_path, monkeypatch):
    """Expose unversioned builds as unknown rather than current."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "0.0.0+unknown")
    monkeypatch.setattr(requests, "get", lambda *a, **kw: Release())
    out = svc.run_command("UpdateCheck")
    assert out["indeterminate"]
    assert svc.update_status()["check_status"]["state"] == "unknown"
    assert svc.update_status()["update_available"] is False


def test_nightly_channel_requires_separate_revision_check(tmp_path, monkeypatch):
    """Avoid comparing a nightly checkout with a stable release tag."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    svc.store.settings.update({"update_channel": "nightly", "auto_update": True})
    monkeypatch.setattr("romarr.app.get_build_info", lambda version: {"type": "unknown"})
    monkeypatch.setattr(selfupdate, "detect", lambda root=None:
                        selfupdate.Environment(kind="docker", detail="image"))
    monkeypatch.setattr(requests, "get", lambda *a, **kw: (_ for _ in ()).throw(
        AssertionError("nightly checks must not query stable releases")))
    monkeypatch.setattr(svc, "apply_update", lambda: (_ for _ in ()).throw(
        AssertionError("nightly check must not auto-apply a stable tag")))
    out = svc.check_update()
    assert out["indeterminate"]
    st = svc.update_status()
    assert st["check_status"]["reason"] == "nightly_build_unverified"
    assert st["settings"]["auto_update"] is True
    assert st["settings"]["auto_update_effective"] is False


@pytest.mark.parametrize("install", ["docker", "none", "git"])
def test_tagged_release_checks_stable_with_old_nightly_setting(tmp_path, monkeypatch, install):
    """A release replaces the stale channel and invalidates the old check receipt."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.20.0")
    monkeypatch.setattr("romarr.app.get_build_info", lambda version: {
        "type": "release", "source_repository": "BlizzHacker/romarr",
        "source_ref": "refs/tags/v1.20.0", "source_revision": "a" * 40,
    })
    monkeypatch.setattr(selfupdate, "detect", lambda: selfupdate.Environment(kind=install))
    svc.store.settings["update_channel"] = "nightly"
    svc._record_update_check("current", "nightly_revision_equal", checked_channel="nightly",
                             checked_revision="b" * 40, latest_revision="b" * 40)
    before = svc.update_status()
    assert before["settings"]["update_channel"] == "stable"
    assert before["settings"]["update_channel_managed"]
    assert before["check_status"]["reason"] == "build_or_channel_changed"
    calls = []
    monkeypatch.setattr(requests, "get", lambda url, **kw: calls.append(url) or Release())
    assert svc.run_command("UpdateCheck")["state"] == "current"
    assert svc.update_status()["check_status"]["last_success_channel"] == "stable"
    assert calls == ["https://api.github.com/repos/BlizzHacker/romarr/releases/latest"]


@pytest.mark.parametrize(("version", "channel"), [
    ("1.20.0", "stable"), ("1.20.0a1", "alpha"), ("1.20.0b2", "beta"), ("1.20.0rc3", "rc"),
])
def test_bundle_release_channel_from_version(tmp_path, monkeypatch, version, channel):
    """Use native package version metadata even without generated source provenance."""
    monkeypatch.setattr("romarr.app.VERSION", version)
    monkeypatch.setattr("romarr.app.INSTALLED_VERSION", version)
    monkeypatch.setattr("romarr.app.get_build_info", lambda _: {"type": "unknown"})
    monkeypatch.setattr(selfupdate, "detect", lambda: selfupdate.Environment(kind="none"))
    svc = _svc(tmp_path)
    svc.store.settings["update_channel"] = "nightly"
    assert svc.safe_settings()["update_channel"] == channel
    from romarr import release_controls

    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: Release())
    seen = []
    monkeypatch.setattr(release_controls, "releases",
                        lambda requested: seen.append(requested) or [{"tag": "v1.21.0"}])
    assert svc.run_command("UpdateCheck")["state"] == ("current" if channel == "stable" else "available")
    assert seen == ([] if channel == "stable" else [channel])
    assert svc.update_status()["check_status"]["last_success_channel"] == channel


def test_official_main_build_checks_nightly_with_old_stable_setting(tmp_path, monkeypatch):
    """A Nightly follows official main even when the previous build used Stable."""
    from romarr import nightly

    revision = "a" * 40
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.get_build_info", lambda _: {
        "type": "development", "source_repository": nightly.OFFICIAL_REPOSITORY,
        "source_ref": nightly.MAIN_REF, "source_revision": revision,
    })
    monkeypatch.setattr(selfupdate, "detect", lambda: selfupdate.Environment(kind="docker"))
    svc.store.settings["update_channel"] = "stable"

    def compare(running, *_):
        assert running == revision
        return {"state": "current", "reason": "nightly_revision_equal", "latest_revision": revision}

    monkeypatch.setattr(nightly, "compare_main_revision", compare)
    assert svc.run_command("UpdateCheck")["state"] == "current"
    assert svc.update_status()["check_status"]["last_success_channel"] == "nightly"


def test_unversioned_official_main_checkout_uses_startup_revision(tmp_path, monkeypatch):
    """A clean official Git source install keeps following the verified startup revision."""
    from romarr import nightly

    env = selfupdate.Environment(kind="git", repo=str(tmp_path), branch="main", commit="aaaaaaa")
    monkeypatch.setattr(selfupdate, "detect", lambda: env)
    monkeypatch.setattr(nightly, "git_checkout_revision", lambda _: "a" * 40)
    monkeypatch.setattr("romarr.app.get_build_info", lambda _: {"type": "unknown"})
    monkeypatch.setattr("romarr.app.INSTALLED_VERSION", "0.0.0+unknown")
    svc = _svc(tmp_path)
    settings = svc.update_status()["settings"]
    assert settings["update_channel_managed"]
    assert settings["update_channel"] == "nightly"


@pytest.mark.parametrize("before,after,install_ok,outcome", [
    ("a" * 40, "a" * 40, True, "unchanged"),
    ("a" * 40, "b" * 40, True, "updated"),
    ("", "b" * 40, True, "unverified"),
    ("a" * 40, "", True, "unverified"),
    ("a" * 40, "a" * 40, False, "failed"),
])
def test_plugin_update_reports_verified_revision_changes(
        tmp_path, monkeypatch, before, after, install_ok, outcome):
    """Report only changed registry commits as updates, independently of CLI success."""
    import json
    from romarr import hub

    svc = _svc(tmp_path)
    monkeypatch.setattr(hub, "HOME", tmp_path)
    monkeypatch.setattr(selfupdate, "detect", lambda: selfupdate.Environment(kind="docker"))
    state = tmp_path / "state.json"

    def write_state(commit):
        state.write_text(json.dumps({"example": {
            "source": "example", "ref": "stable", "commit": commit,
        }}), encoding="utf-8")

    def run_install(*args):
        assert args == ("plugin", "install", "example", "--ref", "stable")
        if install_ok:
            write_state(after)
        return {"ok": install_ok, "err": "fetch failed" if not install_ok else ""}

    write_state(before)
    monkeypatch.setattr(hub, "_run_cli", run_install)
    result = svc.run_command("PluginUpdate")
    assert result["ok"] is install_ok
    for key in ("updated", "unchanged", "unverified", "failed"):
        assert ("example" in result[key]) == (key == outcome)
    assert (result["message"] == "No plugin updates found.") == (outcome == "unchanged")


def test_docker_configured_auto_apply_is_not_effective(tmp_path, monkeypatch):
    """Expose a saved preference without claiming Docker can self-update."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    svc.store.settings["auto_update"] = True
    monkeypatch.setattr(selfupdate, "detect", lambda root=None:
                        selfupdate.Environment(kind="docker", detail="image"))
    status = svc.update_status()
    assert status["settings"]["auto_update"] is True
    assert status["settings"]["auto_update_effective"] is False
    assert status["settings"]["auto_update_reason"] == "install_cannot_self_update"


@pytest.mark.parametrize("channel", ["stable", "nightly", "beta"])
def test_metadata_contention_returns_busy_without_recording_failure(tmp_path, monkeypatch, channel):
    svc = _svc(tmp_path)
    monkeypatch.setattr(svc, "_effective_update_channel", lambda settings: channel)
    monkeypatch.setattr(nightly, "running_main_revision", lambda *args, **kwargs: "a" * 40)
    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: pytest.fail("Unexpected GitHub request"))
    previous = svc.update_status()["check_status"]

    with github_metadata._FETCH_SLOT:
        result = svc.run_command("UpdateCheck")

    assert result["ok"] is False
    assert result["busy"] is True
    assert result["update_available"] is False
    assert svc.update_status()["check_status"] == previous


@pytest.mark.parametrize("channel", ["stable", "nightly", "beta"])
def test_metadata_cooldown_defers_scheduled_update_and_keeps_saved_status_durable(
        tmp_path, monkeypatch, channel):
    svc = _svc(tmp_path)
    monkeypatch.setattr(svc, "_installed_update_channel", lambda: channel)
    monkeypatch.setattr(nightly, "running_main_revision", lambda *_a, **_kw: "a" * 40)
    monkeypatch.setattr(github_metadata, "_pause_remaining", lambda _credential: 45)
    monkeypatch.setattr(requests, "get", lambda *_a, **_kw: pytest.fail("Unexpected GitHub request"))

    result = svc.check_update(manual=True)
    assert result["reason"] == "rate_limited"
    assert result["retry_after"] == 45
    assert result["message"] == "GitHub rate limit · Retry in 45 sec"
    assert svc.store.settings["_update_error"] == "GitHub rate limit reached."
    svc.store.settings["_update_error"] = result["message"]
    assert svc.update_status()["check_status"]["last_error"] == "GitHub rate limit reached."

    with pytest.raises(RetryJobSoon, match="GitHub rate limit reached") as deferred:
        svc._scheduled_update_check()
    assert deferred.value.delay == 45


def test_in_flight_manual_check_returns_busy_without_second_request(
        tmp_path, monkeypatch):
    """Reject overlapping manual checks without extra network requests."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    started, release = threading.Event(), threading.Event()
    count = []
    original_get = requests.get

    def blocking_get(url, *args, **kwargs):
        """Hold the release lookup without intercepting other background HTTP calls."""
        if url != svc.RELEASES_URL:
            return original_get(url, *args, **kwargs)
        count.append(1)
        started.set()
        assert release.wait(5)
        return Release()
    monkeypatch.setattr(requests, "get", blocking_get)
    errors = []
    def run_first():
        """Collect any failure from the in-flight worker thread."""
        try:
            svc.run_command("UpdateCheck")
        except BaseException as err:
            errors.append(err)
    t = threading.Thread(target=run_first)
    t.start()
    try:
        assert started.wait(5)
        second = svc.run_command("UpdateCheck")
        assert second["busy"] is True
        assert svc.update_status()["check_status"]["in_progress"] is True
    finally:
        release.set()
        t.join(5)
    assert not t.is_alive()
    assert not errors
    assert count == [1]


def test_saved_verdict_is_invalid_after_channel_or_build_change(
        tmp_path, monkeypatch):
    """Invalidate previous verdicts after changing the comparator identity."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    monkeypatch.setattr(requests, "get", lambda *a, **kw: Release())
    assert svc.run_command("UpdateCheck")["ok"]
    svc.store.settings["update_channel"] = "nightly"
    assert svc.update_status()["check_status"]["state"] == "unknown"
    assert svc.update_status()["update_available"] is False
    svc.store.settings["update_channel"] = "stable"
    monkeypatch.setattr("romarr.app.VERSION", "1.8.3")
    assert svc.update_status()["check_status"]["reason"] == "build_or_channel_changed"
    assert svc.update_status()["update_available"] is False


def test_prerelease_dates_are_bound_to_the_installed_version(tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.20.0b1")
    svc.store.settings["update_channel"] = "beta"
    calls = []

    def catalogue(channel):
        calls.append(channel)
        return [
            {"tag": "v1.20.0-beta.2", "published": "2026-12-03T13:00:00Z"},
            {"tag": "v1.20.0-beta.1", "published": "2026-12-02T09:00:00Z"},
        ]

    monkeypatch.setattr("romarr.release_controls.releases", catalogue)
    result = svc.run_command("UpdateCheck")
    assert result["state"] == "available"
    assert calls == ["beta"]
    check = svc.update_status()["check_status"]
    assert check["last_success_build_date"] == "2026-12-03"
    assert check["installed_build_date"] == "2026-12-02"
    assert check["installed_build_at"] == "2026-12-02T09:00:00+00:00"

    monkeypatch.setattr("romarr.app.VERSION", "1.20.0b2")
    assert svc.update_status()["check_status"]["installed_build_date"] == ""


def test_invalid_release_payload_does_not_overwrite_known_latest(
        tmp_path, monkeypatch):
    """Reject malformed GitHub metadata without destroying cached release data."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    monkeypatch.setattr(requests, "get", lambda *a, **kw: Release())
    assert svc.run_command("UpdateCheck")["ok"]
    class Broken(Release):
        def json(self):
            return {"tag_name": "not-a-release"}
    monkeypatch.setattr(requests, "get", lambda *a, **kw: Broken())
    out = svc.run_command("UpdateCheck")
    assert out["reason"] == "invalid_release"
    assert svc.update_status()["latest_version"] == "1.8.2"
    assert svc.update_status()["update_available"] is False


def test_channel_change_during_network_request_never_applies_old_result(
        tmp_path, monkeypatch):
    """Discard an in-flight check when its configured channel changes."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    svc.store.settings["auto_update"] = True
    notified, applied = [], []
    monkeypatch.setattr(svc, "notify", lambda *a: notified.append(a))
    monkeypatch.setattr(svc, "apply_update", lambda: applied.append(True))

    def switch_channel(*args, **kwargs):
        """Change the channel before returning a successful release response."""
        svc.store.settings["update_channel"] = "nightly"
        return Release()

    monkeypatch.setattr(requests, "get", switch_channel)
    out = svc.check_update()
    assert out["indeterminate"]
    assert not notified and not applied
    status = svc.update_status()
    assert status["check_status"]["reason"] == "build_or_channel_changed"
    assert status["update_available"] is False


def test_notify_channel_switch_blocks_unchecked_nightly_launch(
        tmp_path, monkeypatch):
    """Notification-time channel changes cannot redirect a stable update."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    svc.store.settings["auto_update"] = True
    monkeypatch.setattr(requests, "get", lambda *a, **kw: Release())
    env = selfupdate.Environment(kind="git", repo=str(tmp_path), branch="main",
                                 python="python3", commit="abc", service="romarr")
    monkeypatch.setattr(selfupdate, "detect", lambda root=None: env)
    launched = []
    monkeypatch.setattr(selfupdate, "launch",
                        lambda *a: launched.append(a) or {"ok": True})

    def change_channel(_message):
        """Simulate a preference change after the release was checked."""
        svc.store.settings["update_channel"] = "nightly"
        return []

    monkeypatch.setattr(svc, "notify", change_channel)
    outcome = svc.check_update()
    assert outcome["ok"] is True
    assert "auto-update did not run" in outcome["message"]
    assert launched == []


def test_unknown_unparseable_running_version_never_offers_update(
        tmp_path, monkeypatch):
    """Malformed local version data cannot compare as an old release."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "development")
    svc.store.settings["auto_update"] = True
    monkeypatch.setattr(requests, "get", lambda *a, **kw: Release())
    triggered = []
    monkeypatch.setattr(svc, "notify", lambda *a: triggered.append(True))
    monkeypatch.setattr(svc, "apply_update", lambda: triggered.append(True))
    result = svc.check_update()
    assert result["indeterminate"]
    status = svc.update_status()
    assert status["check_status"]["state"] == "unknown"
    assert status["settings"]["auto_update_effective"] is False
    assert not triggered


def test_source_revision_suffix_is_not_a_stable_release(tmp_path, monkeypatch):
    """A local +gSHA build identity cannot authorize a stable-tag update."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1+gabc123")
    svc.store.settings["auto_update"] = True
    monkeypatch.setattr(requests, "get", lambda *a, **kw: Release())
    attempted = []
    monkeypatch.setattr(svc, "notify", lambda *a: attempted.append("notify"))
    monkeypatch.setattr(svc, "apply_update", lambda **kw: attempted.append("apply"))
    result = svc.check_update()
    assert result["indeterminate"]
    assert svc.update_status()["check_status"]["reason"] == "running_version_unknown"
    assert svc.update_status()["settings"]["auto_update_effective"] is False
    assert attempted == []


def test_known_version_development_provenance_is_not_stable_eligible(
        tmp_path, monkeypatch):
    """A source-ref development image cannot be equated with a release tag."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    monkeypatch.setattr("romarr.app.get_build_info",
                        lambda version: {"type": "development", "version_known": True})
    svc.store.settings["auto_update"] = True
    monkeypatch.setattr(requests, "get", lambda *a, **kw: Release())
    launches = []
    monkeypatch.setattr(svc, "apply_update", lambda **kw: launches.append(kw))
    out = svc.check_update()
    assert out["indeterminate"]
    st = svc.update_status()
    assert st["check_status"]["reason"] == "development_build"
    assert st["settings"]["auto_update_effective"] is False
    assert launches == []


def test_disabled_daily_check_is_not_effective_auto_apply(tmp_path, monkeypatch):
    """An opted-in auto-update cannot run if daily checking is switched off."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    monkeypatch.setattr(selfupdate, "detect", lambda root=None:
                        selfupdate.Environment(kind="git", repo=str(tmp_path),
                                               branch="main", commit="abc"))
    svc.store.settings.update({"update_check": False, "auto_update": True})
    status = svc.update_status()
    assert status["settings"]["auto_update"] is True
    assert status["settings"]["update_check"] is False
    assert status["settings"]["auto_update_effective"] is False
    assert status["settings"]["auto_update_reason"] == "update_check_disabled"


@pytest.mark.parametrize("enabled_while_waiting", [True, False])
def test_scheduled_check_rechecks_preference_after_manual_check(
        tmp_path, monkeypatch, enabled_while_waiting):
    """The daily sweep waits for Check now and honors a toggle changed meanwhile."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    svc.store.settings["auto_update"] = True
    fetched, release, lock_attempted, finished = (
        threading.Event(), threading.Event(), threading.Event(), threading.Event())
    requests_seen, applied, errors, answers = [], [], [], []
    observe_request = ContextVar("observe_update_request", default=False)

    real_lock = svc._update_check_lock

    class ObservedLock:
        """Watch the scheduled acquisition without changing mutex behavior."""

        def acquire(self, blocking=True):
            """Signal only when the scheduler tries a held mutex."""
            if blocking and real_lock.locked():
                lock_attempted.set()
            return real_lock.acquire(blocking=blocking)

        def release(self):
            """Release the actual service mutex."""
            return real_lock.release()

        def locked(self):
            """Report whether the actual service mutex is held."""
            return real_lock.locked()

    svc._update_check_lock = ObservedLock()

    def controlled_get(*args, **kwargs):
        """Hold only the first (manual) GitHub request during overlap."""
        if not observe_request.get():
            return Release()
        requests_seen.append(True)
        if len(requests_seen) == 1:
            fetched.set()
            assert release.wait(5)
        return Release()

    def manual():
        """Run the first check without applying a release."""
        observe_request.set(True)
        try:
            answers.append(svc.run_command("UpdateCheck"))
        except BaseException as err:
            errors.append(err)

    def scheduled():
        """Start the daily sweep while manual checking owns its lock."""
        observe_request.set(True)
        try:
            answers.append(svc.check_update())
        except BaseException as err:
            errors.append(err)
        finally:
            finished.set()

    monkeypatch.setattr(requests, "get", controlled_get)
    monkeypatch.setattr(svc, "notify", lambda *a: [])
    monkeypatch.setattr(svc, "apply_update",
                        lambda **kwargs: applied.append(kwargs)
                        or {"ok": True, "message": "started"})
    first = threading.Thread(target=manual)
    second = threading.Thread(target=scheduled)
    first.start()
    try:
        assert fetched.wait(5)
        # Other service workers may still be alive from earlier integration
        # cases. Their requests must not count as this service's checks.
        foreign = threading.Thread(target=lambda: requests.get("https://example.test/background"))
        foreign.start(); foreign.join(2)
        assert not foreign.is_alive()
        second.start()
        assert lock_attempted.wait(5), "scheduled check never reached the mutex"
        assert not finished.is_set(), "scheduled check bypassed the held mutex"
        svc.store.update_settings({"update_check": enabled_while_waiting})
    finally:
        release.set()
        first.join(5)
        if second.ident is not None:
            second.join(5)
    assert not first.is_alive() and not second.is_alive()
    assert not errors
    assert len(requests_seen) == (2 if enabled_while_waiting else 1)
    assert len(answers) == 2 and all(answer["ok"] for answer in answers)
    if enabled_while_waiting:
        assert applied == [{"expected_channel": "stable", "expected_release": "1.8.2"}]
    else:
        assert not applied
        assert any(answer.get("reason") == "update_check_disabled" for answer in answers)


def test_disabling_scheduled_check_mid_request_suppresses_notifications_and_apply(
        tmp_path, monkeypatch):
    """A preference change during GitHub fetch must stop scheduled side effects."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    svc.store.settings.update({"update_check": True, "auto_update": True})
    notified, applied = [], []
    monkeypatch.setattr(svc, "notify", lambda *a: notified.append(a))
    monkeypatch.setattr(svc, "apply_update", lambda **kw: applied.append(kw))

    def disable_during_fetch(*args, **kwargs):
        """Simulate an operator disabling the daily check before the reply."""
        with svc._lock:
            svc.store.settings["update_check"] = False
        return Release()

    monkeypatch.setattr(requests, "get", disable_during_fetch)
    result = svc.check_update()
    assert result["ok"] and result["state"] == "available"
    assert not notified and not applied
    assert svc.store.settings.get("_update_notified") != "1.8.2"
    assert svc.update_status()["settings"]["auto_update_effective"] is False


def test_disabling_scheduled_check_at_notification_blocks_git_launch(
        tmp_path, monkeypatch):
    """The guarded launcher must reject a disabled schedule after notification."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    svc.store.settings.update({"update_check": True, "auto_update": True})
    monkeypatch.setattr(requests, "get", lambda *a, **kw: Release())
    env = selfupdate.Environment(kind="git", repo=str(tmp_path), branch="main",
                                 python="python3", commit="abc", service="romarr")
    monkeypatch.setattr(selfupdate, "detect", lambda root=None: env)
    launches = []
    monkeypatch.setattr(selfupdate, "launch",
                        lambda *args: launches.append(args) or {"ok": True})

    def disable_after_notice(_message):
        """Disable the scheduler while the notification callback is running."""
        with svc._lock:
            svc.store.settings["update_check"] = False
        return []

    monkeypatch.setattr(svc, "notify", disable_after_notice)
    result = svc.check_update()
    assert result["ok"]
    assert launches == []


def test_explicit_scheduled_apply_checks_enabled_flag_under_launch_lock(
        tmp_path, monkeypatch):
    """A previously validated release cannot apply after daily checks are off."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    svc.store.settings.update({
        "auto_update": True, "update_check": False,
        "update_channel": "stable", "_latest_version": "1.8.2"})
    env = selfupdate.Environment(kind="git", repo=str(tmp_path), branch="main",
                                 python="python3", commit="abc", service="romarr")
    monkeypatch.setattr(selfupdate, "detect", lambda root=None: env)
    launched = []
    monkeypatch.setattr(selfupdate, "launch",
                        lambda *args: launched.append(args) or {"ok": True})
    result = svc.apply_update(expected_channel="stable",
                              expected_release="1.8.2")
    assert result["ok"] is False
    assert "scheduled update preference" in result["error"]
    assert launched == []


def test_daily_check_does_not_replace_a_pr_preview_with_both_auto_settings_on(tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    svc.store.update_settings({"update_check": True, "auto_update": True, "auto_update_plugins": True})
    monkeypatch.setattr("romarr.app.get_build_info", lambda _:
                        {"type": "development", "source_ref": "refs/pull/77/head"})

    def unexpected(*args, **kwargs):
        pytest.fail("A daily check on a PR preview tried to fetch or install a release")

    monkeypatch.setattr(github_metadata, "request_response", unexpected)
    monkeypatch.setattr(svc, "apply_update", unexpected)
    result = svc.check_update()
    assert result["reason"] == "pull_request_preview"
    assert not svc.update_status()["settings"]["auto_update_effective"]


@pytest.mark.parametrize("identity", ["worker-record", "build-provenance"])
@pytest.mark.parametrize("pinned", [True, False])
def test_active_preview_blocks_current_and_legacy_apply_commands(tmp_path, monkeypatch, identity, pinned):
    svc = _svc(tmp_path)
    env = selfupdate.Environment(kind="git", repo=str(tmp_path), branch="main",
                                 python="python3", commit="abc", service="romarr")
    monkeypatch.setattr(selfupdate, "detect", lambda: env)
    monkeypatch.setattr("romarr.release_controls.active_preview",
                        lambda env=None: {"number": 77} if identity == "worker-record" else None)
    monkeypatch.setattr("romarr.app.get_build_info", lambda _: {
        "type": "development", "source_ref": "refs/pull/77/head",
    } if identity == "build-provenance" else {"type": "unknown"})

    def unexpected(*args, **kwargs):
        pytest.fail("An explicit release update tried to overwrite a PR preview")

    monkeypatch.setattr(selfupdate, "resolve_target", unexpected)
    if pinned:
        result = svc.apply_update(displayed_target={"channel": "stable", "candidate": "1.8.2"})
    else:
        result = svc.run_command("ApplyUpdate")
    assert result["ok"] is False
    assert result["stale"]
    assert "A pull request preview is active." in result["error"]


@pytest.mark.parametrize("target,active_preview,expected", [
    ({"channel": "stable", "candidate": "1.8.2"}, False, True),
    ("stable", False, False),
    ([], False, False),
    ({"channel": "beta", "candidate": "1.8.2"}, False, False),
    ({"channel": "stable", "candidate": "1.8.3"}, False, False),
    ({"channel": "stable", "candidate": "1.8.2"}, True, False),
])
def test_explicit_apply_requires_the_displayed_channel_and_candidate(
        tmp_path, monkeypatch, target, active_preview, expected):
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    monkeypatch.setattr("romarr.app.get_build_info", lambda _version: {"type": "release"})
    monkeypatch.setattr("romarr.app.release_controls.active_preview",
                        lambda _env: {"backup_id": "fixture"} if active_preview else None)
    svc._record_update_check("available", "stable_release_version",
                             checked_channel="stable", latest="1.8.2")
    env = selfupdate.Environment(kind="git", repo=str(tmp_path), branch="main",
                                 python="python3", commit="abc", service="romarr")
    monkeypatch.setattr(selfupdate, "detect", lambda: env)
    launches = []
    monkeypatch.setattr(selfupdate, "launch",
                        lambda _env, ref: launches.append(ref) or {"ok": True})
    result = svc.apply_update(displayed_target=target)
    assert result["ok"] is expected
    assert launches == (["refs/tags/v1.8.2"] if expected else [])
    if not isinstance(target, dict):
        assert result["error"] == "Invalid update target"
    elif not expected:
        assert result["stale"]
        assert ("preview" in result["error"]) == active_preview

def test_changing_channel_after_record_does_not_reserve_notice(
        tmp_path, monkeypatch):
    """Never mark a stable notification sent after switching to nightly."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    svc.store.settings.update({"update_channel": "stable",
                               "update_check": True, "auto_update": False})
    monkeypatch.setattr(requests, "get", lambda *a, **kw: Release())
    notified = []
    monkeypatch.setattr(svc, "notify", lambda *a: notified.append(a))

    original_record = svc._record_update_check

    def change_after_record(*args, **kwargs):
        """Change the channel after the status is recorded, before notice."""
        original_record(*args, **kwargs)
        if args[0] == "available":
            with svc._lock:
                svc.store.settings["update_channel"] = "nightly"

    monkeypatch.setattr(svc, "_record_update_check", change_after_record)
    result = svc.check_update()
    assert result["ok"]
    assert not notified
    assert svc.store.settings.get("_update_notified") != "1.8.2"
    assert svc.update_status()["check_status"]["state"] == "unknown"


def test_browser_apply_requires_an_unused_check_receipt(tmp_path, monkeypatch):
    """A second submission cannot launch from the same successful check."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    monkeypatch.setattr("romarr.app.get_build_info", lambda _: {"type": "release"})
    env = selfupdate.Environment(kind="git", repo=str(tmp_path), branch="main",
                                 python="python3", commit="abc", service="romarr")
    monkeypatch.setattr(selfupdate, "detect", lambda: env)
    launches = []
    monkeypatch.setattr(selfupdate, "launch",
                        lambda _env, ref: launches.append(ref) or {"ok": True})

    def checked_target():
        svc._record_update_check("available", "stable_release_version",
                                 checked_channel="stable", latest="1.8.2")
        return {"channel": "stable", "candidate": "1.8.2",
                "check_id": svc.store.settings["_update_last_success_id"]}

    first = checked_target()
    legacy_target = {key: first[key] for key in ("channel", "candidate")}
    assert svc.apply_update(displayed_target=legacy_target)["ok"]
    assert svc.apply_update(displayed_target=legacy_target)["stale"]
    assert svc.apply_update(displayed_target=first)["stale"]
    reopened = _svc(tmp_path)
    assert reopened.update_status()["check_status"]["apply_check_consumed"]
    assert reopened.apply_update(displayed_target=first)["stale"]
    assert launches == ["refs/tags/v1.8.2"]
    second = checked_target()
    assert svc.apply_update(displayed_target=first)["stale"]
    assert svc.apply_update(displayed_target=second)["ok"]
    assert launches == ["refs/tags/v1.8.2", "refs/tags/v1.8.2"]


def test_browser_apply_does_not_launch_if_receipt_cannot_be_saved(tmp_path, monkeypatch):
    """Keep the update worker idle when the consumed receipt cannot persist."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    monkeypatch.setattr("romarr.app.get_build_info", lambda _: {"type": "release"})
    env = selfupdate.Environment(kind="git", repo=str(tmp_path), branch="main",
                                 python="python3", commit="abc", service="romarr")
    monkeypatch.setattr(selfupdate, "detect", lambda: env)
    svc._record_update_check("available", "stable_release_version",
                             checked_channel="stable", latest="1.8.2")
    target = {"channel": "stable", "candidate": "1.8.2",
              "check_id": svc.store.settings["_update_last_success_id"]}

    save_attempts = []

    def fail_save(*, raise_on_error=False):
        """Simulate a state file write failure before worker launch."""
        save_attempts.append(raise_on_error)
        assert raise_on_error
        raise OSError("state write failed")

    monkeypatch.setattr(svc.store, "save", fail_save)
    monkeypatch.setattr(selfupdate, "launch", lambda *_: pytest.fail("worker launched"))
    assert not svc.apply_update(displayed_target=target)["ok"]
    assert save_attempts == [True]
    assert not svc.update_status()["check_status"]["apply_check_consumed"]


@pytest.mark.parametrize("available", [True, False])
def test_git_status_distinguishes_source_checkout_from_worker_tools(tmp_path, monkeypatch, available):
    """Keep Git detection compatible while reporting the worker prerequisites."""
    from romarr import update_safety

    svc = _svc(tmp_path)
    env = selfupdate.Environment(kind="git", repo=str(tmp_path))
    monkeypatch.setattr(selfupdate, "detect", lambda: env)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    monkeypatch.setattr("romarr.app.get_build_info", lambda _: {"type": "release"})
    monkeypatch.setattr(update_safety.shutil, "which",
                        lambda tool: tool if available or tool != "systemd-run" else None)
    svc.store.settings.update(auto_update=True, update_check=True)
    status = svc.update_status()
    assert status["install"]["can_apply"]
    assert status["install"]["worker_tools_available"] is available
    assert status["settings"]["auto_update_effective"] is available



def test_store_settings_save_preserves_the_server_owned_consumed_update_receipt(tmp_path):
    """An older configuration form cannot replace the server's receipt state."""
    svc = _svc(tmp_path)
    snapshot = svc.safe_settings()
    snapshot["_update_consumed_check_id"] = ""
    svc.store.settings["_update_consumed_check_id"] = "a" * 32
    snapshot["auto_update"] = not svc.store.settings["auto_update"]

    saved = svc.store.update_settings(svc.restore_masked_items(snapshot))

    assert saved["auto_update"] is snapshot["auto_update"]
    assert saved["_update_consumed_check_id"] == "a" * 32


def test_saved_channel_change_requires_a_fresh_comparison(tmp_path, monkeypatch):
    """Keep the last release visible while invalidating its comparison."""
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.8.1")
    monkeypatch.setattr("romarr.app.get_build_info", lambda _: {"type": "release"})
    svc._record_update_check("available", "stable_release_version",
                             checked_channel="stable", latest="1.8.2")
    previous = svc.update_status()["check_status"]
    svc.store.update_settings({"auto_update": True, "update_channel": "stable"})
    assert svc.update_status()["check_status"]["state"] == "available"
    svc.store.update_settings({"update_channel": "beta"})
    svc.store.update_settings({"update_channel": "stable"})
    status = svc.update_status()["check_status"]
    assert status["state"] == "unknown"
    assert status["reason"] == "build_or_channel_changed"
    assert status["last_success_version"] == previous["last_success_version"]
    svc._record_update_check("available", "stable_release_version",
                             checked_channel="stable", latest="1.8.2")
    status = svc.update_status()["check_status"]
    assert status["state"] == "available"
    assert status["last_success_id"] != previous["last_success_id"]


def test_plugin_batch_and_update_launch_exclude_each_other(tmp_path, monkeypatch):
    """Reject overlapping plugin writes and worker launch in either order."""
    from romarr import hub

    svc = _svc(tmp_path)
    env = selfupdate.Environment(kind="git", repo=str(tmp_path), branch="main",
                                 python="python3", commit="abc", service="romarr")
    monkeypatch.setattr(selfupdate, "detect", lambda: env)
    worker = False
    launches = []

    def launch(_env, target):
        nonlocal worker
        assert not hub.plugin_update_pending()
        assert not worker
        assert svc.run_command("PluginUpdate")["busy"]
        launches.append(target)
        worker = True
        return {"ok": True}

    monkeypatch.setattr(selfupdate, "worker_reserved", lambda _env: worker)
    monkeypatch.setattr(selfupdate, "launch", launch)
    svc.store.settings["_latest_version"] = "1.8.2"

    def batch():
        assert hub.plugin_update_pending()
        result = svc.apply_update()
        assert result["busy"] and not launches
        return {"ok": True}

    monkeypatch.setattr(hub, "_update_plugins", batch)
    assert svc.run_command("PluginUpdate")["ok"]
    assert not hub.plugin_update_pending()
    assert svc.apply_update()["ok"]
    assert svc.run_command("PluginUpdate")["busy"]
    assert launches == ["refs/tags/v1.8.2"]


@pytest.mark.parametrize("restore", [False, True])
def test_preview_and_plugin_batch_exclude_each_other(tmp_path, monkeypatch, restore):
    """Keep the preview guard usable on contention and protect both admission orders."""
    from romarr import hub, release_controls

    svc = _svc(tmp_path)
    reserved = False
    calls = []
    request_id = "a" * 32
    guard = svc._preview_request_guard

    def launch_preview(_service, _body):
        nonlocal reserved
        calls.append(restore)
        assert svc.update_plugins()["busy"]
        reserved = True
        return {"ok": True}

    def batch():
        result = svc.run_preview_request({}, restore=restore, request_id=request_id, guard=guard)
        assert result["busy"]
        assert svc._preview_request_guard == guard
        assert not calls
        return {"ok": True}

    monkeypatch.setattr(selfupdate, "worker_reserved", lambda _env: reserved)
    monkeypatch.setattr(release_controls, "restore_preview" if restore else "apply_pr",
                        launch_preview)
    monkeypatch.setattr(hub, "_update_plugins", batch)
    assert svc.update_plugins()["ok"]
    assert svc.run_preview_request({}, restore=restore, request_id=request_id, guard=guard)["ok"]
    assert svc.update_plugins()["busy"]
    assert calls == [restore]


@pytest.mark.parametrize("kind", ["docker", "none"])
def test_non_git_install_allows_plugin_batch_without_worker(tmp_path, monkeypatch, kind):
    """Allow the existing plugin command on installs without a Git worker."""
    from romarr import hub

    svc = _svc(tmp_path)
    monkeypatch.setattr(selfupdate, "detect", lambda: selfupdate.Environment(kind=kind))
    monkeypatch.setattr(hub, "_update_plugins", lambda: {"ok": True})
    assert svc.run_command("PluginUpdate") == {"ok": True}


def test_lxc_marker_preserves_git_worker_capability(tmp_path, monkeypatch):
    """Treat the installer marker as presentation guidance only."""
    monkeypatch.setattr(selfupdate, "_container_marker", lambda: False)
    monkeypatch.delenv("ROMARR_ANDROID", raising=False)
    monkeypatch.delenv("ROMARR_INSTALL_METHOD", raising=False)
    monkeypatch.setattr(selfupdate, "_git", lambda *_: "fixture")
    (tmp_path / ".git").mkdir()
    baseline = selfupdate.detect(tmp_path)
    monkeypatch.setenv("ROMARR_INSTALL_METHOD", "lxc")
    assert selfupdate.detect(tmp_path) == baseline
    assert baseline.kind == "git" and baseline.can_apply


@pytest.mark.parametrize("version", ["1", "v1.8.2", "1.2.3rc1", "1.2.3-rc.1",
                                    "1.2.3.post1", "1.2.3dev", "V1.2.alpha1"])
def test_comparable_release_grammar_preserves_supported_versions(version):
    from romarr.app import _comparable_version
    assert _comparable_version(version)


@pytest.mark.parametrize("version", ["", "1.2.3+dirty", "1..2", "v1.2post",
                                    "1" + ".1" * 10000, "1" + "dev" * 10000 + "!",
                                    "1.2.3\nrc", "１.２.３"])
def test_comparable_release_grammar_rejects_invalid_or_oversized_versions(version):
    from romarr.app import _comparable_version
    assert not _comparable_version(version)
