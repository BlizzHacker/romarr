"""Synthetic regression tests for opt-in state encryption and key-safe exports."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from romarr import state_crypto
from romarr.app import ROMarr, make_handler
from romarr.health_fixes import create_backup
from romarr.ops import make_backup, read_backup
from romarr.state_db import StateDatabase, parse_url
from romarr.store import StateUnreadable, Store

pytest.importorskip("cryptography")
pytestmark = pytest.mark.skipif(os.name != "posix", reason="protected state uses POSIX private keys")

API = "synthetic-api-key-never-plain"
NESTED = "synthetic-debrid-pass-never-plain"
URL = f"https://example.invalid/file?passkey={NESTED}"
OLD = {"settings": {"_api_key": API, "max_queue": 801,
                    "indexers": [{"opaque_connection_value": URL}],
                    "redis_url": f"redis://:{NESTED}@cache.invalid"},
       "wanted": [], "events": []}


@pytest.fixture
def protected(tmp_path):
    """Provision a private key separate from the data directory."""
    path = tmp_path / "state" / "romarr.json"
    path.parent.mkdir()
    keys = tmp_path / "vault"
    state_crypto.create_key(keys)
    return path, keys, {"ROMARR_ENCRYPT_STATE": "1", "ROMARR_KEYS_DIR": str(keys)}


def test_key_generation_is_owner_only_and_never_overwrites(protected):
    _, keys, _ = protected
    key = keys / state_crypto.KEY_FILE
    original = key.read_bytes()
    assert len(original) == 32
    assert key.stat().st_mode & 0o777 == 0o600
    assert keys.stat().st_mode & 0o777 == 0o700
    with pytest.raises(FileExistsError):
        state_crypto.create_key(keys)
    assert key.read_bytes() == original


def test_local_plaintext_requires_explicit_and_atomic_conversion(protected, monkeypatch):
    path, _, env = protected
    path.write_text(json.dumps(OLD), encoding="utf-8")
    original = path.read_bytes()
    with pytest.raises(StateUnreadable, match="Plaintext state was not changed"):
        Store(path, env=env)
    assert path.read_bytes() == original
    authorized = {**env, "ROMARR_MIGRATE_PLAINTEXT_STATE": "1"}
    real_replace = os.replace

    def failed_replace(source, dest):
        """Assert only ciphertext was staged, then simulate a failed rename."""
        assert API.encode() not in Path(source).read_bytes()
        assert NESTED.encode() not in Path(source).read_bytes()
        assert Path(dest) == path
        raise OSError("synthetic rename failure")

    monkeypatch.setattr(os, "replace", failed_replace)
    with pytest.raises(StateUnreadable, match="conversion could not be committed"):
        Store(path, env=authorized)
    assert path.read_bytes() == original
    assert set(path.parent.iterdir()) == {path}
    monkeypatch.setattr(os, "replace", real_replace)

    migrated = Store(path, env=authorized)
    assert migrated.settings["indexers"] == OLD["settings"]["indexers"]
    sealed = path.read_text()
    assert API not in sealed and NESTED not in sealed
    assert json.loads(sealed)[0] == state_crypto.STATE_MARKER
    migrated.save(raise_on_error=True)
    assert json.loads(path.read_text())[1] != json.loads(sealed)[1]
    resumed = Store(path, env=env)
    assert resumed.settings["_api_key"] == API


def test_protected_document_fails_closed_on_disabled_missing_wrong_or_weak_key(protected, tmp_path):
    path, keys, env = protected
    store = Store(path, env=env)
    store.restore_settings(OLD["settings"])
    ciphertext = path.read_bytes()
    with pytest.raises(StateUnreadable, match="requires ROMARR_ENCRYPT_STATE=1"):
        Store(path, env={})
    wrong = tmp_path / "wrong"
    state_crypto.create_key(wrong)
    with pytest.raises(StateUnreadable, match="authenticate"):
        Store(path, env={**env, "ROMARR_KEYS_DIR": str(wrong)})
    key = keys / state_crypto.KEY_FILE
    key.chmod(0o644)
    with pytest.raises(StateUnreadable, match="owner-only"):
        Store(path, env=env)
    key.chmod(0o600)
    renamed = keys / "original"
    key.rename(renamed)
    with pytest.raises(StateUnreadable, match="Restore the original key"):
        Store(path, env=env)
    key.symlink_to(renamed)
    with pytest.raises(StateUnreadable, match="Restore the original key"):
        Store(path, env=env)
    assert path.read_bytes() == ciphertext


def test_corrupt_or_unknown_envelope_cannot_fall_back_to_defaults(protected):
    path, _, env = protected
    Store(path, env=env).restore_settings(OLD["settings"])
    stored = json.loads(path.read_text())
    for invalid in (["romarr-state-v2", *stored[1:]], [stored[0], stored[1], "AAAA"], '["romarr-state-v1",'):
        text = invalid if isinstance(invalid, str) else json.dumps(invalid)
        path.write_text(text)
        with pytest.raises(StateUnreadable, match="damaged|authenticate"):
            Store(path, env=env)
        assert path.read_text() == text


def test_real_sqlite_uses_ciphertext_and_does_not_migrate_plain_database(protected, tmp_path):
    path, _, env = protected
    fresh = tmp_path / "fresh.db"
    config = {**env, "ROMARR_DATABASE_URL": f"sqlite:///{fresh}"}
    s = Store(path, env=config)
    s.restore_settings(OLD["settings"])
    with sqlite3.connect(fresh) as connection:
        row = connection.execute("SELECT body FROM romarr_state WHERE id = 'state'").fetchone()[0]
    assert json.loads(row)[0] == state_crypto.STATE_MARKER
    assert API not in row and NESTED not in row and NESTED.encode() not in fresh.read_bytes()
    assert Store(path, env=config).settings["_api_key"] == API

    legacy = tmp_path / "plaintext.db"
    unprotected = StateDatabase(parse_url(f"sqlite:///{legacy}"))
    unprotected.write(json.dumps(OLD))
    with pytest.raises(StateUnreadable, match="not migrate a plaintext database in place"):
        Store(path, database=unprotected, env={**env, "ROMARR_MIGRATE_PLAINTEXT_STATE": "1"})
    assert json.loads(unprotected.read()) == OLD


def test_empty_database_accepts_only_authenticated_encrypted_seed_and_health_never_copies_legacy(protected, tmp_path):
    path, _, env = protected
    db = StateDatabase(parse_url(f"sqlite:///{tmp_path}/empty.db"))
    path.write_text(json.dumps(OLD), encoding="utf-8")
    with pytest.raises(StateUnreadable, match="not migrate a plaintext database"):
        Store(path, database=db, env={**env, "ROMARR_MIGRATE_PLAINTEXT_STATE": "1"})
    assert db.read() is None
    Store(path, env={**env, "ROMARR_MIGRATE_PLAINTEXT_STATE": "1"})
    s = Store(path, database=db, env=env)
    assert db.read() == path.read_text()
    path.write_text(json.dumps({"settings": {"_api_key": "legacy-sidecar"}}))
    response = create_backup(SimpleNamespace(store=s))
    assert response["ok"] and response["encrypted"] and not response["contains_encryption_key"]
    backup = path.parent / "backups" / response["backup"]
    assert backup.read_text() == db.read()
    assert "legacy-sidecar" not in backup.read_text()


def test_public_and_sealed_backups_do_not_export_key_or_plaintext(protected, tmp_path):
    path, keys, env = protected
    s = Store(path, env=env)
    settings = OLD["settings"]
    ordinary = make_backup(settings, cipher=s.state_crypto)
    assert ordinary["settings"] == {"max_queue": 801}
    assert ordinary["limited"] and not ordinary["contains_encryption_key"]
    assert "only contains basic preferences" in read_backup(ordinary)[1]
    sealed = make_backup(settings, include_secrets=True, cipher=s.state_crypto)
    dumped = json.dumps(sealed)
    assert API not in dumped and NESTED not in dumped and str(keys) not in dumped
    assert sealed["encrypted"] and not sealed["contains_encryption_key"]
    assert read_backup(sealed, cipher=s.state_crypto)[0] == settings
    with pytest.raises(ValueError, match="original key"):
        read_backup(sealed)
    with pytest.raises(ValueError, match="authenticate"):
        read_backup(sealed, cipher=state_crypto.StateCipher(bytes(32)))
    with pytest.raises(ValueError, match="authenticate"):
        s.state_crypto.open(sealed["sealed"])  # Backup cannot be replayed as Store state.


def test_backup_http_stays_authenticated_and_rejects_wrong_key_before_restoring(protected):
    path, _, env = protected
    svc = ROMarr({**env, "ROMARR_DATA": str(path), "ROMARR_API_KEY": API})
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    base = f"http://127.0.0.1:{server.server_port}/api/v1"
    headers = {"X-Api-Key": API}
    try:
        assert requests.get(base + "/backup", timeout=5).status_code == 401
        good = requests.get(base + "/backup?secrets=1", headers=headers, timeout=5)
        assert good.status_code == 200 and good.json()["encrypted"]
        assert API not in good.text
        before = svc.store.settings.get("_api_key")
        wrong = make_backup({"_api_key": "replacement"}, include_secrets=True,
                            cipher=state_crypto.StateCipher(bytes(32)))
        result = requests.post(base + "/restore", json=wrong, headers=headers, timeout=5)
        assert result.status_code == 400
        assert svc.store.settings.get("_api_key") == before
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


def test_requires_platform_with_private_key_permissions(tmp_path, monkeypatch):
    """A platform without safe dir-fd key access cannot write a new key."""
    monkeypatch.setattr(state_crypto.os, "supports_dir_fd", set())
    with pytest.raises(state_crypto.StateCryptoError, match="requires POSIX ownership"):
        state_crypto.create_key(tmp_path / "keys")
    assert not (tmp_path / "keys").exists()


def test_cloud_settings_export_stays_limited_and_never_touches_keys(protected, tmp_path, monkeypatch):
    """Exercise the actual scheduled export with a local fake upload transport."""
    from romarr.cloud_jobs import CloudJobs

    path, keys, env = protected
    store = Store(path, env=env)
    store.restore_settings(OLD["settings"])
    uploaded = []

    def upload(file, destination):
        """Capture the entire payload that would leave the service."""
        uploaded.append((file.read_text(), destination))

    cloud = SimpleNamespace(
        data_dir=tmp_path,
        native_client=lambda _: SimpleNamespace(upload=upload),
    )
    jobs = CloudJobs(cloud, SimpleNamespace(store=store))
    monkeypatch.setattr(jobs, "_prune", lambda *_: 0)
    jobs._settings_backup({"remote_path": "test"}, {"engine": "native"}, {})
    body, destination = uploaded[0]
    assert destination.startswith("test/romarr-settings-")
    assert API not in body and NESTED not in body and str(keys) not in body
    assert json.loads(body)["settings"]["max_queue"] == 801
    assert not json.loads(body)["contains_encryption_key"]


def test_migration_refuses_links_that_could_leave_another_plaintext_name(protected):
    """A linked data file is never silently replaced or adopted for migration."""
    path, _, env = protected
    original = path.with_name("other.json")
    plaintext = json.dumps(OLD)
    original.write_text(plaintext)
    migrate = {**env, "ROMARR_MIGRATE_PLAINTEXT_STATE": "1"}
    path.symlink_to(original)
    with pytest.raises(StateUnreadable, match="not a symlink"):
        Store(path, env=migrate)
    assert path.is_symlink() and original.read_text() == plaintext
    path.unlink()
    os.link(original, path)
    with pytest.raises(StateUnreadable, match="no hardlinks"):
        Store(path, env=migrate)
    assert path.read_text() == original.read_text() == plaintext
