"""Self-update: pulling the latest ROMarr and ROM Hub plugins from GitHub.

The invariants worth defending:
  * an update NEVER starts while the queue is busy (the mid-import restart
    the old design refused to risk);
  * a container install gets honest host-side guidance, never a fake success;
  * the detached script is fail-stop, ff-only, and records the pre-update
    commit for rollback;
  * plugin updates go through the Hub's own install path, per-plugin isolated.
"""

from romarr import selfupdate


# -- environment detection ----------------------------------------------------

def test_a_git_checkout_is_detected_as_self_updatable(tmp_path, monkeypatch):
    repo = tmp_path / "romarr"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setattr(selfupdate.shutil, "which",
                        lambda name: "/usr/bin/git" if name == "git" else None)
    monkeypatch.setattr(selfupdate, "_git",
                        lambda git, cwd, *a: {"rev-parse": "abc1234"}.get(a[-1], "main")
                        if a else "")
    env = selfupdate.detect(root=repo)
    assert env.kind == "git" and env.can_apply
    assert env.repo == str(repo)


def test_a_container_is_detected_and_refuses_self_update(tmp_path, monkeypatch):
    monkeypatch.setattr(selfupdate, "_container_marker", lambda: True)
    env = selfupdate.detect(root=tmp_path)
    assert env.kind == "docker"
    assert not env.can_apply


def test_an_unknown_shape_refuses_rather_than_guessing(tmp_path, monkeypatch):
    monkeypatch.setattr(selfupdate, "_container_marker", lambda: False)
    monkeypatch.setattr(selfupdate.shutil, "which", lambda name: None)
    env = selfupdate.detect(root=tmp_path)
    assert env.kind == "none"
    assert not env.can_apply
    assert "cannot tell" in env.detail


def test_docker_guidance_names_the_host_commands():
    out = selfupdate.docker_guidance()
    assert out["ok"] is False
    joined = " ".join(out["guidance"])
    assert "Compose" in joined
    assert "image digest" in joined
    assert "rollback" in joined
    assert "docker stop" not in joined
    assert "docker rm" not in joined


# -- channel targeting --------------------------------------------------------

def test_stable_targets_the_release_tag():
    env = selfupdate.Environment(kind="git", branch="main")
    target, why = selfupdate.resolve_target(env, "stable", "1.2.0")
    assert target == "refs/tags/v1.2.0"


def test_stable_without_a_known_tag_refuses():
    env = selfupdate.Environment(kind="git", branch="main")
    target, why = selfupdate.resolve_target(env, "stable", "")
    assert target == "" and "UpdateCheck" in why


def test_nightly_targets_main():
    env = selfupdate.Environment(kind="git", branch="main")
    target, _ = selfupdate.resolve_target(env, "nightly", "")
    assert target == "origin/main"


# -- the busy guard -----------------------------------------------------------

class _Item:
    def __init__(self, state):
        self.state = state


def test_a_busy_queue_defers_the_update():
    assert selfupdate.queue_busy([_Item("imported"), _Item("grabbed")]) is True
    assert selfupdate.queue_busy([_Item("importing")]) is True


def test_an_idle_queue_allows_it():
    assert selfupdate.queue_busy([_Item("imported"), _Item("failed")]) is False
    assert selfupdate.queue_busy([]) is False


def test_an_unreadable_queue_defers_rather_than_assuming_idle():
    class Boom:
        def __iter__(self):
            raise RuntimeError("queue on fire")

    assert selfupdate.queue_busy(Boom()) is True


class _AgedItem(_Item):
    def __init__(self, state, at):
        super().__init__(state)
        self.at = at


def test_a_stalled_grab_does_not_starve_the_update_forever():
    """The live failure this locks down: nine mislabeled grabs from public
    trackers cycled grabbed/stalled/failed/regrabbed for days, every cycle
    minting a fresh `grabbed` row, and every daily UpdateCheck deferred
    behind a queue that would never empty. A `grabbed` row older than the
    stall timeout is dead weight, not work in flight."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    old = (now - timedelta(days=3)).isoformat(timespec="seconds")
    fresh = now.isoformat(timespec="seconds")

    # A grabbed row three days old, stall timeout 180 minutes: not busy.
    assert selfupdate.queue_busy([_AgedItem("grabbed", old)],
                                 stall_minutes=180) is False
    # A genuinely fresh grab still defers the update.
    assert selfupdate.queue_busy([_AgedItem("grabbed", fresh)],
                                 stall_minutes=180) is True
    # Mixed: one fresh row among dead ones is still busy.
    assert selfupdate.queue_busy([_AgedItem("grabbed", old),
                                  _AgedItem("grabbed", fresh)],
                                 stall_minutes=180) is True
    # An importing row is always busy, however old -- an import that has run
    # three days is a wedged import, and restarting mid-write is worse.
    assert selfupdate.queue_busy([_AgedItem("importing", old)],
                                 stall_minutes=180) is True


def test_a_row_with_no_readable_timestamp_still_counts_as_busy():
    """When in doubt, defer: an undatable grabbed row is treated as live."""
    assert selfupdate.queue_busy([_AgedItem("grabbed", "")],
                                 stall_minutes=180) is True
    assert selfupdate.queue_busy([_AgedItem("grabbed", "not a date")],
                                 stall_minutes=180) is True


def test_stall_timeout_zero_means_no_age_check():
    """An operator who disabled the stall sweep gets the old behavior: any
    grabbed row defers, whatever its age."""
    from datetime import datetime, timedelta, timezone
    old = (datetime.now(timezone.utc)
           - timedelta(days=30)).isoformat(timespec="seconds")
    assert selfupdate.queue_busy([_AgedItem("grabbed", old)],
                                 stall_minutes=0) is True


# -- the detached script ------------------------------------------------------

def test_the_script_is_fail_stop_and_ff_only(monkeypatch):
    """Source updates retain their expected branch and never reset hard."""
    from pathlib import Path

    env = selfupdate.Environment(kind="git", repo="/opt/romarr",
                                 python="/opt/romarr/.venv/bin/python",
                                 branch="main", commit="a" * 40,
                                 service="romarr")
    state = {"repo": Path("/opt/romarr"), "gitdir": Path("/opt/romarr/.git"),
             "python": env.python, "branch": env.branch, "commit": env.commit,
             "remote": "https://github.com/BlizzHacker/romarr.git",
             "service": "romarr.service", "target": "refs/tags/v1.2.0",
             "health_url": "http://127.0.0.1:6868/api/health"}
    monkeypatch.setattr(selfupdate.update_safety, "preflight",
                        lambda e, target: state)
    script = selfupdate.build_script(
        env, "refs/tags/v1.2.0", "/opt/romarr/.git/romarr-selfupdate.log")
    assert script.startswith("#!/bin/sh")
    assert "set -eu" in script
    assert "git merge --ff-only" in script
    assert "git reset --hard" not in script
    assert "git checkout --detach --no-overwrite-ignore" in script
    assert 'git update-ref "refs/heads/$BRANCH" "$PRE" "$POST"' in script
    assert "git checkout main" not in script
    assert "systemctl restart" in script
    assert "RECOVERY REQUIRED" in script
    assert "consecutive" in script


def test_detect_prefers_the_running_interpreter_not_system_python(monkeypatch):
    """A venv install's sys.executable is the venv python; shutil.which
    ('python3') would find the system one, where pip install hits PEP 668 and
    fails. Proved on a live box: the self-update log showed the venv bypassed
    and 'externally-managed-environment'."""
    monkeypatch.setattr(selfupdate, "_container_marker", lambda: False)
    monkeypatch.setattr(selfupdate.sys, "executable",
                        "/opt/romarr/.venv/bin/python")
    monkeypatch.setattr(selfupdate.shutil, "which",
                        lambda name: "/usr/bin/git" if name == "git"
                        else "/usr/bin/python3")
    env = selfupdate.detect(root=selfupdate.Path("/nonexistent"))
    # kind is 'none' (no .git under /nonexistent), but the python it picked
    # is the point: the running venv, not the system python3.
    assert env.python == "/opt/romarr/.venv/bin/python"


def test_launch_refuses_a_non_git_install():
    env = selfupdate.Environment(kind="docker", detail="container")
    out = selfupdate.launch(env, "refs/tags/v1.2.0")
    assert out["ok"] is False


def test_launch_delegates_to_independent_worker(monkeypatch):
    """The API reports scheduling, not completion of a detached update."""
    env = selfupdate.Environment(kind="git", repo="/opt/romarr",
                                 python="/usr/bin/python3", branch="main",
                                 commit="a" * 40, service="romarr")
    calls = []
    monkeypatch.setattr(selfupdate.update_safety, "launch",
                        lambda e, target: calls.append((e, target)) or
                        {"ok": True, "state": "launched",
                         "message": "worker launched; health not yet verified"})
    out = selfupdate.launch(env, "refs/tags/v1.2.0")
    assert calls == [(env, "refs/tags/v1.2.0")]
    assert out["state"] == "launched"
    assert "not yet verified" in out["message"]


def test_read_log_returns_the_tail(monkeypatch):
    """Persistent worker logs are read through the guarded helper."""
    env = selfupdate.Environment(kind="git", repo="/opt/romarr")
    monkeypatch.setattr(selfupdate.update_safety, "read_log",
                        lambda e, tail_lines: "\n".join(
                            f"line {i}" for i in range(60)) if tail_lines == 60
                        else "\n".join(f"line {i}" for i in range(55, 60)))
    tail = selfupdate.read_log(env, tail_lines=5)
    assert tail.splitlines()[-1] == "line 59"
    assert len(tail.splitlines()) == 5


# -- plugin updates -----------------------------------------------------------

def test_plugin_sources_reads_the_registry_state(tmp_path, monkeypatch):
    from romarr import hub
    home = tmp_path / "hub"
    home.mkdir()
    (home / "state.json").write_text(
        '{"archive-org": {"source": "https://github.com/x/archive-org", '
        '"ref": null, "commit": "deadbeef"}, '
        '"vimm": {"source": "vimm", "ref": "main", "commit": "cafef00d"}}')
    monkeypatch.setattr(hub, "HOME", home)
    src = hub.plugin_sources()
    assert src["archive-org"]["commit"] == "deadbeef"
    assert src["archive-org"]["ref"] is None
    assert src["vimm"]["ref"] == "main"


def test_plugin_sources_survives_a_missing_state(tmp_path, monkeypatch):
    from romarr import hub
    monkeypatch.setattr(hub, "HOME", tmp_path / "nothing")
    assert hub.plugin_sources() == {}


def test_update_plugins_isolates_a_single_failure(tmp_path, monkeypatch):
    import json
    from romarr import hub

    home = tmp_path / "hub"
    home.mkdir()
    state_path = home / "state.json"
    state = {
        "good": {"source": "https://x/good", "commit": "a" * 40},
        "bad": {"source": "https://x/bad", "commit": "b" * 40},
    }
    state_path.write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(hub, "HOME", home)

    def fake_cli(*args):
        if args[2] == "https://x/bad":
            return {"ok": False, "out": "", "err": "clone failed", "code": 1}
        assert args == ("plugin", "install", "https://x/good")
        state["good"]["commit"] = "c" * 40
        state_path.write_text(json.dumps(state), encoding="utf-8")
        return {"ok": True, "out": "installed", "err": "", "code": 0}

    monkeypatch.setattr(hub, "_run_cli", fake_cli)
    out = hub.update_plugins()
    assert out["ok"] is False
    assert out["updated"] == ["good"]
    assert "bad" in out["failed"]


def test_update_plugins_with_none_installed(tmp_path, monkeypatch):
    from romarr import hub
    monkeypatch.setattr(hub, "HOME", tmp_path / "nothing")
    out = hub.update_plugins()
    assert out["ok"] is True and "no installed plugins" in out["message"]


# -- service wiring -----------------------------------------------------------

def _svc(tmp_path):
    from romarr.app import ROMarr
    return ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json")})


def test_apply_update_defers_on_a_busy_queue(tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    monkeypatch.setattr(selfupdate, "detect", lambda root=None:
                        selfupdate.Environment(kind="git", repo="/opt/romarr",
                                               python="python3", branch="main",
                                               commit="abc", service="romarr"))
    from romarr.store import QueueItem
    svc.queue = [QueueItem("g", "snes", "r", 0, "grabbed", "")]
    out = svc.apply_update()
    assert out["ok"] is False and out.get("deferred") is True
    assert "try again when downloads and imports finish" in out["error"]


def test_apply_update_on_docker_returns_guidance(tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    monkeypatch.setattr(selfupdate, "detect", lambda root=None:
                        selfupdate.Environment(kind="docker"))
    out = svc.apply_update()
    assert out["ok"] is False and "container" in out["error"]


def test_apply_update_launches_when_idle(tmp_path, monkeypatch, unmanaged_update_channel):
    svc = _svc(tmp_path)
    svc.store.settings["_latest_version"] = "9.9.9"
    svc.store.settings["update_channel"] = "stable"
    env = selfupdate.Environment(kind="git", repo=str(tmp_path),
                                 python="python3", branch="main",
                                 commit="abc", service="romarr")
    monkeypatch.setattr(selfupdate, "detect", lambda root=None: env)
    monkeypatch.setattr(selfupdate, "launch",
                        lambda e, target: {"ok": True, "target": target,
                                           "message": "started"})
    svc.queue = []
    out = svc.apply_update()
    assert out["ok"] is True
    assert out["target"] == "refs/tags/v9.9.9"


def test_update_status_reports_the_shape_and_settings(tmp_path, monkeypatch, unmanaged_update_channel):
    svc = _svc(tmp_path)
    monkeypatch.setattr(selfupdate, "detect", lambda root=None:
                        selfupdate.Environment(kind="git", repo=str(tmp_path),
                                               branch="main", commit="abc1234"))
    st = svc.update_status()
    assert st["install"]["kind"] == "git"
    assert st["settings"]["update_channel"] == "stable"
    assert "running_version" in st and "plugins" in st


def test_check_update_applies_when_auto_update_is_on(tmp_path, monkeypatch, unmanaged_update_channel):
    svc = _svc(tmp_path)
    # A real, parseable version: a build that cannot name itself is deliberately
    # never compared against a release (see test_unknown_build_...).
    monkeypatch.setattr("romarr.app.VERSION", "1.6.0")
    svc.store.settings["auto_update"] = True
    svc.store.settings["_latest_version"] = ""
    monkeypatch.setattr(svc, "notify", lambda m: [])
    applied = []
    monkeypatch.setattr(svc, "apply_update",
                        lambda **kwargs: applied.append(1) or
                        {"ok": True, "message": "updating to v99.0.0"})

    class FakeResponse:
        status_code = 200
        headers = {}

        def raise_for_status(self):
            pass

        def json(self):
            return {"tag_name": "v99.0.0", "html_url": "https://x"}

    import requests as _requests
    monkeypatch.setattr(_requests, "get", lambda *a, **kw: FakeResponse())
    out = svc.check_update()
    assert applied and out["ok"] is True
    assert "updating" in out["message"]


def test_check_update_does_not_apply_when_auto_update_is_off(tmp_path, monkeypatch, unmanaged_update_channel):
    svc = _svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.6.0")
    monkeypatch.setattr(svc, "notify", lambda m: [])
    applied = []
    monkeypatch.setattr(svc, "apply_update", lambda: applied.append(1))

    class FakeResponse:
        status_code = 200
        headers = {}

        def raise_for_status(self):
            pass

        def json(self):
            return {"tag_name": "v99.0.0", "html_url": "https://x",
                    "published_at": "2026-12-03T18:00:00Z"}

    import requests as _requests
    monkeypatch.setattr(_requests, "get", lambda *a, **kw: FakeResponse())
    out = svc.check_update()
    assert not applied
    assert out["update_available"] is True
    assert svc.update_status()["check_status"]["last_success_build_date"] == "2026-12-03"


def test_settings_default_to_safe(tmp_path):
    from romarr.store import DEFAULT_SETTINGS
    assert DEFAULT_SETTINGS["auto_update"] is False
    assert DEFAULT_SETTINGS["auto_update_plugins"] is False
    assert DEFAULT_SETTINGS["update_channel"] == "stable"
    assert DEFAULT_SETTINGS["update_check"] is True


def test_unknown_build_never_notifies_or_applies(tmp_path, monkeypatch, unmanaged_update_channel):
    """A build that cannot name itself must not announce -- or act on -- an update.

    Every real tag outranks 0.0.0+unknown, so without this guard the check would
    report a permanent update, notify once per release about news it cannot
    verify, and with auto_update on start an update from an unnamed version.
    """
    svc = _svc(tmp_path)
    svc.store.settings["auto_update"] = True
    monkeypatch.setattr("romarr.app.VERSION", "0.0.0+unknown")
    told, applied = [], []
    monkeypatch.setattr(svc, "notify", lambda m: told.append(m) or [])
    monkeypatch.setattr(svc, "apply_update", lambda: applied.append(1))

    class FakeResponse:
        status_code = 200
        headers = {}

        def raise_for_status(self):
            pass

        def json(self):
            return {"tag_name": "v99.0.0", "html_url": "https://x"}

    import requests as _requests
    monkeypatch.setattr(_requests, "get", lambda *a, **kw: FakeResponse())
    out = svc.check_update()
    assert out["ok"] is True
    assert out.get("indeterminate") is True
    assert out["update_available"] is False
    assert "does not know its own version" in out["message"]
    assert told == [] and applied == []
    assert svc.store.settings["_update_available"] is False
    assert svc.store.settings.get("_update_notified") != "99.0.0"


def test_version_parser_treats_a_tag_and_a_bare_version_as_one_release(tmp_path, monkeypatch):
    """v1.7.0 and 1.7.0 are one release; a .post release is the next one."""
    svc = _svc(tmp_path)
    told = []
    monkeypatch.setattr(svc, "notify", lambda m: told.append(m) or [])

    class FakeResponse:
        status_code = 200
        headers = {}

        def raise_for_status(self):
            pass

        def json(self):
            return {"tag_name": "v1.7.0", "html_url": "https://x"}

    import requests as _requests
    monkeypatch.setattr(_requests, "get", lambda *a, **kw: FakeResponse())
    monkeypatch.setattr("romarr.app.VERSION", "1.7.0")
    out = svc.check_update()
    assert out["update_available"] is False
    assert told == []


def test_version_parser_still_notices_a_genuinely_newer_release(tmp_path, monkeypatch, unmanaged_update_channel):
    svc = _svc(tmp_path)
    monkeypatch.setattr(svc, "notify", lambda m: [])

    class FakeResponse:
        status_code = 200
        headers = {}

        def raise_for_status(self):
            pass

        def json(self):
            return {"tag_name": "v1.7.1", "html_url": "https://x"}

    import requests as _requests
    monkeypatch.setattr(_requests, "get", lambda *a, **kw: FakeResponse())
    monkeypatch.setattr("romarr.app.VERSION", "1.7.0")
    assert svc.check_update()["update_available"] is True


def test_check_update_offers_final_release_to_prerelease_build(tmp_path, monkeypatch, unmanaged_update_channel):
    svc = _svc(tmp_path)
    told = []
    monkeypatch.setattr("romarr.app.VERSION", "1.7.0-rc.1")
    monkeypatch.setattr(svc, "notify", lambda message: told.append(message) or [])

    class FakeResponse:
        status_code = 200
        headers = {}

        def raise_for_status(self):
            pass

        def json(self):
            return {"tag_name": "v1.7.0", "html_url": "https://example.test/release"}

    import requests as _requests
    monkeypatch.setattr(_requests, "get", lambda *a, **kw: FakeResponse())
    out = svc.check_update()
    assert out["update_available"] is True
    assert out["latest"] == "1.7.0"
    assert len(told) == 1


def test_manual_and_scheduled_plugin_updates_share_one_batch(monkeypatch):
    """A competing caller observes the batch without starting another."""
    from romarr import hub

    def update():
        assert hub.plugin_update_pending()
        competing = hub.update_plugins()
        assert competing["busy"] and not competing["ok"]
        return {"ok": True, "message": "complete"}

    monkeypatch.setattr(hub, "_update_plugins", update)
    assert not hub.plugin_update_pending()
    assert hub.update_plugins()["ok"]
    assert not hub.plugin_update_pending()
