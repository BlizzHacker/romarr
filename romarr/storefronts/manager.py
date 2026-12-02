"""Unified storefront manager coordinating GOG, Epic, Steam, Battle.net, Amazon, EA, and Ubisoft."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .base import StorefrontProvider
from .providers import BattleNetProvider, EpicProvider, GogProvider, LocalLauncherProvider, SteamProvider
from .vault import CredentialVault


class StorefrontManager:
    """Single facade for authenticating, listing, installing, and launching PC storefront games."""

    def __init__(self, data_dir: Path, session: Any = None):
        self.data_dir = Path(data_dir)
        self.vault = CredentialVault(self.data_dir)
        self.providers: dict[str, StorefrontProvider] = {
            "gog": GogProvider(self.data_dir, self.vault, session=session),
            "epic": EpicProvider(self.data_dir, self.vault, session=session),
            "steam": SteamProvider(self.data_dir, self.vault, session=session),
            "battlenet": BattleNetProvider(self.data_dir, self.vault, session=session),
            "ea": LocalLauncherProvider("ea", "EA App", "origin2://game/launch?offerIds=", self.data_dir, self.vault, session=session),
            "ubisoft": LocalLauncherProvider("ubisoft", "Ubisoft Connect", "uplay://launch/", self.data_dir, self.vault, session=session),
            "amazon": LocalLauncherProvider("amazon", "Amazon Games", "", self.data_dir, self.vault, session=session),
        }

    def provider(self, store_id: str) -> StorefrontProvider:
        key = str(store_id or "").strip().lower()
        if key not in self.providers:
            raise ValueError(f"Unknown storefront: {store_id}")
        return self.providers[key]

    def overview(self) -> dict[str, Any]:
        items = [p.status() for p in self.providers.values()]
        return {
            "total_storefronts": len(items),
            "connected": sum(1 for i in items if i.get("authenticated")),
            "storefronts": items,
        }

    def auth_url(self, store_id: str) -> dict[str, Any]:
        return self.provider(store_id).auth_url()

    def authenticate(self, store_id: str, credentials: dict[str, Any]) -> dict[str, Any]:
        return self.provider(store_id).authenticate(credentials)

    def logout(self, store_id: str) -> dict[str, Any]:
        return self.provider(store_id).logout()

    def list_games(self, store_id: str | None = None) -> dict[str, Any]:
        selected = [self.provider(store_id)] if store_id else list(self.providers.values())
        rows = []
        for prov in selected:
            for g in prov.list_owned():
                rows.append(g.to_dict())
        return {
            "store": store_id or "all",
            "total": len(rows),
            "installed": sum(1 for r in rows if r["installed"]),
            "games": rows,
        }

    def install_game(
        self, store_id: str, app_id: str, install_dir: str | Path | None = None, *, dry_run: bool = False
    ) -> dict[str, Any]:
        target = Path(install_dir) if install_dir else None
        return self.provider(store_id).install_game(app_id, target, dry_run=dry_run)

    def uninstall_game(self, store_id: str, app_id: str, *, dry_run: bool = False) -> dict[str, Any]:
        return self.provider(store_id).uninstall_game(app_id, dry_run=dry_run)

    def launch_game(
        self, store_id: str, app_id: str, *, wine_prefix: str | Path | None = None, dry_run: bool = False
    ) -> dict[str, Any]:
        prefix = Path(wine_prefix) if wine_prefix else None
        return self.provider(store_id).launch_game(app_id, wine_prefix=prefix, dry_run=dry_run)
