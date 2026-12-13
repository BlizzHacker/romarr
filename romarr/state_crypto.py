"""Opt-in encryption for versioned ROMarr state and credential backups."""

from __future__ import annotations

import base64
import os
from pathlib import Path
import secrets
import stat

ENABLE_ENV = "ROMARR_ENCRYPT_STATE"
MIGRATE_ENV = "ROMARR_MIGRATE_PLAINTEXT_STATE"
KEYS_ENV = "ROMARR_KEYS_DIR"
KEY_FILE = "romarr-state-v1.key"
STATE_MARKER = "romarr-state-v1"
BACKUP_MARKER = "romarr-backup-v1"
KEY_BYTES = 32
NONCE_BYTES = 12


class StateCryptoError(ValueError):
    """An encryption prerequisite or authentication failed."""


def _flag(env, name: str) -> bool:
    """Parse an opt-in flag without silently accepting a typo."""
    value = env.get(name, "").strip().lower()
    if value in ("1", "yes", "true", "on"):
        return True
    if value in ("", "0", "no", "false", "off"):
        return False
    raise StateCryptoError(f"{name} must be 0 or 1.")


def _require_private_key_fs() -> None:
    """Reject unsupported platforms before inspecting state or key paths."""
    if (os.name != "posix" or os.open not in os.supports_dir_fd
            or not all(hasattr(os, flag) for flag in ("O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK"))):
        raise StateCryptoError("Encrypted state currently requires POSIX ownership and permissions.")


def _require_aead():
    """Load the optional implementation before inspecting or creating key paths."""
    try:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        raise StateCryptoError("Encrypted state needs the optional cryptography package.") from None
    return AESGCM, InvalidTag


def _open_key_directory(path: Path) -> int:
    """Open a private directory without following a link at the final component."""
    _require_private_key_fs()
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise StateCryptoError("Cannot open the state key directory. Restore the original key.") from None
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise StateCryptoError("The state key directory must be owned by ROMarr and private (0700).")
    except Exception:
        os.close(fd)
        raise
    return fd


def create_key(path: Path) -> None:
    """Create a one-time random 256-bit key, never touching an existing key."""
    _require_private_key_fs()
    _require_aead()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = _open_key_directory(path)
    try:
        fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=folder)
        with os.fdopen(fd, "wb") as out:
            out.write(secrets.token_bytes(KEY_BYTES))
            out.flush()
            os.fsync(out.fileno())
        os.fsync(folder)
    finally:
        os.close(folder)


def _load_key(path: Path) -> bytes:
    """Read the original, private regular key file without printing its path or data."""
    folder = _open_key_directory(path)
    try:
        # NONBLOCK also prevents a substituted FIFO from stopping startup.
        fd = os.open(KEY_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) & 0o077):
                raise StateCryptoError("The state key must be an owner-only file (0600 or 0400).")
            key = source.read(KEY_BYTES + 1)
    except OSError:
        raise StateCryptoError("Cannot read the state key. Restore the original key; do not generate a replacement.") from None
    finally:
        os.close(folder)
    if len(key) != KEY_BYTES:
        raise StateCryptoError("The state key is invalid. Restore the original key.")
    return key


class StateCipher:
    """AES-256-GCM with independent authenticated state and backup formats."""

    def __init__(self, key: bytes, *, _aead=None):
        aes_gcm, self._invalid_tag = _require_aead() if _aead is None else _aead
        if len(key) != KEY_BYTES:
            raise StateCryptoError("The state key must be 32 bytes.")
        self._cipher = aes_gcm(key)

    def seal(self, text: str, marker: str = STATE_MARKER) -> list[str]:
        """A versioned, authenticated envelope; each write gets a fresh nonce."""
        nonce = secrets.token_bytes(NONCE_BYTES)
        ciphertext = self._cipher.encrypt(nonce, text.encode(), marker.encode("ascii"))
        return [marker, base64.b64encode(nonce).decode("ascii"),
                base64.b64encode(ciphertext).decode("ascii")]

    def open(self, envelope, marker: str = STATE_MARKER) -> str:
        """Authenticate before exposing any plaintext; never interpret a failure as defaults."""
        try:
            if (not isinstance(envelope, list) or len(envelope) != 3
                    or envelope[0] != marker or not all(isinstance(x, str) for x in envelope)):
                raise ValueError("unknown envelope")
            nonce = base64.b64decode(envelope[1], validate=True)
            ciphertext = base64.b64decode(envelope[2], validate=True)
            if len(nonce) != NONCE_BYTES:
                raise ValueError("invalid nonce size")
            return self._cipher.decrypt(nonce, ciphertext, marker.encode("ascii")).decode()
        except (self._invalid_tag, ValueError):
            raise StateCryptoError("Cannot authenticate encrypted ROMarr data. Restore the original key and intact backup.") from None


def from_env(env, state_path: Path) -> tuple[StateCipher | None, bool]:
    """Use the service's environment, not global process overrides."""
    enabled = _flag(env, ENABLE_ENV)
    migrate = _flag(env, MIGRATE_ENV)
    if migrate and not enabled:
        raise StateCryptoError(f"{MIGRATE_ENV} requires {ENABLE_ENV}=1.")
    if not enabled:
        return None, False
    _require_private_key_fs()
    aead = _require_aead()
    directory = Path(env.get(KEYS_ENV) or state_path.parent / "keys")
    if (directory / KEY_FILE).resolve() == state_path.resolve():
        raise StateCryptoError("The state document and encryption key must be separate files.")
    return StateCipher(_load_key(directory), _aead=aead), migrate


def main() -> int:
    """Safely provision a key as the service user before turning on encryption."""
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--create-key", metavar="PRIVATE_DIR", type=Path, required=True)
    args = parser.parse_args()
    try:
        create_key(args.create_key)
    except FileExistsError:
        parser.exit(1, "State key already exists; it was not changed.\n")
    except StateCryptoError as err:
        parser.exit(1, f"{err}\n")
    except OSError:
        parser.exit(1, "Cannot create the state key in the chosen directory. Check its ownership and permissions.\n")
    print("Created the private key. Keep a separate secure copy; ROMarr cannot recover a lost key.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
