"""Fail-closed opt-in guards, runnable without the optional crypto package."""
from __future__ import annotations

import builtins
import os
from pathlib import Path

import pytest

from romarr import state_crypto
from romarr.store import StateUnreadable, Store


def unexpected(*args, **kwargs):
    raise AssertionError("Unsupported or unavailable encryption must not touch the backend")


def test_unsupported_platform_rejects_before_path_resolution(tmp_path, monkeypatch):
    state = tmp_path / "fixture.json"
    keys = tmp_path / "fixture-keys"
    # On Windows test the real platform guard. On POSIX use a platform
    # capability stub rather than modifying os.name, which also affects pathlib.
    if os.name == "posix":
        monkeypatch.setattr(state_crypto.os, "supports_dir_fd", frozenset())
    with monkeypatch.context() as guard:
        guard.setattr(Path, "resolve", unexpected)
        guard.setattr(Path, "mkdir", unexpected)
        guard.setattr(state_crypto, "_load_key", unexpected)
        guard.setattr(state_crypto, "_require_aead", unexpected)
        guard.setattr("romarr.state_db.from_env", unexpected)
        with pytest.raises(StateUnreadable, match="requires POSIX ownership"):
            Store(state, env={"ROMARR_ENCRYPT_STATE": "1", "ROMARR_KEYS_DIR": str(keys)})
        with pytest.raises(state_crypto.StateCryptoError, match="requires POSIX ownership"):
            state_crypto.create_key(keys)
    assert not state.exists()
    assert not keys.exists()


def test_disabled_state_encryption_does_not_require_optional_dependency(tmp_path, monkeypatch):
    monkeypatch.setattr(state_crypto, "_require_aead", unexpected)
    monkeypatch.setattr(state_crypto, "_require_private_key_fs", unexpected)
    monkeypatch.setattr(state_crypto, "_load_key", unexpected)
    store = Store(tmp_path / "fixture.json", database=None, env={"ROMARR_ENCRYPT_STATE": "0"})
    assert store.state_crypto is None
    with pytest.raises(StateUnreadable, match="requires ROMARR_ENCRYPT_STATE"):
        Store(tmp_path / "fixture.json", database=None, env={"ROMARR_MIGRATE_PLAINTEXT_STATE": "1"})


@pytest.mark.skipif(os.name != "posix" or os.open not in os.supports_dir_fd
                    or not all(hasattr(os, flag) for flag in ("O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK")),
                    reason="The dependency failure can only be reached on a supported host.")
def test_missing_optional_dependency_refuses_before_path_key_or_backend_access(tmp_path, monkeypatch):
    state = tmp_path / "fixture.json"
    original = b'{"settings": {"_api_key": "disposable-fixture-not-a-secret"}}'
    state.write_bytes(original)
    keys = tmp_path / "fixture-keys"
    keys.mkdir(mode=0o700)
    key = keys / state_crypto.KEY_FILE
    old_key = b"k" * state_crypto.KEY_BYTES
    key.write_bytes(old_key)
    prospective = tmp_path / "not-created"
    before_import = builtins.__import__

    def import_without_optional_package(name, *args, **kwargs):
        if name == "cryptography" or name.startswith("cryptography."):
            raise ImportError("optional package unavailable in fixture")
        return before_import(name, *args, **kwargs)

    with monkeypatch.context() as guard:
        guard.setattr(builtins, "__import__", import_without_optional_package)
        guard.setattr(Path, "resolve", unexpected)
        guard.setattr(Path, "mkdir", unexpected)
        guard.setattr(state_crypto, "_load_key", unexpected)
        guard.setattr("romarr.state_db.from_env", unexpected)
        with pytest.raises(StateUnreadable, match="optional cryptography package"):
            Store(state, env={"ROMARR_ENCRYPT_STATE": "1",
                              "ROMARR_MIGRATE_PLAINTEXT_STATE": "1", "ROMARR_KEYS_DIR": str(keys)})
        with pytest.raises(state_crypto.StateCryptoError, match="optional cryptography package"):
            state_crypto.create_key(prospective)
    assert not prospective.exists()
    assert state.read_bytes() == original
    assert key.read_bytes() == old_key
