"""Pinned channel selection, admission, and LXC recovery regressions."""
from pathlib import Path
import subprocess

import pytest

from romarr import lxc_update, release_controls


@pytest.mark.parametrize("state,expected", [
    ("applied", ""),
    ("pending", "An LXC update was requested. Check worker status before retrying."),
    ("failed", "The installation stopped. Check the system log for details."),
    ("restored", "ROMarr has been restored to the previous build."),
])
def test_lxc_result_only_reports_states_that_need_attention(tmp_path, monkeypatch, state, expected):
    monkeypatch.setattr(lxc_update, "ROOT", tmp_path)
    (tmp_path / lxc_update.RESULT).write_text(state)
    assert lxc_update.last_result() == (expected, "")
    (tmp_path / lxc_update.RESULT).write_text(f"{state} {'a' * 32}")
    assert lxc_update.last_result() == (expected, "a" * 32)

    if state == "failed":
        (tmp_path / lxc_update.RECOVERY).touch()
        assert lxc_update.last_result() == (
            "ROMarr couldn’t recover after the update failed. Check the system log for details.", "a" * 32
        )


@pytest.mark.parametrize("channel,tag,ref", [
    ("beta", "v1.21.0-beta.1", "/commits/refs/tags/v1.21.0-beta.1"),
    ("stable", "v1.22.0", "/commits/refs/tags/v1.22.0"),
    ("nightly", "", "/commits/main"),
])
def test_lxc_target_resolves_exact_stage_and_commit(monkeypatch, channel, tag, ref):
    monkeypatch.setattr(release_controls, "releases", lambda _: [
        {"stage": "stable", "tag": "v1.22.0", "published": "2026-06-01T12:30:00Z"},
        {"stage": "beta", "tag": "v1.21.0-beta.1", "published": "2026-06-01T12:30:00Z"},
    ])

    def metadata(path):
        assert path == ref
        return {"sha": "a" * 40, "commit": {"committer": {"date": "2026-06-02T10:00:00Z"}}}

    monkeypatch.setattr(release_controls, "_get", metadata)
    expected = lxc_update.Target(channel, tag, "a" * 40)
    assert lxc_update.find_target(channel) == expected
    assert lxc_update.find_target_details(channel) == (
        expected, "2026-06-02T10:00:00+00:00" if channel == "nightly" else "2026-06-01T12:30:00+00:00",
    )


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
    with pytest.raises(lxc_update.WorkerError, match="ref moved"):
        lxc_update._prepare(tmp_path, lxc_update.Target("nightly", "", "a" * 40))
    assert [call[1] for call in calls] == ["init", "fetch", "rev-parse"]
    assert calls[1][-2:] == (lxc_update.REMOTE, "refs/heads/main")


@pytest.mark.parametrize("outcome", ["healthy", "rollback", "state-changed",
                                    "stop-timeout", "stop-recovery-failed"])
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
    def run(*args, **kwargs):
        actions.append(args)
        if len(actions) == 1 and outcome.startswith("stop-"):
            raise subprocess.TimeoutExpired(args, 60)

    monkeypatch.setattr(lxc_update, "_run", run)
    checks = 0

    def health(_):
        nonlocal checks
        checks += 1
        if outcome in ("rollback", "state-changed", "stop-recovery-failed") and checks == 1:
            if outcome == "state-changed":
                (root / "romarr.json").write_text('{"queue": [], "changed": true}')
            raise RuntimeError("new build unhealthy")

    monkeypatch.setattr(lxc_update, "_health", health)
    if outcome.startswith("stop-"):
        match = "original build is running" if outcome == "stop-timeout" else "unhealthy"
        with pytest.raises(RuntimeError, match=match):
            lxc_update._activate(txn, source, 123, "http://127.0.0.1:6868/api/health")
        assert actions == [("systemctl", "stop", lxc_update.SERVICE),
                           ("systemctl", "start", "--job-mode=replace", lxc_update.SERVICE)]
        assert (root / "romarr" / "identity").read_text() == "old"
        assert (source / "romarr" / "identity").read_text() == "new"
        assert (root / lxc_update.RECOVERY).exists() == (outcome == "stop-recovery-failed")
        return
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
        with pytest.raises(lxc_update.ActivationRestored) as restored:
            lxc_update._activate(txn, source, 123, "http://127.0.0.1:6868/api/health")
        assert str(restored.value.__cause__) == "new build unhealthy"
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
    pytest.importorskip("fcntl", reason="LXC worker reservation uses POSIX file locks")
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
        lxc_update.launch(target, attempt_id="b" * 32)
    assert (tmp_path / lxc_update.RESULT).read_text() == (
        f"{'failed' if definitive_failure else 'pending'} {'b' * 32}")


@pytest.mark.parametrize("browser_staged", [False, True], ids=["manual-path", "browser-staged"])
def test_manual_import_holds_slot_and_exclusive_update_refuses_new_imports(
        tmp_path, monkeypatch, browser_staged):
    """Both import paths hold the LXC lease; staged adoption also owns its upload lease."""
    from io import BytesIO
    from types import SimpleNamespace

    from romarr.app import ROMarr
    from romarr.manual_upload import ManualUploads, UploadError

    pytest.importorskip("fcntl")
    monkeypatch.setattr(lxc_update, "ROOT", tmp_path)
    monkeypatch.setattr(lxc_update, "_standard_layout", lambda _: True)
    uploads = ManualUploads(tmp_path)
    payload = b"synthetic manual import"
    source = tmp_path / "Fixture.nes"
    identifier = None
    if browser_staged:
        identifier = uploads.start({"files": [{"name": source.name, "size": len(payload)}]})["id"]
        uploads.chunk(identifier, 0, 0, len(payload), BytesIO(payload))
        source = Path(uploads.finish(identifier)["directory"]) / source.name
    else:
        source.write_bytes(payload)
    observed = []

    def adopt(*args, **kwargs):
        with lxc_update._import_slot(exclusive=True) as admitted:
            assert not admitted
        if identifier is not None:
            with pytest.raises(UploadError, match="already in progress"):
                uploads.discard(identifier)
        observed.append((args, kwargs))
        return {"ok": True}

    service = SimpleNamespace(store=SimpleNamespace(path=tmp_path / "romarr.json"),
                              manual_uploads=uploads, _adopt=adopt)
    assert ROMarr.adopt(service, str(source), "nes", force=True) == {"ok": True}
    assert len(observed) == 1 and observed[0][1]["force"]
    with lxc_update._import_slot(exclusive=True) as admitted:
        assert admitted
        result = ROMarr.adopt(service, str(source), "nes")
        assert not result["ok"] and "LXC update" in result["reason"]
    assert len(observed) == 1
    assert source.read_bytes() == payload
    if identifier is not None:
        assert uploads.status(identifier)["done"]


def test_manual_import_releases_lock_with_an_inherited_descriptor(tmp_path, monkeypatch):
    """A copy of the descriptor must not keep an ended import locked."""
    fcntl = pytest.importorskip("fcntl")
    monkeypatch.setattr(lxc_update, "ROOT", tmp_path)
    flock = fcntl.flock
    inherited = None

    def duplicate_shared_lock(slot, mode):
        nonlocal inherited
        flock(slot, mode)
        if mode == fcntl.LOCK_SH | fcntl.LOCK_NB:
            inherited = lxc_update.os.dup(slot.fileno())

    monkeypatch.setattr(fcntl, "flock", duplicate_shared_lock)
    try:
        with lxc_update._import_slot(exclusive=False) as admitted:
            assert admitted and inherited is not None
            with lxc_update._import_slot(exclusive=True) as update:
                assert not update
        with lxc_update._import_slot(exclusive=True) as update:
            assert update
    finally:
        if inherited is not None:
            lxc_update.os.close(inherited)


@pytest.mark.parametrize("manual_import", [True, False])
def test_lxc_worker_cleans_only_confirmed_pre_swap_refusals(tmp_path, monkeypatch, manual_import):
    """Release staging space when active work keeps the service running."""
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
    monkeypatch.setattr(lxc_update, "_prepare", lambda txn, _target: txn)
    stable = lxc_update.Target("stable", "v1.21.0", "a" * 40)

    if manual_import:
        monkeypatch.setattr(lxc_update, "_activate", lambda *_args: pytest.fail("must not stop ROMarr"))
        with lxc_update._import_slot(exclusive=False) as admitted:
            assert admitted
            with pytest.raises(RuntimeError, match="Manual imports are active"):
                lxc_update.run_worker(stable, 123, "http://127.0.0.1:6868/api/health", "b" * 32)
    else:
        monkeypatch.setattr(lxc_update, "_same_unit", lambda _: True)
        (tmp_path / "romarr.json").write_text('{"queue":[{"state":"importing"}]}')
        with pytest.raises(RuntimeError, match="Downloads or imports are active"):
            lxc_update.run_worker(stable, 123, "http://127.0.0.1:6868/api/health", "b" * 32)
    assert not list((tmp_path / lxc_update.STATE).iterdir())
    assert not (tmp_path / lxc_update.RECOVERY).exists()



def test_successful_lxc_activation_survives_an_unwritable_receipt(tmp_path, monkeypatch, capsys):
    pytest.importorskip("fcntl")
    monkeypatch.setattr(lxc_update, "ROOT", tmp_path)
    monkeypatch.setattr(lxc_update.os, "geteuid", lambda: 0)
    original_stat = Path.stat

    def stat(path, *args, **kwargs):
        report = original_stat(path, *args, **kwargs)
        if path == tmp_path / lxc_update.STATE:
            fields = list(report)
            fields[4] = 0
            return lxc_update.os.stat_result(fields)
        return report

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(lxc_update, "_run", lambda *_args: "lxc")
    monkeypatch.setattr(lxc_update, "_prepare", lambda txn, _target: txn)
    activated = []
    monkeypatch.setattr(lxc_update, "_activate", lambda *args: activated.append(args))

    def reject_receipt(state, _attempt):
        assert state == "applied"
        raise OSError("fixture receipt write failed")

    monkeypatch.setattr(lxc_update, "_result", reject_receipt)
    lxc_update.run_worker(lxc_update.Target("stable", "v1.21.0", "a" * 40), 123,
                          "http://127.0.0.1:6868/api/health", "b" * 32)
    assert len(activated) == 1
    assert "completion receipt could not be saved" in capsys.readouterr().err


def test_health_requires_the_same_pid_on_both_sides_of_each_probe(monkeypatch):
    """A reply received during a restart does not count toward service stability."""
    from contextlib import contextmanager
    from types import SimpleNamespace

    health = "http://127.0.0.1:6868/api/health"
    pids = iter(["101", "101", "101", "202", "202", "202", "202", "202"])
    probes = []

    @contextmanager
    def response(url, timeout):
        probes.append(url)
        yield SimpleNamespace(status=200, geturl=lambda: url, read=lambda _: b'{"ok": true}')

    monkeypatch.setattr(lxc_update, "_run", lambda *args: next(pids))
    monkeypatch.setattr(lxc_update, "build_opener", lambda _: SimpleNamespace(open=response))
    monkeypatch.setattr(lxc_update.time, "sleep", lambda _: None)
    lxc_update._health(health)
    assert probes == [health] * 4


def test_lxc_prepare_reads_rom_hub_pin_from_locks_and_falls_back_to_dockerfile(tmp_path, monkeypatch):
    """Issue #830: ROM Hub pin moved from Dockerfile to locks/alpine-runtime.in."""
    repo_root = Path(__file__).resolve().parents[1]
    real_lock = (repo_root / "locks" / "alpine-runtime.in").read_text(encoding="utf-8")
    real_dockerfile = (repo_root / "Dockerfile").read_text(encoding="utf-8")
    legacy_sha = "1" * 40
    legacy_dockerfile = f'RUN pip install "rom-hub @ https://github.com/BlizzHacker/rom-hub/archive/{legacy_sha}.tar.gz"\n'

    # 1. Live repo layout: locks/alpine-runtime.in holds the pin (with full #sha256=...), Dockerfile does not.
    import re
    expected_match = re.search(
        r"rom-hub @ https://github\.com/BlizzHacker/rom-hub/archive/[0-9a-f]{40}\.tar\.gz#sha256=[0-9a-f]{64}",
        real_lock,
    )
    assert expected_match is not None, "locks/alpine-runtime.in must pin rom-hub with a 64-hex sha256 digest"
    expected_pin = expected_match.group(0)

    modern = tmp_path / "modern"
    (modern / "locks").mkdir(parents=True)
    (modern / "Dockerfile").write_text(real_dockerfile, encoding="utf-8")
    (modern / "locks" / "alpine-runtime.in").write_text(real_lock, encoding="utf-8")
    pin = lxc_update._rom_hub_pin(modern)
    assert pin == expected_pin

    # 2. Legacy layout: older release with pin only in Dockerfile and no locks/alpine-runtime.in.
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "Dockerfile").write_text(legacy_dockerfile, encoding="utf-8")
    assert lxc_update._rom_hub_pin(legacy) == (
        f"rom-hub @ https://github.com/BlizzHacker/rom-hub/archive/{legacy_sha}.tar.gz"
    )

    # 3. Missing pin in both files refuses cleanly.
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "Dockerfile").write_text("FROM alpine\n", encoding="utf-8")
    assert lxc_update._rom_hub_pin(empty) is None

    # 4. _prepare checks out locks/alpine-runtime.in when present and passes its pin to pip on Python 3.12+.
    monkeypatch.setattr(lxc_update.sys, "version_info", (3, 12, 0))
    rev = "a" * 40
    for case_name, has_lock in (("modern", True), ("legacy", False)):
        txn = tmp_path / f"txn-{case_name}"
        txn.mkdir()
        commands = []

        def fake_run(*args, cwd=None, timeout=None):
            commands.append(args)
            if args[:2] == ("git", "rev-parse"):
                return rev
            if args[:2] == ("git", "ls-tree"):
                lines = [
                    "100644 blob 111\tromarr/auth.py",
                    "100644 blob 222\trequirements.txt",
                    "100644 blob 333\tDockerfile",
                ]
                if has_lock:
                    lines.append("100644 blob 444\tlocks/alpine-runtime.in")
                return "\n".join(lines)
            if args[:2] == ("git", "checkout"):
                src = Path(cwd)
                (src / "romarr").mkdir(parents=True, exist_ok=True)
                (src / "romarr" / "auth.py").write_text("# auth\n", encoding="utf-8")
                (src / "requirements.txt").write_text("requests\n", encoding="utf-8")
                if has_lock:
                    (src / "Dockerfile").write_text(real_dockerfile, encoding="utf-8")
                    (src / "locks").mkdir(parents=True, exist_ok=True)
                    (src / "locks" / "alpine-runtime.in").write_text(real_lock, encoding="utf-8")
                else:
                    (src / "Dockerfile").write_text(legacy_dockerfile, encoding="utf-8")
                return ""
            if args[:2] == ("git", "show"):
                return "2026-12-26T00:00:00Z"
            return ""

        monkeypatch.setattr(lxc_update, "_run", fake_run)
        lxc_update._prepare(txn, lxc_update.Target("stable", "v1.31.2", rev))
        checkout_cmd = next(c for c in commands if c[:2] == ("git", "checkout"))
        assert ("locks/alpine-runtime.in" in checkout_cmd) is has_lock
        pip_cmd = next(c for c in commands if len(c) > 4 and c[2] == "pip")
        if has_lock:
            assert pin in pip_cmd
        else:
            assert f"rom-hub @ https://github.com/BlizzHacker/rom-hub/archive/{legacy_sha}.tar.gz" in pip_cmd


def test_lxc_prepare_omits_rom_hub_on_python_311(tmp_path, monkeypatch):
    """On supported Python 3.11, _prepare skips ROM Hub without requiring a pin."""
    monkeypatch.setattr(lxc_update.sys, "version_info", (3, 11, 9))
    rev = "b" * 40
    txn = tmp_path / "txn-py311"
    txn.mkdir()
    commands = []

    def fake_run(*args, cwd=None, timeout=None):
        commands.append(args)
        if args[:2] == ("git", "rev-parse"):
            return rev
        if args[:2] == ("git", "ls-tree"):
            return "\n".join([
                "100644 blob 111\tromarr/auth.py",
                "100644 blob 222\trequirements.txt",
                "100644 blob 333\tDockerfile",
            ])
        if args[:2] == ("git", "checkout"):
            src = Path(cwd)
            (src / "romarr").mkdir(parents=True, exist_ok=True)
            (src / "romarr" / "auth.py").write_text("# auth\n", encoding="utf-8")
            (src / "requirements.txt").write_text("requests\n", encoding="utf-8")
            (src / "Dockerfile").write_text("FROM alpine\n", encoding="utf-8")
            return ""
        if args[:2] == ("git", "show"):
            return "2026-12-26T00:00:00Z"
        return ""

    monkeypatch.setattr(lxc_update, "_run", fake_run)
    lxc_update._prepare(txn, lxc_update.Target("stable", "v1.31.2", rev))
    pip_cmd = next(c for c in commands if len(c) > 4 and c[2] == "pip")
    assert not any("rom-hub" in arg for arg in pip_cmd)


def test_proxmox_scripts_read_rom_hub_pin_from_locks_alpine_runtime(tmp_path):
    """Issue #830: exercise every Proxmox install/update script's ROM Hub pin extraction."""
    import re
    import shutil
    import subprocess

    repo_root = Path(__file__).resolve().parents[1]
    real_lock = (repo_root / "locks" / "alpine-runtime.in").read_text(encoding="utf-8")
    real_pin_match = re.search(
        r"rom-hub @ https://github\.com/BlizzHacker/rom-hub/archive/[0-9a-f]{40}\.tar\.gz#sha256=[0-9a-f]{64}",
        real_lock,
    )
    assert real_pin_match is not None, "locks/alpine-runtime.in must pin rom-hub with sha256"

    scripts = (
        ("proxmox/ct/update.sh", "rom_hub_spec", "${STAGE}/"),
        ("proxmox/ct/romarr.sh", "rom_hub_spec", ""),
        ("packaging/proxmox/install/romarr-install.sh", "ROM_HUB_SPEC", "/opt/romarr/"),
        ("packaging/proxmox/ct/romarr.sh", "ROM_HUB_SPEC", "/opt/romarr/"),
    )
    bash = shutil.which("bash")
    lock_pin = f"rom-hub @ https://github.com/BlizzHacker/rom-hub/archive/{'a' * 40}.tar.gz#sha256={'b' * 64}"
    docker_pin = f"rom-hub @ https://github.com/BlizzHacker/rom-hub/archive/{'c' * 40}.tar.gz"
    commented_pin = f"# rom-hub @ https://github.com/BlizzHacker/rom-hub/archive/{'f' * 40}.tar.gz"

    for rel, var_name, prefix in scripts:
        text = (repo_root / rel).read_text(encoding="utf-8")
        block_match = re.search(
            r"(?ms)^[ \t]*for pin_file in [^\n]*locks/alpine-runtime\.in[^\n]*\n.*?^[ \t]*done$",
            text,
        )
        assert block_match is not None, f"{rel} missing pin_file lookup loop"
        loop_code = block_match.group(0)
        if prefix == "/opt/romarr/":
            loop_code = loop_code.replace("/opt/romarr/", "${STAGE}/")

        if not bash:
            continue

        for case, lock_body, docker_body, expected in (
            ("lock-precedence", f"{commented_pin}\n{lock_pin}\n", f'RUN pip install "{docker_pin}"\n', lock_pin),
            ("dockerfile-fallback", None, f'{commented_pin}\nRUN pip install "{docker_pin}"\n', docker_pin),
            ("missing-pin", "# no pin here\n", "FROM alpine\n", ""),
        ):
            stage = tmp_path / f"{Path(rel).stem}-{case}-{abs(hash(rel))}"
            stage.mkdir(parents=True, exist_ok=True)
            if lock_body is not None:
                (stage / "locks").mkdir(exist_ok=True)
                (stage / "locks" / "alpine-runtime.in").write_text(lock_body, encoding="utf-8", newline="\n")
            (stage / "Dockerfile").write_text(docker_body, encoding="utf-8", newline="\n")

            harness = (
                "set -euo pipefail\n"
                "STAGE=.\n"
                f"{var_name}=\"\"\n"
                f"{loop_code.replace(chr(13), '')}\n"
                f"printf '%s' \"${{{var_name}}}\"\n"
            )
            proc = subprocess.run(
                [bash, "-s"],
                input=harness.encode("utf-8"),
                cwd=str(stage),
                capture_output=True,
                timeout=15,
            )
            stdout = proc.stdout.decode("utf-8", errors="replace").strip()
            stderr = proc.stderr.decode("utf-8", errors="replace")
            assert proc.returncode == 0, f"{rel} ({case}) failed: {stderr}"
            assert stdout == expected, f"{rel} ({case}): got {stdout!r}, expected {expected!r}"

    # proxmox/install/romarr-install.sh enforces hash-verified lock files directly.
    install_text = (repo_root / "proxmox/install/romarr-install.sh").read_text(encoding="utf-8")
    guard_match = re.search(
        r"(?ms)^if \[\[ ! -s locks/alpine-runtime\.txt.*?^fi$",
        install_text,
    )
    assert guard_match is not None, "proxmox/install/romarr-install.sh missing verified lock guard"
    assert "--require-hashes" in install_text
    extract_match = re.search(r'\$\((grep [^\n]+locks/alpine-runtime\.in)\)', install_text)
    assert extract_match is not None, "proxmox/install/romarr-install.sh missing rom-hub lock extraction"
    if bash:
        guard_code = guard_match.group(0).replace(chr(13), "")
        extract_cmd = extract_match.group(1)
        for case, lock_body, should_pass in (
            ("valid-hashed-pin", f"{commented_pin}\n{lock_pin}\n", True),
            ("unhashed-pin-refused", f"{docker_pin}\n", False),
            ("missing-pin-refused", "# no pin\n", False),
        ):
            stage = tmp_path / f"install-verified-{case}"
            (stage / "locks").mkdir(parents=True, exist_ok=True)
            (stage / "locks" / "alpine-runtime.txt").write_text("requests==2.32.3\n", encoding="utf-8", newline="\n")
            (stage / "locks" / "browser-build.txt").write_text("setuptools==75.0.0\n", encoding="utf-8", newline="\n")
            (stage / "locks" / "alpine-runtime.in").write_text(lock_body, encoding="utf-8", newline="\n")
            harness = (
                "set -euo pipefail\n"
                "msg_error() { printf '%s\\n' \"$1\" >&2; }\n"
                f"{guard_code}\n"
                f"printf '%s' \"$({extract_cmd})\"\n"
            )
            proc = subprocess.run(
                [bash, "-s"],
                input=harness.encode("utf-8"),
                cwd=str(stage),
                capture_output=True,
                timeout=15,
            )
            stdout = proc.stdout.decode("utf-8", errors="replace").strip()
            if should_pass:
                assert proc.returncode == 0, f"romarr-install.sh ({case}) failed: {proc.stderr.decode('utf-8', 'replace')}"
                assert stdout == lock_pin
            else:
                assert proc.returncode != 0, f"romarr-install.sh ({case}) should have rejected unverified lock"
