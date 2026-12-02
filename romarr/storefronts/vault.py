"""Local encrypted/restricted credential vault for storefront OAuth and API tokens."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


class CredentialVault:
    """Store storefront credentials separately from romarr.json with strict file permissions."""

    def __init__(self, data_dir: Path):
        self.root = Path(data_dir) / "storefronts"
        self.path = self.root / "vault.json"

    def _read_all(self) -> dict[str, dict[str, Any]]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_all(self, data: dict[str, dict[str, Any]]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".vault-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(data, handle, indent=2)
                handle.write("\n")
            if os.name != "nt":
                os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def get(self, store_id: str) -> dict[str, Any] | None:
        record = self._read_all().get(store_id)
        return dict(record) if isinstance(record, dict) else None

    def set(self, store_id: str, payload: dict[str, Any]) -> None:
        if not store_id or not isinstance(payload, dict):
            raise ValueError("Invalid storefront credential payload")
        current = self._read_all()
        updated = {**current, store_id: dict(payload)}
        self._write_all(updated)

    def delete(self, store_id: str) -> None:
        current = self._read_all()
        if store_id in current:
            updated = {k: v for k, v in current.items() if k != store_id}
            self._write_all(updated)

    def has(self, store_id: str) -> bool:
        return self.get(store_id) is not None
