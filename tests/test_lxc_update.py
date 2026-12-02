"""Pinned channel selection, admission, and LXC recovery regressions."""
from pathlib import Path

import pytest

from romarr import lxc_update, release_controls


@pytest.mark.parametrize("channel,tag,ref", [
    ("beta", "v1.21.0-beta.1", "/commits/refs/tags/v1.21.0-beta.1"),
    ("stable", "v1.22.0", "/commits/refs/tags/v1.22.0"),
    ("nightly", "", "/commits/main"),
])
def test_lxc_target_resolves_exact_stage_and_commit(monkeypatch, channel, tag, ref):
    monkeypatch.setattr(release_controls, "releases", lambda _: [
        {"stage": "stable", "tag": "v1.22.0"},
        {"stage": "beta", "tag": "v1.21.0-beta.1"},
    ])

    def metadata(path):
        assert path == ref
        return {"sha": "a" * 40}

    monkeypatch.setattr(release_controls, "_get", metadata)
    assert lxc_update.find_target(channel) == lxc_update.Target(channel, tag, "a" * 40)


def test_lxc_missing_prerelease_does_not_fallback(monkeypatch):
    monkeypatch.setattr(release_controls, "releases", lambda _: [
        {"stage": "stable", "tag": "v1.22.0"},
    ])
    with pytest.raises(ValueError, match="No official release"):
        lxc_update.find_target("beta")


def test_lxc_worker_rejects_moved_official_ref_before_staging(tmp_path, monkeypatch):
    calls = []

    def git(*args, **kwargs):
        calls.append(args)
        return "b" * 40

    monkeypatch.setattr(lxc_update, "_run", git)
    with pytest.raises(ValueError, match="ref moved"):
        lxc_update._prepare(tmp_path, lxc_update.Target("nightly", "", "a" * 40))
    assert [call[1] for call in calls] == ["init", "fetch", "rev-parse"]
    assert calls[1][-2:] == (lxc_update.REMOTE, "refs/heads/main")


@pytest.mark.parametrize("outcome", ["healthy", "rollback", "state-changed"])
def test_lxc_activation_keeps_old_environment_and_recovers(tmp_path, monkeypatch, outcome):
    root = tmp_path / "installed"
    root.mkdir()
    txn = root / "txn"
    source = txn / "source"
    source.mkdir(parents=True)
    (txn / "venv").mkdir()
    for where, text in ((root, "old"), (source, "new")):
        (where / "romarr").mkdir()
        (where / "romarr" / "identity").write_text(text)
        for name in ("Dockerfile", "requirements.txt"):
            (where / name).write_text(text)
    (root / ".venv").mkdir()
    (root / "romarr.json").write_text('{"queue": []}')
    monkeypatch.setattr(lxc_update, "ROOT", root)
    monkeypatch.setattr(lxc_update, "_same_unit", lambda _: True)
    actions = []
    monkeypatch.setattr(lxc_update, "_run", lambda *a, **kw: actions.append(a))
    checks = 0

    def health(_):
        nonlocal checks
        checks += 1
        if outcome != "healthy" and checks == 1:
            if outcome == "state-changed":
                (root / "romarr.json").write_text('{"queue": [], "changed": true}')
            raise RuntimeError("new build unhealthy")

    monkeypatch.setattr(lxc_update, "_health", health)
    if outcome == "state-changed":
        with pytest.raises(RuntimeError, match="Manual recovery required"):
            lxc_update._activate(txn, source, 123, "http://127.0.0.1:6868/api/health")
        assert (root / "romarr.json").read_text() == '{"queue": [], "changed": true}'
        assert (txn / "previous" / "romarr.json").read_text() == '{"queue": []}'
        assert (txn / "previous" / "romarr" / "identity").read_text() == "old"
        assert (root / lxc_update.RECOVERY).is_file()
        assert [args[1] for args in actions] == ["stop", "start", "stop"]
        return
    if outcome == "rollback":
        with pytest.raises(RuntimeError, match="unhealthy"):
            lxc_update._activate(txn, source, 123, "http://127.0.0.1:6868/api/health")
        assert (root / "romarr" / "identity").read_text() == "old"
        assert (root / "requirements.txt").read_text() == "old"
        assert not (root / ".venv").is_symlink()
        assert (root / "romarr.json").read_text() == '{"queue": []}'
        assert [args[1] for args in actions] == ["stop", "start", "stop", "start"]
    else:
        lxc_update._activate(txn, source, 123, "http://127.0.0.1:6868/api/health")
        assert (root / "romarr" / "identity").read_text() == "new"
        assert (txn / "previous" / "romarr" / "identity").read_text() == "old"
        assert (root / ".venv").resolve() == txn / "venv"
        assert [args[1] for args in actions] == ["stop", "start"]
    assert not (root / lxc_update.RECOVERY).exists()


def test_lxc_changed_queue_prevents_live_file_swap(tmp_path, monkeypatch):
    data = tmp_path / "romarr.json"
    data.write_text('{"queue": [{"state":"importing"}]}')
    monkeypatch.setattr(lxc_update, "ROOT", tmp_path)
    monkeypatch.setattr(lxc_update, "_same_unit", lambda _: True)
    monkeypatch.setattr(lxc_update, "_run", lambda *_a, **_kw: pytest.fail("must not stop the service"))
    with pytest.raises(RuntimeError, match="imports are active"):
        lxc_update._activate(tmp_path, Path("unused"), 123, "unused")


@pytest.mark.parametrize("unit,expected", [
    ("", False),
    ("romarr-lxc-update.service loaded active running Worker", True),
    ("romarr-lxc-update.service loaded failed failed Worker", False),
    ("unexpected", None),
])
def test_lxc_worker_reservation_handles_an_unloaded_unit(tmp_path, monkeypatch, unit, expected):
    monkeypatch.setattr(lxc_update, "ROOT", tmp_path)
    monkeypatch.setattr(lxc_update, "_run", lambda *a: unit)
    assert lxc_update.reserved() is expected


@pytest.mark.parametrize("definitive_failure", [True, False])
def test_lxc_worker_reports_launch_rejection_but_preserves_ambiguous_state(
        tmp_path, monkeypatch, definitive_failure):
    import subprocess

    target = lxc_update.Target("nightly", "", "a" * 40)
    error_type = subprocess.CalledProcessError if definitive_failure else subprocess.TimeoutExpired
    error = error_type(1, "systemd-run") if definitive_failure else error_type("systemd-run", 30)

    def run(tool, *_args):
        if tool == "systemd-detect-virt":
            return "lxc"
        if tool == "systemctl":
            return "123"
        assert tool == "systemd-run"
        raise error

    monkeypatch.setattr(lxc_update, "ROOT", tmp_path)
    monkeypatch.setattr(lxc_update, "_run", run)
    monkeypatch.setattr(lxc_update.os, "getpid", lambda: 123)
    monkeypatch.setattr(lxc_update.update_safety, "_health_url",
                        lambda: "http://127.0.0.1:6868/api/health")
    with pytest.raises(error_type):
        lxc_update.launch(target)
    assert (tmp_path / lxc_update.RESULT).read_text() == (
        "failed" if definitive_failure else "pending")


def test_manual_import_holds_slot_and_exclusive_update_refuses_new_imports(tmp_path, monkeypatch):
    """Keep unqueued manual adoption and the LXC service stop mutually exclusive."""
    from types import SimpleNamespace

    from romarr.app import ROMarr

    pytest.importorskip("fcntl")
    monkeypatch.setattr(lxc_update, "ROOT", tmp_path)
    monkeypatch.setattr(lxc_update, "_standard_layout", lambda _: True)
    observed = []

    def adopt(*args, **kwargs):
        with lxc_update._import_slot(exclusive=True) as admitted:
            assert not admitted
        observed.append((args, kwargs))
        return {"ok": True}

    service = SimpleNamespace(store=SimpleNamespace(path=tmp_path / "romarr.json"), _adopt=adopt)
    assert ROMarr.adopt(service, "file", "nes", force=True) == {"ok": True}
    assert len(observed) == 1 and observed[0][1]["force"]
    with lxc_update._import_slot(exclusive=True) as admitted:
        assert admitted
        result = ROMarr.adopt(service, "file", "nes")
        assert not result["ok"] and "LXC update" in result["reason"]
    assert len(observed) == 1


def test_lxc_worker_leaves_service_running_during_manual_import(tmp_path, monkeypatch):
    """An unqueued import must prevent the worker from reaching activation."""
    pytest.importorskip("fcntl")
    monkeypatch.setattr(lxc_update, "ROOT", tmp_path)
    monkeypatch.setattr(lxc_update.os, "geteuid", lambda: 0)
    staging = tmp_path / lxc_update.STATE
    original_stat = Path.stat

    def stat(path, *args, **kwargs):
        actual = original_stat(path, *args, **kwargs)
        if path != staging:
            return actual
        fields = list(actual)
        fields[4] = 0
        return lxc_update.os.stat_result(fields)

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(lxc_update, "_run", lambda *_args: "lxc")
    monkeypatch.setattr(lxc_update, "_activate", lambda *_args: pytest.fail("must not stop ROMarr"))
    monkeypatch.setattr(lxc_update, "_prepare", lambda txn, _target: txn)
    stable = lxc_update.Target("stable", "v1.21.0", "a" * 40)

    with lxc_update._import_slot(exclusive=False) as admitted:
        assert admitted
        with pytest.raises(RuntimeError, match="Manual imports are active"):
            lxc_update.run_worker(stable, 123, "http://127.0.0.1:6868/api/health")
    assert not list((tmp_path / lxc_update.STATE).iterdir())
    assert not (tmp_path / lxc_update.RECOVERY).exists()
