"""Concrete storefront providers for GOG, Epic Games, Steam, Battle.net, Amazon, EA, Ubisoft, and itch.io."""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import requests

from .. import launchers
from .base import StoreGame, StorefrontProvider
from .cli_tools import ensure_cli, find_cli

IS_WINDOWS = platform.system().lower() == "windows"
APP_ID_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")

GOG_CLIENT_ID = "46899977096215655"
GOG_CLIENT_SECRET = "9d85c43b1482497dbbce61f6e4aa173a433796eeae2ca8c5f6129f2dc4de46d9"
GOG_AUTH_URL = (
    "https://auth.gog.com/auth?client_id=46899977096215655"
    "&redirect_uri=https%3A%2F%2Fembed.gog.com%2Fon_login_success%3Forigin%3Dclient"
    "&response_type=code&layout=client2"
)
EPIC_AUTH_URL = "https://legendary.gl/epiclogin"

# Known Battle.net product codes for one-click install/launch via Battle.net Agent.
BATTLENET_CATALOG: dict[str, dict[str, str]] = {
    "wow": {"title": "World of Warcraft", "code": "WoW", "protocol": "battlenet://WoW"},
    "wow_classic": {"title": "World of Warcraft Classic", "code": "WoWC", "protocol": "battlenet://WoWC"},
    "d4": {"title": "Diablo IV", "code": "Fen", "protocol": "battlenet://Fen"},
    "d2r": {"title": "Diablo II: Resurrected", "code": "OSI", "protocol": "battlenet://OSI"},
    "d3": {"title": "Diablo III", "code": "D3", "protocol": "battlenet://D3"},
    "di": {"title": "Diablo Immortal", "code": "ANBS", "protocol": "battlenet://ANBS"},
    "ow2": {"title": "Overwatch 2", "code": "Pro", "protocol": "battlenet://Pro"},
    "hs": {"title": "Hearthstone", "code": "WTCG", "protocol": "battlenet://WTCG"},
    "sc2": {"title": "StarCraft II", "code": "S2", "protocol": "battlenet://S2"},
    "scr": {"title": "StarCraft: Remastered", "code": "S1", "protocol": "battlenet://S1"},
    "w3": {"title": "Warcraft III: Reforged", "code": "W3", "protocol": "battlenet://W3"},
    "hots": {"title": "Heroes of the Storm", "code": "Hero", "protocol": "battlenet://Hero"},
    "cod": {"title": "Call of Duty", "code": "AUKS", "protocol": "battlenet://AUKS"},
}


def _validate_app_id(app_id: str) -> str:
    clean = str(app_id or "").strip()
    if not clean or not APP_ID_RE.fullmatch(clean):
        raise ValueError(f"Invalid game identifier: {app_id!r}")
    return clean


def _open_uri(uri: str, *, dry_run: bool = False) -> dict[str, Any]:
    if dry_run:
        return {"ok": True, "launched": False, "dry_run": True, "uri": uri}
    if IS_WINDOWS and hasattr(os, "startfile"):
        os.startfile(uri)  # type: ignore[attr-defined]
        return {"ok": True, "launched": True, "uri": uri}
    opener = shutil.which("open") if platform.system().lower() == "darwin" else shutil.which("xdg-open")
    if not opener:
        raise RuntimeError(f"Cannot open URI {uri} on this host without xdg-open/open")
    subprocess.Popen([opener, uri], shell=False)
    return {"ok": True, "launched": True, "uri": uri}


def _default_install_dir(data_dir: Path, store_id: str) -> Path:
    target = Path(data_dir) / "games" / store_id
    target.mkdir(parents=True, exist_ok=True)
    return target


class EpicProvider(StorefrontProvider):
    """Epic Games Store integration powered by Legendary CLI + local Epic manifest scanning."""

    store_id = "epic"
    display_name = "Epic Games"
    auth_kind = "oauth_code"

    def _local_games(self) -> list[StoreGame]:
        locs = launchers.default_locations().get("epic") or []
        found: list[StoreGame] = []
        for path in locs:
            if path.exists():
                for g in launchers.epic_games(path):
                    found.append(
                        StoreGame(
                            store="epic",
                            app_id=g.store_id or re.sub(r"[^a-zA-Z0-9_-]+", "_", g.name.lower()),
                            title=g.name,
                            installed=True,
                            install_path=g.path,
                            launch_target=f"com.epicgames.launcher://apps/{g.store_id}?action=launch&silent=true" if g.store_id else "",
                        )
                    )
        return found

    def status(self) -> dict[str, Any]:
        cli = find_cli("legendary", self.data_dir)
        cred = self.vault.get(self.store_id)
        local = self._local_games()
        return {
            "store": self.store_id,
            "name": self.display_name,
            "auth_kind": self.auth_kind,
            "authenticated": bool(cred and cred.get("authenticated")),
            "account": (cred or {}).get("account", ""),
            "cli_tool": "legendary",
            "cli_installed": cli is not None,
            "cli_path": str(cli) if cli else "",
            "local_installed_count": len(local),
            "supports_install": True,
            "supports_linux_wine": True,
        }

    def auth_url(self) -> dict[str, Any]:
        return {
            "store": self.store_id,
            "auth_kind": self.auth_kind,
            "url": EPIC_AUTH_URL,
            "instructions": (
                "1. Open the Epic login link and sign in to your Epic Games account.\n"
                "2. Copy the 'authorizationCode' value from the JSON response shown in your browser.\n"
                "3. Paste that authorizationCode into ROMarr to connect your Epic library."
            ),
        }

    def _legendary_env(self) -> dict[str, str]:
        cfg = self.data_dir / "storefronts" / "legendary"
        cfg.mkdir(parents=True, exist_ok=True)
        return {**os.environ, "LEGENDARY_CONFIG_PATH": str(cfg)}

    def authenticate(self, credentials: dict[str, Any]) -> dict[str, Any]:
        code = str(credentials.get("code") or credentials.get("authorizationCode") or "").strip()
        if not code:
            raise ValueError("Epic authorizationCode is required")
        cli_info = ensure_cli("legendary", self.data_dir)
        cli = cli_info["binary"]
        env = self._legendary_env()
        proc = subprocess.run(
            [cli, "auth", "--code", code],
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
            shell=False,
        )
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        user_file = Path(env["LEGENDARY_CONFIG_PATH"]) / "user.json"
        if proc.returncode != 0 or ("error" in combined.lower() and not user_file.is_file()):
            raise ValueError(f"Epic authentication failed: {combined.strip()[:300]}")
        account = ""
        for line in combined.splitlines():
            if "logged in as" in line.lower():
                account = line.split("as", 1)[-1].strip().strip('." ')
                break
        self.vault.set(self.store_id, {"authenticated": True, "account": account or "Epic User"})
        return {"ok": True, "store": self.store_id, "authenticated": True, "account": account or "Epic User"}

    def list_owned(self) -> list[StoreGame]:
        games: dict[str, StoreGame] = {g.app_id: g for g in self._local_games()}
        cli = find_cli("legendary", self.data_dir)
        cred = self.vault.get(self.store_id)
        if cli and cred and cred.get("authenticated"):
            proc = subprocess.run(
                [str(cli), "list", "--json"],
                capture_output=True, text=True, timeout=60, env=self._legendary_env(), shell=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                try:
                    rows = json.loads(proc.stdout)
                    for row in rows:
                        aid = str(row.get("app_name") or "").strip()
                        title = str(row.get("app_title") or aid).strip()
                        if not aid:
                            continue
                        prev = games.get(aid)
                        games[aid] = StoreGame(
                            store="epic",
                            app_id=aid,
                            title=title,
                            installed=prev.installed if prev else False,
                            install_path=prev.install_path if prev else "",
                            version=str(row.get("asset_infos", {}).get("Windows", {}).get("build_version", "")),
                        )
                except ValueError:
                    pass
        return sorted(games.values(), key=lambda g: (not g.installed, g.title.lower()))

    def install_game(
        self, app_id: str, install_dir: Path | None = None, *, dry_run: bool = False
    ) -> dict[str, Any]:
        aid = _validate_app_id(app_id)
        target = Path(install_dir) if install_dir else _default_install_dir(self.data_dir, "epic")
        cli = find_cli("legendary", self.data_dir)
        if not cli and not dry_run:
            cli = Path(ensure_cli("legendary", self.data_dir)["binary"])
        cmd = [str(cli or "legendary"), "install", aid, "--base-path", str(target), "-y"]
        if dry_run:
            return {"ok": True, "dry_run": True, "store": "epic", "app_id": aid, "command": cmd}
        proc = subprocess.Popen(cmd, shell=False)
        return {"ok": True, "started": True, "pid": proc.pid, "store": "epic", "app_id": aid, "install_dir": str(target), "command": cmd}

    def uninstall_game(self, app_id: str, *, dry_run: bool = False) -> dict[str, Any]:
        aid = _validate_app_id(app_id)
        cli = find_cli("legendary", self.data_dir)
        cmd = [str(cli or "legendary"), "uninstall", aid, "-y"]
        if dry_run:
            return {"ok": True, "dry_run": True, "store": "epic", "app_id": aid, "command": cmd}
        if not cli:
            raise RuntimeError("legendary CLI is not installed")
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, shell=False)
        return {"ok": proc.returncode == 0, "store": "epic", "app_id": aid, "output": proc.stdout[-500:]}

    def launch_game(
        self, app_id: str, *, wine_prefix: Path | None = None, dry_run: bool = False
    ) -> dict[str, Any]:
        aid = _validate_app_id(app_id)
        cli = find_cli("legendary", self.data_dir)
        if cli:
            cmd = [str(cli), "launch", aid]
            if not IS_WINDOWS and wine_prefix:
                cmd.extend(["--wine-prefix", str(wine_prefix)])
            if dry_run:
                return {"ok": True, "launched": False, "dry_run": True, "store": "epic", "command": cmd}
            proc = subprocess.Popen(cmd, shell=False)
            return {"ok": True, "launched": True, "pid": proc.pid, "store": "epic", "command": cmd}
        return _open_uri(f"com.epicgames.launcher://apps/{aid}?action=launch&silent=true", dry_run=dry_run)


class GogProvider(StorefrontProvider):
    """GOG integration powered by gogdl CLI + GOG OAuth + local GOG Galaxy DB scanning."""

    store_id = "gog"
    display_name = "GOG"
    auth_kind = "oauth_code"

    def _auth_config_path(self) -> Path:
        p = self.data_dir / "storefronts" / "gog-auth.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def _local_games(self) -> list[StoreGame]:
        locs = launchers.default_locations().get("gog") or []
        found: list[StoreGame] = []
        for path in locs:
            if path.exists():
                for g in launchers.gog_galaxy_games(path):
                    found.append(
                        StoreGame(
                            store="gog",
                            app_id=g.store_id or re.sub(r"[^a-zA-Z0-9_-]+", "_", g.name.lower()),
                            title=g.name,
                            installed=True,
                            install_path=g.path,
                        )
                    )
        return found

    def status(self) -> dict[str, Any]:
        cli = find_cli("gogdl", self.data_dir)
        cred = self.vault.get(self.store_id)
        local = self._local_games()
        return {
            "store": self.store_id,
            "name": self.display_name,
            "auth_kind": self.auth_kind,
            "authenticated": bool(cred and cred.get("authenticated")),
            "account": (cred or {}).get("account", ""),
            "cli_tool": "gogdl",
            "cli_installed": cli is not None,
            "cli_path": str(cli) if cli else "",
            "local_installed_count": len(local),
            "supports_install": True,
            "supports_linux_wine": True,
        }

    def auth_url(self) -> dict[str, Any]:
        return {
            "store": self.store_id,
            "auth_kind": self.auth_kind,
            "url": GOG_AUTH_URL,
            "instructions": (
                "1. Open the GOG login link and sign in to your GOG account.\n"
                "2. After login, your browser redirects to a blank page whose URL contains '?code=...'.\n"
                "3. Copy the full redirect URL (or just the 'code' value) and paste it into ROMarr."
            ),
        }

    def authenticate(self, credentials: dict[str, Any]) -> dict[str, Any]:
        raw = str(credentials.get("code") or credentials.get("url") or "").strip()
        if "code=" in raw:
            raw = raw.split("code=", 1)[1].split("&", 1)[0].strip()
        if not raw:
            raise ValueError("GOG authorization code (or redirect URL) is required")
        http = self.http or requests.Session()
        resp = http.get(
            "https://auth.gog.com/token",
            params={
                "client_id": GOG_CLIENT_ID,
                "client_secret": GOG_CLIENT_SECRET,
                "grant_type": "authorization_code",
                "code": raw,
                "redirect_uri": "https://embed.gog.com/on_login_success?origin=client",
            },
            timeout=15,
        )
        if not resp.ok:
            raise ValueError(f"GOG authentication failed: {resp.text[:300]}")
        token_payload = dict(resp.json())
        token_payload.setdefault("loginTime", __import__("time").time())
        auth_file = self._auth_config_path()
        auth_file.write_text(json.dumps({GOG_CLIENT_ID: token_payload}, indent=2), encoding="utf-8")
        self.vault.set(self.store_id, {"authenticated": True, "auth_file": str(auth_file), "account": "GOG Account"})
        return {"ok": True, "store": self.store_id, "authenticated": True, "account": "GOG Account"}

    def list_owned(self) -> list[StoreGame]:
        games: dict[str, StoreGame] = {g.app_id: g for g in self._local_games()}
        cred = self.vault.get(self.store_id)
        auth_file = Path(cred["auth_file"]) if cred and cred.get("auth_file") else self._auth_config_path()
        if cred and cred.get("authenticated") and auth_file.is_file():
            try:
                auth_data = json.loads(auth_file.read_text(encoding="utf-8"))
                token = (auth_data.get(GOG_CLIENT_ID) or auth_data).get("access_token", "")
                if token:
                    http = self.http or requests.Session()
                    hdrs = {"Authorization": f"Bearer {token}"}
                    page = 1
                    total_pages = 1
                    while page <= total_pages and page <= 20:
                        resp = http.get(
                            "https://embed.gog.com/account/getFilteredProducts",
                            params={"mediaType": 1, "page": page},
                            headers=hdrs,
                            timeout=15,
                        )
                        if not resp.ok:
                            break
                        payload = resp.json()
                        total_pages = int(payload.get("totalPages") or 1)
                        for prod in payload.get("products", []):
                            aid = str(prod.get("id") or "")
                            title = str(prod.get("title") or f"GOG Game #{aid}")
                            if aid and aid not in games:
                                games[aid] = StoreGame(store="gog", app_id=aid, title=title, installed=False)
                        page += 1
                    if not games:
                        resp = http.get("https://embed.gog.com/user/data/games", headers=hdrs, timeout=15)
                        if resp.ok:
                            for gid in resp.json().get("owned", []):
                                aid = str(gid)
                                if aid not in games:
                                    games[aid] = StoreGame(store="gog", app_id=aid, title=f"GOG Game #{aid}", installed=False)
            except Exception:
                pass
        return sorted(games.values(), key=lambda g: (not g.installed, g.title.lower()))

    def install_game(
        self, app_id: str, install_dir: Path | None = None, *, dry_run: bool = False
    ) -> dict[str, Any]:
        aid = _validate_app_id(app_id)
        target = Path(install_dir) if install_dir else _default_install_dir(self.data_dir, "gog")
        cli = find_cli("gogdl", self.data_dir)
        if not cli and not dry_run:
            cli = Path(ensure_cli("gogdl", self.data_dir)["binary"])
        plat = "windows" if IS_WINDOWS else "linux"
        cmd = [
            str(cli or "gogdl"),
            "--auth-config-path",
            str(self._auth_config_path()),
            "download",
            aid,
            "--path",
            str(target),
            "--platform",
            plat,
        ]
        if dry_run:
            return {"ok": True, "dry_run": True, "store": "gog", "app_id": aid, "command": cmd}
        proc = subprocess.Popen(cmd, shell=False)
        return {"ok": True, "started": True, "pid": proc.pid, "store": "gog", "app_id": aid, "install_dir": str(target), "command": cmd}

    def uninstall_game(self, app_id: str, *, dry_run: bool = False) -> dict[str, Any]:
        aid = _validate_app_id(app_id)
        target = _default_install_dir(self.data_dir, "gog") / aid
        if dry_run:
            return {"ok": True, "dry_run": True, "store": "gog", "app_id": aid, "path": str(target)}
        if target.is_dir():
            shutil.rmtree(target)
        return {"ok": True, "store": "gog", "app_id": aid}

    def launch_game(
        self, app_id: str, *, wine_prefix: Path | None = None, dry_run: bool = False
    ) -> dict[str, Any]:
        aid = _validate_app_id(app_id)
        cli = find_cli("gogdl", self.data_dir)
        game_dir = _default_install_dir(self.data_dir, "gog") / aid
        cmd = [str(cli or "gogdl"), "launch", str(game_dir), aid, "--os", "windows" if IS_WINDOWS else "linux"]
        if not IS_WINDOWS and wine_prefix:
            cmd.extend(["--wine-prefix", str(wine_prefix)])
        if dry_run:
            return {"ok": True, "launched": False, "dry_run": True, "store": "gog", "command": cmd}
        if not cli:
            raise RuntimeError("gogdl CLI is not installed")
        proc = subprocess.Popen(cmd, shell=False)
        return {"ok": True, "launched": True, "pid": proc.pid, "store": "gog", "command": cmd}


class SteamProvider(StorefrontProvider):
    """Steam integration using local steamapps scanning, Steam Web API, and steam:// protocol."""

    store_id = "steam"
    display_name = "Steam"
    auth_kind = "api_key"

    def _local_games(self) -> list[StoreGame]:
        locs = launchers.default_locations().get("steam") or []
        found: list[StoreGame] = []
        for path in locs:
            if path.exists():
                for g in launchers.steam_games(path):
                    aid = g.store_id or re.sub(r"[^0-9]", "", g.name) or "0"
                    found.append(
                        StoreGame(
                            store="steam",
                            app_id=aid,
                            title=g.name,
                            installed=True,
                            install_path=g.path,
                            launch_target=f"steam://rungameid/{aid}",
                        )
                    )
        return found

    def status(self) -> dict[str, Any]:
        cred = self.vault.get(self.store_id)
        local = self._local_games()
        return {
            "store": self.store_id,
            "name": self.display_name,
            "auth_kind": self.auth_kind,
            "authenticated": bool(cred and cred.get("steam_id")),
            "account": (cred or {}).get("steam_id", ""),
            "local_installed_count": len(local),
            "supports_install": True,
            "supports_linux_wine": True,
        }

    def auth_url(self) -> dict[str, Any]:
        return {
            "store": self.store_id,
            "auth_kind": self.auth_kind,
            "url": "https://steamcommunity.com/dev/apikey",
            "instructions": (
                "1. Enter your 17-digit SteamID64 and Steam Web API key to list your full owned Steam library.\n"
                "2. Locally installed Steam games are already detected automatically with zero login required."
            ),
        }

    def authenticate(self, credentials: dict[str, Any]) -> dict[str, Any]:
        steam_id = str(credentials.get("steam_id") or "").strip()
        api_key = str(credentials.get("api_key") or "").strip()
        if not re.fullmatch(r"\d{17}", steam_id):
            raise ValueError("Valid 17-digit SteamID64 is required")
        if not api_key:
            raise ValueError("Steam Web API key is required")
        self.vault.set(self.store_id, {"steam_id": steam_id, "api_key": api_key, "authenticated": True})
        return {"ok": True, "store": self.store_id, "authenticated": True, "account": steam_id}

    def list_owned(self) -> list[StoreGame]:
        games: dict[str, StoreGame] = {g.app_id: g for g in self._local_games()}
        cred = self.vault.get(self.store_id)
        if cred and cred.get("steam_id") and cred.get("api_key"):
            try:
                http = self.http or requests.Session()
                resp = http.get(
                    "https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/",
                    params={
                        "key": cred["api_key"],
                        "steamid": cred["steam_id"],
                        "include_appinfo": 1,
                        "include_played_free_games": 1,
                    },
                    timeout=15,
                )
                if resp.ok:
                    for row in resp.json().get("response", {}).get("games", []):
                        aid = str(row.get("appid") or "")
                        if aid and aid not in games:
                            games[aid] = StoreGame(
                                store="steam",
                                app_id=aid,
                                title=str(row.get("name") or f"Steam App {aid}"),
                                installed=False,
                                launch_target=f"steam://rungameid/{aid}",
                            )
            except Exception:
                pass
        return sorted(games.values(), key=lambda g: (not g.installed, g.title.lower()))

    def install_game(
        self, app_id: str, install_dir: Path | None = None, *, dry_run: bool = False
    ) -> dict[str, Any]:
        aid = _validate_app_id(app_id)
        if not aid.isdigit():
            raise ValueError("Steam app_id must be numeric")
        return {**_open_uri(f"steam://install/{aid}", dry_run=dry_run), "store": "steam", "app_id": aid}

    def uninstall_game(self, app_id: str, *, dry_run: bool = False) -> dict[str, Any]:
        aid = _validate_app_id(app_id)
        if not aid.isdigit():
            raise ValueError("Steam app_id must be numeric")
        return {**_open_uri(f"steam://uninstall/{aid}", dry_run=dry_run), "store": "steam", "app_id": aid}

    def launch_game(
        self, app_id: str, *, wine_prefix: Path | None = None, dry_run: bool = False
    ) -> dict[str, Any]:
        aid = _validate_app_id(app_id)
        if not aid.isdigit():
            raise ValueError("Steam app_id must be numeric")
        return {**_open_uri(f"steam://rungameid/{aid}", dry_run=dry_run), "store": "steam", "app_id": aid}


class BattleNetProvider(StorefrontProvider):
    """Battle.net integration via local Agent product.db, Battle.net.exe, and battlenet:// protocol."""

    store_id = "battlenet"
    display_name = "Battle.net"
    auth_kind = "local_client"

    def _find_bnet_exe(self) -> Path | None:
        if IS_WINDOWS:
            for p in (
                Path(r"C:\Program Files (x86)\Battle.net\Battle.net.exe"),
                Path(r"C:\Program Files\Battle.net\Battle.net.exe"),
            ):
                if p.is_file():
                    return p
        return None

    def _local_games(self) -> list[StoreGame]:
        locs = launchers.default_locations().get("battlenet") or []
        found: list[StoreGame] = []
        for path in locs:
            if path.exists():
                for g in launchers.battlenet_games(path):
                    code = self._match_catalog_code(g.name)
                    found.append(
                        StoreGame(
                            store="battlenet",
                            app_id=code,
                            title=g.name,
                            installed=True,
                            install_path=g.path,
                            launch_target=f"battlenet://{BATTLENET_CATALOG.get(code, {}).get('code', code)}",
                        )
                    )
        return found

    @staticmethod
    def _match_catalog_code(title: str) -> str:
        low = title.casefold()
        for key, meta in BATTLENET_CATALOG.items():
            if meta["title"].casefold() in low or low in meta["title"].casefold():
                return key
        return re.sub(r"[^a-z0-9_]+", "_", low).strip("_") or "bnet"

    def status(self) -> dict[str, Any]:
        exe = self._find_bnet_exe()
        local = self._local_games()
        return {
            "store": self.store_id,
            "name": self.display_name,
            "auth_kind": self.auth_kind,
            "authenticated": exe is not None or len(local) > 0,
            "account": "Local Battle.net Client" if exe else "",
            "client_installed": exe is not None,
            "client_path": str(exe) if exe else "",
            "local_installed_count": len(local),
            "supports_install": True,
            "supports_linux_wine": True,
        }

    def auth_url(self) -> dict[str, Any]:
        return {
            "store": self.store_id,
            "auth_kind": self.auth_kind,
            "url": "https://download.battle.net/en-us/desktop",
            "instructions": (
                "On Windows, ROMarr connects directly to your installed Battle.net Desktop App. "
                "On Linux, ROMarr bootstraps Battle.net inside a dedicated Wine/Proton prefix."
            ),
        }

    def authenticate(self, credentials: dict[str, Any]) -> dict[str, Any]:
        self.vault.set(self.store_id, {"authenticated": True, "account": str(credentials.get("account") or "Battle.net")})
        return {"ok": True, "store": self.store_id, "authenticated": True}

    def list_owned(self) -> list[StoreGame]:
        games: dict[str, StoreGame] = {g.app_id: g for g in self._local_games()}
        for key, meta in BATTLENET_CATALOG.items():
            if key not in games:
                games[key] = StoreGame(
                    store="battlenet",
                    app_id=key,
                    title=meta["title"],
                    installed=False,
                    launch_target=meta["protocol"],
                )
        return sorted(games.values(), key=lambda g: (not g.installed, g.title.lower()))

    def install_game(
        self, app_id: str, install_dir: Path | None = None, *, dry_run: bool = False
    ) -> dict[str, Any]:
        aid = _validate_app_id(app_id).lower()
        meta = BATTLENET_CATALOG.get(aid)
        proto = meta["protocol"] if meta else f"battlenet://{aid}"
        return {**_open_uri(proto, dry_run=dry_run), "store": "battlenet", "app_id": aid}

    def uninstall_game(self, app_id: str, *, dry_run: bool = False) -> dict[str, Any]:
        aid = _validate_app_id(app_id).lower()
        return {"ok": False, "store": "battlenet", "app_id": aid, "note": "Uninstall Battle.net titles from the Battle.net client."}

    def launch_game(
        self, app_id: str, *, wine_prefix: Path | None = None, dry_run: bool = False
    ) -> dict[str, Any]:
        aid = _validate_app_id(app_id).lower()
        meta = BATTLENET_CATALOG.get(aid)
        code = meta["code"] if meta else aid
        exe = self._find_bnet_exe()
        if exe:
            cmd = [str(exe), f"--exec=launch {code}"]
            if dry_run:
                return {"ok": True, "launched": False, "dry_run": True, "store": "battlenet", "command": cmd}
            proc = subprocess.Popen(cmd, shell=False)
            return {"ok": True, "launched": True, "pid": proc.pid, "store": "battlenet", "command": cmd}
        return {**_open_uri(f"battlenet://{code}", dry_run=dry_run), "store": "battlenet", "app_id": aid}


class LocalLauncherProvider(StorefrontProvider):
    """Generic adapter for EA, Amazon, Ubisoft, and itch.io local detection + protocol launch."""

    def __init__(self, store_id: str, display_name: str, uri_prefix: str, data_dir: Path, vault: Any, session: Any = None):
        super().__init__(data_dir, vault, session=session)
        self.store_id = store_id
        self.display_name = display_name
        self.uri_prefix = uri_prefix
        self.auth_kind = "local_client"

    def _local_games(self) -> list[StoreGame]:
        all_local = [g for g in launchers.scan_all() if g.launcher == self.store_id]
        return [
            StoreGame(
                store=self.store_id,
                app_id=g.store_id or re.sub(r"[^a-zA-Z0-9_-]+", "_", g.name.lower()),
                title=g.name,
                installed=True,
                install_path=g.path,
                launch_target=f"{self.uri_prefix}{g.store_id}" if (self.uri_prefix and g.store_id) else "",
            )
            for g in all_local
        ]

    def status(self) -> dict[str, Any]:
        local = self._local_games()
        return {
            "store": self.store_id,
            "name": self.display_name,
            "auth_kind": self.auth_kind,
            "authenticated": len(local) > 0 or self.vault.has(self.store_id),
            "local_installed_count": len(local),
            "supports_install": bool(self.uri_prefix),
            "supports_linux_wine": True,
        }

    def authenticate(self, credentials: dict[str, Any]) -> dict[str, Any]:
        self.vault.set(self.store_id, {"authenticated": True})
        return {"ok": True, "store": self.store_id, "authenticated": True}

    def list_owned(self) -> list[StoreGame]:
        return self._local_games()

    def install_game(self, app_id: str, install_dir: Path | None = None, *, dry_run: bool = False) -> dict[str, Any]:
        aid = _validate_app_id(app_id)
        if not self.uri_prefix:
            return {"ok": False, "store": self.store_id, "note": f"Install {aid} via {self.display_name}."}
        return {**_open_uri(f"{self.uri_prefix}{aid}", dry_run=dry_run), "store": self.store_id, "app_id": aid}

    def uninstall_game(self, app_id: str, *, dry_run: bool = False) -> dict[str, Any]:
        return {"ok": False, "store": self.store_id, "note": f"Uninstall via {self.display_name}."}

    def launch_game(self, app_id: str, *, wine_prefix: Path | None = None, dry_run: bool = False) -> dict[str, Any]:
        aid = _validate_app_id(app_id)
        if not self.uri_prefix:
            raise RuntimeError(f"Direct URI launch is unavailable for {self.display_name}")
        return {**_open_uri(f"{self.uri_prefix}{aid}", dry_run=dry_run), "store": self.store_id, "app_id": aid}
