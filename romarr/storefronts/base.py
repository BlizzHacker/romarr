"""Core storefront data models and provider contract."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class StoreGame:
    """Immutable representation of an owned or installed PC storefront game."""

    store: str
    app_id: str
    title: str
    installed: bool = False
    install_path: str = ""
    platform: str = "pc"
    version: str = ""
    can_install: bool = True
    can_launch: bool = True
    size_bytes: int = 0
    launch_target: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class StorefrontProvider:
    """Base contract implemented by every PC storefront integration."""

    store_id: str = ""
    display_name: str = ""
    auth_kind: str = "oauth_code"

    def __init__(self, data_dir: Path, vault: Any, session: Any = None):
        self.data_dir = Path(data_dir)
        self.vault = vault
        self.http = session

    def status(self) -> dict[str, Any]:
        raise NotImplementedError

    def auth_url(self) -> dict[str, Any]:
        return {"store": self.store_id, "auth_kind": self.auth_kind, "url": "", "instructions": ""}

    def authenticate(self, credentials: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def logout(self) -> dict[str, Any]:
        self.vault.delete(self.store_id)
        return {"ok": True, "store": self.store_id, "authenticated": False}

    def list_owned(self) -> list[StoreGame]:
        raise NotImplementedError

    def install_game(
        self, app_id: str, install_dir: Path | None = None, *, dry_run: bool = False
    ) -> dict[str, Any]:
        raise NotImplementedError

    def uninstall_game(self, app_id: str, *, dry_run: bool = False) -> dict[str, Any]:
        raise NotImplementedError

    def launch_game(
        self, app_id: str, *, wine_prefix: Path | None = None, dry_run: bool = False
    ) -> dict[str, Any]:
        raise NotImplementedError
