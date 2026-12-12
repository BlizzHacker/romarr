"""Exercise host-controlled hooks with inert temporary scripts and loopback HTTP."""

from __future__ import annotations

import hashlib
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import shlex
import sys
import threading
import time

import pytest
import requests

from romarr import custom_script as hooks
from romarr.app import ROMarr, make_handler
from romarr.auth import SESSION_COOKIE
from romarr.notify import Message, Notifier

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux") or getattr(os, "geteuid", lambda: 0)() == 0,
    reason="The real hook runs only as an unprivileged Linux user.",
)


def pin(root: Path, source: str):
    """Add an immutable approved hook and return its local provision settings."""
    root.mkdir(exist_ok=True)
    path = root / "example-hook"
    path.write_text(source)
    path.chmod(0o500)
    return path, {
        "ROMARR_CUSTOM_SCRIPT_ENABLED": "1",
        "ROMARR_CUSTOM_SCRIPT_NAME": path.name,
        "ROMARR_CUSTOM_SCRIPT_SHA256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


@pytest.fixture
def sample(tmp_path):
    """The only action is appending a line to this test's temporary artifact."""
    output = tmp_path / "events"
    path, env = pin(tmp_path / "scripts", (
        "#!/bin/sh\n"
        "printf '%s|%s|%s|%s|%s\\n' "
        '"$ROMARR_EVENT_TYPE" "$ROMARR_PLATFORM" "$ROMARR_API_KEY" "$SECRET_CANARY" "$#"' +
        " >> " + shlex.quote(str(output)) + "\n"))
    return path, env, output


def idle(runner):
    """Wait for the real background notification to finish, never sleep a fixed duration."""
    deadline = time.monotonic() + 2
    while runner._reserved.locked() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not runner._reserved.locked()


def test_grab_import_failure_and_admin_test_use_only_public_context(sample, tmp_path, monkeypatch):
    """The approved executable gets one fixed event and slug; all sensitive context is ignored."""
    _, env, output = sample
    monkeypatch.setenv("ROMARR_API_KEY", "not-for-a-hook")
    monkeypatch.setenv("SECRET_CANARY", "also-not-for-a-hook")
    runner, why = hooks.from_env(env, tmp_path / "romarr.json", auth_enabled=True)
    assert runner is not None and not why
    notifier = Notifier(custom_script=runner)
    for event in ("grab", "import", "failure"):
        result = notifier.send(Message(event, "untrusted-title", body="untrusted-body",
                                        url="https://example.invalid/?token=do-not-pass",
                                        external_request_id="sensitive", platform="snes"))
        assert result == [{"name": hooks.LABEL, "ok": True,
                           "detail": "Queued one local script notification.", "queued": True}]
        idle(runner)
    assert not notifier.send(Message("update", "Not a hook event"))
    assert not notifier.send(Message("test", "Internal messages cannot request a test"))
    assert not notifier.send(Message("grab", "Generic Test"), include_custom_script=False)
    assert runner.submit("test", "https://example.invalid/sensitive", test=True)[0]
    assert output.read_text().splitlines() == [
        "grab|snes|||0", "import|snes|||0", "failure|snes|||0", "test||||0",
    ]


def test_requires_host_enablement_auth_and_valid_pin(sample, tmp_path, monkeypatch):
    """Settings, an open server, another platform or a path cannot enable a hook."""
    _, env, output = sample
    data = tmp_path / "romarr.json"
    assert hooks.from_env({}, data, auth_enabled=True)[0] is None
    assert hooks.from_env(env, data, auth_enabled=False)[0] is None
    for name in ("../unapproved", "/tmp/script", r"scripts\example", "-option"):
        assert hooks.from_env({**env, "ROMARR_CUSTOM_SCRIPT_NAME": name}, data, auth_enabled=True)[0] is None
    assert hooks.from_env({**env, "ROMARR_CUSTOM_SCRIPT_EVENTS": "upgrade"}, data, auth_enabled=True)[0] is None
    with monkeypatch.context() as outer:
        outer.setattr(hooks.os, "geteuid", lambda: 0)
        assert hooks.from_env(env, data, auth_enabled=True)[0] is None
    with monkeypatch.context() as outer:
        outer.setattr(hooks.sys, "platform", "win32")
        assert hooks.from_env(env, data, auth_enabled=True)[0] is None
    assert not output.exists()


def test_rejects_changes_symlinks_and_writeable_executables(sample, tmp_path):
    """Reject an unpinned file, a writable file and a substituted symlink."""
    path, env, output = sample
    runner, _ = hooks.from_env(env, tmp_path / "romarr.json", auth_enabled=True)
    path.chmod(0o700)
    assert "read-only" in runner.submit("test", test=True)[1]
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(0o500)
    assert "SHA-256" in runner.submit("test", test=True)[1]
    path.rename(path.with_name("renamed"))
    path.symlink_to(path.with_name("renamed"))
    assert not runner.submit("test", test=True)[0]
    assert not output.exists()


def test_only_one_process_and_timeouts_are_supervised(tmp_path, monkeypatch):
    """No backlog spawns behind a blocked hook; its output can never fill a pipe."""
    output = tmp_path / "events"
    _, env = pin(tmp_path / "scripts", (
        "#!/bin/sh\n"
        "printf 'started\\n' >> " + shlex.quote(str(output)) + "\n"
        "yes synthetic-output &\n"
        "sleep 3\n"
        "printf 'must-not-run\\n' >> " + shlex.quote(str(output)) + "\n"))
    monkeypatch.setattr(hooks, "TIMEOUT", 0.25)
    runner, _ = hooks.from_env(env, tmp_path / "romarr.json", auth_enabled=True)
    assert runner.submit("grab")[0]
    second = runner.submit("import")
    assert not second[0] and "busy" in second[1]
    idle(runner)
    assert output.read_text() == "started\n"
    assert not runner.submit("test", test=True)[0]
    assert output.read_text() == "started\nstarted\n"


def test_successful_return_does_not_leave_same_group_child(tmp_path):
    """Reap the leader only after removing any descendants in its process group."""
    output = tmp_path / "events"
    _, env = pin(tmp_path / "scripts", (
        "#!/bin/sh\n"
        "( sleep 0.35; printf 'escaped\\n' >> " + shlex.quote(str(output)) + " ) &\n"
        "exit 0\n"))
    runner, _ = hooks.from_env(env, tmp_path / "romarr.json", auth_enabled=True)
    assert runner.submit("test", test=True)[0]
    time.sleep(0.45)
    assert not output.exists()


def test_http_hook_test_needs_a_local_admin_key_and_accepts_no_arguments(sample, tmp_path):
    """Prove browser sessions, forwarded traffic, query keys and args are not an execution API."""
    _, env, output = sample
    key = "synthetic-local-admin-key"
    svc = ROMarr({**env, "ROMARR_DATA": str(tmp_path / "romarr.json"), "ROMARR_API_KEY": key})
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    base = f"http://127.0.0.1:{server.server_port}/api/v1/connection"
    body = {"type": "custom-script"}
    header = {"X-Api-Key": key}
    try:
        def post(data, *, path="/test", **kwargs):
            """Send only to the test server."""
            return requests.post(base + path, json=data, timeout=8, **kwargs)

        assert post(body).status_code == 401
        assert post(body, cookies={SESSION_COOKIE: svc.auth.issue_session()}).status_code == 403
        assert post(body, path=f"/test?apikey={key}").status_code == 403
        assert post(body, headers={**header, "X-Forwarded-For": "192.0.2.5"}).status_code == 403
        assert post({**body, "args": ["/not-approved"]}, headers=header).status_code == 400
        assert post(body, headers=header, path="").status_code == 400
        assert post({}, headers=header).json()["results"] == []
        assert not output.exists()
        assert post(body, headers=header).json()["ok"]
        assert output.read_text() == "test||||0\n"
        public = requests.get(base, headers=header, timeout=5).json()["local_script"]
        assert public["enabled"] is True and "SHA-256" not in str(public)
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)
