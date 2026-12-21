"""Unit coverage for private opt-in assembly and startup trust guards."""
from importlib import import_module
import hashlib
import json
import ssl
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
LINUX = pytest.mark.skipif(sys.platform != "linux", reason="requires Linux ownership and mode checks")


@pytest.fixture
def assembly(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return import_module("assemble_on_demand_linux_preview")


@pytest.fixture
def launcher(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return import_module("launch_on_demand_linux_preview")


@pytest.mark.parametrize("revision", ["HEAD", "1234567", "g" * 40, "a" * 40 + "\n"])
def test_assembly_rejects_non_exact_revision_before_git(assembly, monkeypatch, tmp_path, revision):
    def unexpected(*a, **k):
        pytest.fail("Non-exact input must be rejected before querying Git")

    monkeypatch.setattr(assembly, "run", unexpected)
    with pytest.raises(ValueError, match="full reviewed Git commit"):
        assembly.stage(tmp_path, tmp_path, tmp_path / "new", revision)


@pytest.mark.parametrize("fault", ["requested-object-is-not-commit", "wrong-app-ancestry", "edited-helper"])
def test_assembly_refuses_unreviewed_bytes_before_attestation(assembly, monkeypatch, tmp_path, fault):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    filenames = ("assemble_on_demand_linux_preview.py", "stage_published_host_companion.py",
                 "stage_host_companion.py")
    for name in filenames:
        (scripts / name).write_bytes(b"reviewed\n")
    monkeypatch.setattr(assembly, "__file__", str(scripts / filenames[0]))
    pin = "a" * 40

    def fake_git(args, **kwargs):
        assert args[0] == "git", "No artifact verification after rejected local source"
        subcommand = args[3]
        if subcommand == "rev-parse":
            assert args[-1] == pin + "^{commit}"
            resolved = "b" * 40 if fault == "requested-object-is-not-commit" else pin
            return SimpleNamespace(stdout=resolved + "\n")
        if subcommand == "merge-base":
            assert args[-3:] == ["--is-ancestor", assembly.APP_SOURCE_REV, pin]
            if fault == "wrong-app-ancestry":
                raise subprocess.CalledProcessError(1, args)
            return SimpleNamespace(stdout=b"")
        assert subcommand == "show" and args[-1].startswith(pin + ":scripts/")
        if args[-1].endswith(filenames[-1]) and fault == "edited-helper":
            return SimpleNamespace(stdout=b"mismatched\n")
        return SimpleNamespace(stdout=b"reviewed\n")

    monkeypatch.setattr(assembly, "run", fake_git)
    output = tmp_path / "new"
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        assembly.stage(tmp_path, tmp_path, output, pin)
    assert not output.exists()


def test_provenance_labels_distinct_application_native_and_packaging_revisions(assembly):
    pin = "a" * 40
    assert assembly.APP_SOURCE_REV != assembly.NATIVE_SOURCE_REV
    receipt = assembly.provenance_receipt(pin).splitlines()
    assert receipt[0] == "ROMarr application source: " + assembly.APP_SOURCE_REV
    assert receipt[1] == "Reviewed packaging source: " + pin
    assert receipt[2].endswith(" " + assembly.NATIVE_SOURCE_REV)


@LINUX
@pytest.mark.parametrize("fault", ["wrong-mode", "duplicate", "unknown", "missing", "password-mode",
                                  "password-symlink", "relative-password", "userinfo", "native-changed", None])
def test_launch_settings_use_only_fixed_allowlisted_inputs(launcher, monkeypatch, tmp_path, fault):
    pwd = tmp_path / "password"
    pwd.write_text("test-only", encoding="ascii")
    pwd.chmod(0o600)
    native = tmp_path / "native/libromm.so.1.1.0"
    native.parent.mkdir()
    native.write_bytes(b"fixture")
    monkeypatch.setattr(launcher, "NATIVE_SHA", hashlib.sha256(b"fixture").hexdigest())
    config = tmp_path / "settings.json"
    data = {"library_id": "one-library", "server": "https://romm.invalid",
            "username": "test-user", "password_file": str(pwd)}
    if fault == "unknown":
        data["native_command"] = "unrecognized"
    if fault == "missing":
        del data["library_id"]
    if fault == "password-mode":
        pwd.chmod(0o644)
    if fault == "password-symlink":
        (tmp_path / "symlink").symlink_to(pwd)
        data["password_file"] = str(tmp_path / "symlink")
    if fault == "relative-password":
        data["password_file"] = "password"
    if fault == "userinfo":
        data["server"] = "https://name@romm.invalid"
    if fault == "native-changed":
        native.write_bytes(b"unexpected")
    encoded = json.dumps(data)
    if fault == "duplicate":
        encoded = encoded[:-1] + ', "library_id": "other"}'
    config.write_text(encoded, encoding="ascii")
    config.chmod(0o644 if fault == "wrong-mode" else 0o600)
    if fault is not None:
        with pytest.raises((OSError, ValueError, RuntimeError)):
            launcher.local_romm_settings(config, tmp_path)
        return
    got = launcher.local_romm_settings(config, tmp_path)
    assert got == {
        "ROMARR_ON_DEMAND_LIBRARY_ID": "one-library",
        "ROMARR_ON_DEMAND_SERVER": "https://romm.invalid",
        "ROMARR_ON_DEMAND_USERNAME": "test-user",
        "ROMARR_ON_DEMAND_PASSWORD_FILE": str(pwd),
        "ROMARR_ON_DEMAND_NATIVE_LIBRARY": str(native),
        "ROMARR_ON_DEMAND_NATIVE_SHA256": launcher.NATIVE_SHA,
    }


@pytest.mark.parametrize("enabled,claimed,password_hash,expected", [
    (False, True, "fixture", False), (True, False, "fixture", False),
    (True, True, "", False), (True, True, "fixture", True),
])
def test_owner_auth_guard(launcher, enabled, claimed, password_hash, expected):
    service = SimpleNamespace(auth=SimpleNamespace(enabled=enabled, password_hash=password_hash),
                              claimed=claimed)
    assert launcher.has_owner_auth(service) is expected


@LINUX
def test_tls_is_required_before_preview_state_is_created(launcher, monkeypatch, tmp_path):
    key, cert, state = (tmp_path / name for name in ("bad.key", "bad.pem", "preview-state"))
    key.write_bytes(b"not a key")
    cert.write_bytes(b"not a certificate")
    key.chmod(0o600)
    monkeypatch.setattr(launcher.os, "geteuid", lambda: 65534)
    monkeypatch.setattr(launcher.os, "umask", lambda _mode: None)
    real_lstat = Path.lstat

    def local_owner(path, *args, **kwargs):
        value = real_lstat(path, *args, **kwargs)
        if path == key:
            return SimpleNamespace(st_uid=65534, st_mode=value.st_mode)
        return value

    monkeypatch.setattr(Path, "lstat", local_owner)
    monkeypatch.setattr(sys, "argv", ["preview", "--enable-companion-preview", "--initialize",
                                     "--state", str(state), "--tls-cert", str(cert), "--tls-key", str(key)])
    with pytest.raises(SystemExit) as fail:
        launcher.main()
    assert fail.value.code == 1
    assert not state.exists()


def test_preview_tls_uses_hardened_server_context_and_requires_tls_1_2(launcher, monkeypatch):
    seen = []
    create = ssl.create_default_context

    def create_context(purpose):
        assert purpose == ssl.Purpose.CLIENT_AUTH
        return create(purpose=purpose)

    def load_chain(context, cert, key):
        assert context.protocol == ssl.PROTOCOL_TLS_SERVER
        assert context.minimum_version >= ssl.TLSVersion.TLSv1_2
        seen.append((cert, key))

    monkeypatch.setattr(ssl, "create_default_context", create_context)
    monkeypatch.setattr(ssl.SSLContext, "load_cert_chain", load_chain)
    context = launcher.preview_tls_context(Path("cert.pem"), Path("key.pem"))
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2
    assert seen == [(Path("cert.pem"), Path("key.pem"))]


@LINUX
def test_rejected_password_leaves_no_preview_state(launcher, monkeypatch, tmp_path):
    key, cert, state = (tmp_path / name for name in ("tls.key", "tls.pem", "preview-state"))
    key.write_bytes(b"key")
    cert.write_bytes(b"cert")
    key.chmod(0o600)
    monkeypatch.setattr(launcher.os, "geteuid", lambda: 65534)
    monkeypatch.setattr(launcher.os, "umask", lambda _mode: None)
    monkeypatch.setattr(launcher, "preview_tls_context", lambda *_a: object())
    monkeypatch.setattr(launcher.sys.stdin, "isatty", lambda: False, raising=False)
    real_lstat = Path.lstat

    def local_owner(path, *args, **kwargs):
        value = real_lstat(path, *args, **kwargs)
        if path == key:
            return SimpleNamespace(st_uid=65534, st_mode=value.st_mode)
        return value

    monkeypatch.setattr(Path, "lstat", local_owner)
    monkeypatch.setattr(sys, "argv", ["preview", "--enable-companion-preview", "--initialize",
                                     "--state", str(state), "--tls-cert", str(cert), "--tls-key", str(key)])
    with pytest.raises(SystemExit) as fail:
        launcher.main()
    assert fail.value.code == 1
    assert not state.exists(), "a failed --initialize must be retryable"


def test_stalled_tls_client_does_not_block_other_clients(launcher, monkeypatch, tmp_path):
    import http.client
    import shutil
    import socket
    import threading
    import time
    from http.server import BaseHTTPRequestHandler

    if not shutil.which("openssl"):
        pytest.skip("OpenSSL CLI is required for a disposable loopback certificate")
    cert, key = tmp_path / "loopback.crt", tmp_path / "loopback.key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
                    "-out", str(cert), "-days", "1", "-subj", "/CN=127.0.0.1",
                    "-addext", "subjectAltName=IP:127.0.0.1"], check=True, capture_output=True)
    context = launcher.preview_tls_context(cert, key)
    monkeypatch.setattr(launcher, "HANDSHAKE_TIMEOUT", 1.0)

    class Hello(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_a):
            pass

    server = launcher.PreviewTLSServer(("127.0.0.1", 0), Hello, bind_and_activate=False)
    server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    server.server_bind()
    server.server_activate()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    stalled = socket.create_connection(("127.0.0.1", port))  # never sends a ClientHello
    try:
        client = ssl.create_default_context(cafile=str(cert))
        started = time.monotonic()
        conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=5, context=client)
        conn.request("GET", "/")
        assert conn.getresponse().read() == b"ok"
        conn.close()
        assert time.monotonic() - started < 1.0, "a stalled handshake must not delay other clients"
        stalled.settimeout(3)
        assert stalled.recv(1) == b"", "the stalled handshake is closed once it times out"
    finally:
        stalled.close()
        server.shutdown()
        server.server_close()
