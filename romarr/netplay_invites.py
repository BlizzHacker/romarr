"""Full-suite Netplay & Friends Invitation System + Discover Discords plugin bridge.

Supports creating, sharing, and RSVPing to multiplayer sessions across every
major retro & streaming co-op backend (RetroArch, Fightcade, Dolphin, PPSSPP,
Wolf/Moonlight/Sunshine, Parsec, RomM/JellyEmu Web, and Custom/LAN/Revival).
"""

from __future__ import annotations

import html
import importlib.util
import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .file_tables import invite_rows, invites_of, invites_shelf
from .moved_files import reach
log = logging.getLogger(__name__)

SESSION_TYPES: tuple[dict[str, Any], ...] = (
    {
        "id": "retroarch",
        "label": "RetroArch Netplay",
        "short": "RetroArch",
        "description": "Libretro rollback netplay via Relay or direct host:port with SHA-1 ROM matching.",
        "join_placeholder": "192.168.1.50:55435 or relay room code",
        "default_max_players": 4,
        "supports_core": True,
    },
    {
        "id": "fightcade",
        "label": "Fightcade (GGPO Rollback)",
        "short": "Fightcade",
        "description": "Arcade (FBNeo), Dreamcast (Flycast), SNES & Genesis rollback netplay lobby.",
        "join_placeholder": "Fightcade lobby name or ROM set (e.g. sfiii3nr1)",
        "default_max_players": 2,
        "supports_core": False,
    },
    {
        "id": "dolphin",
        "label": "Dolphin Netplay (GC / Wii)",
        "short": "Dolphin",
        "description": "GameCube & Wii Traversal Server room code or direct host:port.",
        "join_placeholder": "8-char Traversal Host Code (e.g. a1b2c3d4)",
        "default_max_players": 4,
        "supports_core": False,
    },
    {
        "id": "ppsspp",
        "label": "PPSSPP Ad-Hoc (PSP)",
        "short": "PPSSPP",
        "description": "PSP Pro Ad-Hoc online co-op server (Monster Hunter, Peace Walker, Dissidia).",
        "join_placeholder": "Ad-Hoc server IP/host (e.g. myparty.ddns.net:27312)",
        "default_max_players": 4,
        "supports_core": False,
    },
    {
        "id": "wolf_moonlight",
        "label": "Wolf / Moonlight / Sunshine Stream",
        "short": "Moonlight / Wolf",
        "description": "Multi-seat game streaming couch co-op via Wolf, Sunshine, or Moonlight.",
        "join_placeholder": "Stream host or Wolf room URL / PIN",
        "default_max_players": 4,
        "supports_core": False,
    },
    {
        "id": "parsec",
        "label": "Parsec Co-op",
        "short": "Parsec",
        "description": "Low-latency local-coop-online share link with shared controller slots.",
        "join_placeholder": "https://parsec.app/g/... share link",
        "default_max_players": 4,
        "supports_core": False,
    },
    {
        "id": "web_session",
        "label": "RomM / JellyEmu Web Session",
        "short": "Web Session",
        "description": "Browser play-together room link on RomM (EmulatorJS) or Jellyfin / JellyEmu.",
        "join_placeholder": "https://romm.example.com/rom/123 or room code",
        "default_max_players": 4,
        "supports_core": False,
    },
    {
        "id": "custom_lan",
        "label": "Custom / LAN / Revival (XLink Kai, Insignia, Pretendo, RPCN)",
        "short": "Custom / LAN",
        "description": "PCSX2, RPCS3 RPCN, XLink Kai, Insignia (Xbox), Pretendo (Wii U/3DS), or Wiimmfi.",
        "join_placeholder": "Server / Lobby / Gamertag / IP:Port",
        "default_max_players": 8,
        "supports_core": False,
    },
)

SESSION_TYPE_MAP = {t["id"]: t for t in SESSION_TYPES}
VALID_INVITE_STATUSES = frozenset({"open", "live", "closed", "cancelled", "expired"})
VALID_RSVP_STATUSES = frozenset({"going", "maybe", "declined", "in_lobby"})


def _safe_http_url(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    parsed = urlparse(text)
    if parsed.scheme.lower() in ("http", "https") and parsed.netloc:
        return text[:512]
    return ""


def _join_instructions(inv: dict[str, Any]) -> str:
    stype = inv.get("session_type", "retroarch")
    room = inv.get("room_code") or ""
    host = inv.get("host_address") or ""
    url = inv.get("join_url") or ""
    core = inv.get("core") or ""
    if stype == "retroarch":
        target = host or room or "(ask host for address)"
        cmd = f"retroarch --connect {target}"
        if core:
            return f"Open RetroArch ({core}) -> Netplay -> Connect to {target} (CLI: {cmd})"
        return f"Open RetroArch -> Netplay -> Connect to {target} (CLI: {cmd})"
    if stype == "fightcade":
        return f"Open Fightcade -> Join channel/ROM set: {room or inv.get('game', '')}"
    if stype == "dolphin":
        return f"Open Dolphin -> Tools -> Start Netplay -> Join Traversal Code / Host: {room or host or '(ask host)'}"
    if stype == "ppsspp":
        return f"Open PPSSPP -> Networking -> Set PRO Ad-Hoc Server to {host or room or '(ask host)'}"
    if stype == "wolf_moonlight":
        return f"Connect via Moonlight / Wolf to {url or host or room or '(ask host)'}"
    if stype == "parsec":
        return f"Open Parsec join link: {url or room or '(ask host)'}"
    if stype == "web_session":
        return f"Open web session: {url or '(ask host)'}" + (f" (Room: {room})" if room else "")
    return f"Connect to {url or host or room or '(see note)'}"


def format_discord_message(inv: dict[str, Any], base_url: str = "") -> str:
    """Build a crisp, copy-pasteable Discord invitation message."""
    meta = SESSION_TYPE_MAP.get(inv.get("session_type", ""), SESSION_TYPE_MAP["custom_lan"])
    lines = [
        f"**Netplay Invite: {inv.get('game', 'Game Night')}** ({inv.get('platform') or 'multi-platform'})",
        f"**Mode:** {meta['label']} | **Host:** {inv.get('host_name') or 'ROMarr Host'} | **Slots:** {inv.get('going_count', 0)}/{inv.get('max_players', 4)}",
    ]
    if inv.get("room_code"):
        lines.append(f"**Room / Code:** `{inv['room_code']}`")
    if inv.get("host_address"):
        lines.append(f"**Host Address:** `{inv['host_address']}`")
    if inv.get("join_url"):
        lines.append(f"**Join URL:** {inv['join_url']}")
    if inv.get("core"):
        lines.append(f"**Core / Emulator:** `{inv['core']}`")
    if inv.get("sha1"):
        lines.append(f"**ROM SHA-1 Proof:** `{inv['sha1']}`")
    if inv.get("discord_url"):
        lines.append(f"**Community / Voice Discord:** {inv['discord_url']}")
    if inv.get("note"):
        lines.append(f"**Note:** {inv['note']}")
    if base_url and inv.get("token"):
        lines.append(f"**RSVP & Details:** {base_url.rstrip('/')}/netplay/invite/{inv['token']}")
    return "\n".join(lines)


class NetplayInviteStore:
    """Thread-safe JSON persistence for Netplay & Friends invitations.

    With a `database` they are in a table instead of the file at `path`.
    """

    def __init__(self, path: Path | str, database=None):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._invites: list[dict[str, Any]] = []
        self.shelf = None if database is None else invites_shelf(database, self.path)
        self._loaded = False
        try:
            self._load()
        except OSError as err:
            log.warning("Netplay invites do not work yet: %s", err)

    def _load(self) -> None:
        """Read the invites; with a database, once, and again only while that fails."""
        if self.shelf is not None:
            with self._lock:
                if not self._loaded:
                    self._invites = self._from_shelf()
                    self._loaded = True
            return
        if not self.path.is_file():
            self._invites = []
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                self._invites = [item for item in raw if isinstance(item, dict)]
        except (OSError, ValueError):
            self._invites = []

    def _from_shelf(self) -> list[dict[str, Any]]:
        try:
            reach(self.shelf.move_in)
        except ValueError:
            raise OSError(f"{self.path.name} is damaged. It was left as it is; restore it, or move "
                          "it away to start again.") from None
        return invites_of(reach(self.shelf.load))

    def _current(self) -> list[dict[str, Any]]:
        """The invites. Raises when they are in a database and were never read."""
        if self.shelf is not None:
            self._load()
        return self._invites

    def _save(self) -> None:
        if self.shelf is not None:
            reach(lambda: self.shelf.save(invite_rows(self._invites)))
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._invites, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def leave(self) -> None:
        """Save what an outage kept in memory, and write the file, on an orderly stop."""
        with self._lock:
            if self._loaded:
                self._save()
            self.shelf.leave()

    def _enrich(self, inv: dict[str, Any], base_url: str = "") -> dict[str, Any]:
        now = time.time()
        out = dict(inv)
        if out.get("status") in ("open", "live") and out.get("expires_at") and now > float(out["expires_at"]):
            out["status"] = "expired"
        rsvps = [dict(r) for r in (out.get("rsvps") or [])]
        out["rsvps"] = rsvps
        out["going_count"] = sum(1 for r in rsvps if r.get("status") in ("going", "in_lobby"))
        out["in_lobby_count"] = sum(1 for r in rsvps if r.get("status") == "in_lobby")
        out["maybe_count"] = sum(1 for r in rsvps if r.get("status") == "maybe")
        meta = SESSION_TYPE_MAP.get(out.get("session_type", ""), SESSION_TYPE_MAP["custom_lan"])
        out["session_label"] = meta["label"]
        out["session_short"] = meta["short"]
        out["join_instructions"] = _join_instructions(out)
        out["invite_path"] = f"/netplay/invite/{out['token']}" if out.get("token") else ""
        out["discord_message"] = format_discord_message(out, base_url=base_url)
        return out

    def create_invite(
        self,
        *,
        game: str,
        session_type: str = "retroarch",
        platform: str = "",
        host_name: str = "Host",
        room_code: str = "",
        host_address: str = "",
        join_url: str = "",
        core: str = "",
        sha1: str = "",
        discord_url: str = "",
        max_players: int = 4,
        expires_in_hours: int = 8,
        scheduled_for: str = "",
        target_peers: list[str] | None = None,
        note: str = "",
        direction: str = "outgoing",
        base_url: str = "",
    ) -> dict[str, Any]:
        title = str(game or "").strip()[:180]
        if not title:
            raise ValueError("game title is required")
        stype = str(session_type or "retroarch").strip().lower()
        if stype not in SESSION_TYPE_MAP:
            raise ValueError(f"unsupported session_type {stype!r}")
        try:
            cap_players = max(2, min(int(max_players), 32))
        except (TypeError, ValueError):
            cap_players = SESSION_TYPE_MAP[stype]["default_max_players"]
        try:
            ttl_hours = max(1, min(int(expires_in_hours), 168))
        except (TypeError, ValueError):
            ttl_hours = 8

        now = time.time()
        clean_host = str(host_name or "Host").strip()[:80] or "Host"
        invite = {
            "id": f"inv_{secrets.token_hex(5)}",
            "token": secrets.token_urlsafe(18),
            "direction": "incoming" if direction == "incoming" else "outgoing",
            "status": "open",
            "game": title,
            "platform": str(platform or "").strip()[:60],
            "session_type": stype,
            "host_name": clean_host,
            "room_code": str(room_code or "").strip()[:120],
            "host_address": str(host_address or "").strip()[:160],
            "join_url": _safe_http_url(join_url),
            "core": str(core or "").strip()[:80],
            "sha1": str(sha1 or "").strip().lower()[:64],
            "discord_url": _safe_http_url(discord_url),
            "max_players": cap_players,
            "scheduled_for": str(scheduled_for or "").strip()[:64],
            "target_peers": [str(p).strip()[:80] for p in (target_peers or []) if str(p).strip()],
            "note": str(note or "").strip()[:400],
            "created_at": now,
            "expires_at": now + ttl_hours * 3600,
            "rsvps": [
                {"player": clean_host, "status": "going", "note": "Host", "updated_at": now},
            ] if direction != "incoming" else [],
        }
        with self._lock:
            self._current().insert(0, invite)
            # Keep bounded history
            self._invites = self._invites[:200]
            self._save()
            return self._enrich(invite, base_url=base_url)

    def receive_peer_invite(self, peer_name: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.create_invite(
            game=str(payload.get("game") or ""),
            session_type=str(payload.get("session_type") or "retroarch"),
            platform=str(payload.get("platform") or ""),
            host_name=str(payload.get("host_name") or peer_name or "Friend"),
            room_code=str(payload.get("room_code") or ""),
            host_address=str(payload.get("host_address") or ""),
            join_url=str(payload.get("join_url") or ""),
            core=str(payload.get("core") or ""),
            sha1=str(payload.get("sha1") or ""),
            discord_url=str(payload.get("discord_url") or ""),
            max_players=payload.get("max_players", 4),
            expires_in_hours=payload.get("expires_in_hours", 8),
            scheduled_for=str(payload.get("scheduled_for") or ""),
            note=str(payload.get("note") or ""),
            direction="incoming",
        )

    def list_invites(
        self,
        *,
        status: str = "",
        session_type: str = "",
        platform: str = "",
        include_expired: bool = True,
        base_url: str = "",
    ) -> list[dict[str, Any]]:
        with self._lock:
            items = [self._enrich(inv, base_url=base_url) for inv in self._current()]
        st_low = (status or "").strip().lower()
        type_low = (session_type or "").strip().lower()
        plat_low = (platform or "").strip().lower()
        result = []
        for item in items:
            if not include_expired and item["status"] in ("expired", "closed", "cancelled"):
                continue
            if st_low and item["status"] != st_low:
                continue
            if type_low and item["session_type"] != type_low:
                continue
            if plat_low and item["platform"].lower() != plat_low:
                continue
            result.append(item)
        return result

    def get_by_token(self, token: str, base_url: str = "") -> dict[str, Any] | None:
        tok = str(token or "").strip()
        if not tok:
            return None
        with self._lock:
            for inv in self._current():
                if secrets.compare_digest(str(inv.get("token") or ""), tok):
                    return self._enrich(inv, base_url=base_url)
        return None

    def rsvp(
        self,
        key: str,
        *,
        player_name: str,
        status: str = "going",
        note: str = "",
        by_token: bool = False,
        base_url: str = "",
    ) -> dict[str, Any]:
        player = str(player_name or "").strip()[:60]
        if not player:
            raise ValueError("player_name is required")
        st = str(status or "going").strip().lower()
        if st not in VALID_RSVP_STATUSES:
            raise ValueError(f"status must be one of {sorted(VALID_RSVP_STATUSES)}")
        clean_note = str(note or "").strip()[:160]
        now = time.time()

        with self._lock:
            target = None
            for inv in self._current():
                if by_token:
                    if secrets.compare_digest(str(inv.get("token") or ""), str(key or "")):
                        target = inv
                        break
                elif inv.get("id") == key:
                    target = inv
                    break
            if target is None:
                raise KeyError("invite not found")
            if target.get("status") in ("closed", "cancelled") or (
                target.get("expires_at") and now > float(target["expires_at"])
            ):
                raise ValueError("this invitation is no longer active")

            rsvps = list(target.get("rsvps") or [])
            existing_idx = next(
                (i for i, r in enumerate(rsvps) if str(r.get("player", "")).lower() == player.lower()),
                None,
            )
            if st in ("going", "in_lobby"):
                current_active = sum(
                    1 for i, r in enumerate(rsvps)
                    if i != existing_idx and r.get("status") in ("going", "in_lobby")
                )
                if current_active >= int(target.get("max_players") or 4):
                    raise ValueError("session is full")

            entry = {"player": player, "status": st, "note": clean_note, "updated_at": now}
            if existing_idx is not None:
                rsvps[existing_idx] = entry
            else:
                rsvps.append(entry)
            target["rsvps"] = rsvps
            self._save()
            return self._enrich(target, base_url=base_url)

    def update_status(self, invite_id: str, status: str, base_url: str = "") -> dict[str, Any]:
        st = str(status or "").strip().lower()
        if st not in VALID_INVITE_STATUSES:
            raise ValueError(f"invalid status {st!r}")
        with self._lock:
            for inv in self._current():
                if inv.get("id") == invite_id:
                    inv["status"] = st
                    self._save()
                    return self._enrich(inv, base_url=base_url)
        raise KeyError("invite not found")

    def delete_invite(self, invite_id: str) -> bool:
        with self._lock:
            before = len(self._current())
            self._invites = [inv for inv in self._invites if inv.get("id") != invite_id]
            if len(self._invites) != before:
                self._save()
                return True
        return False


def render_public_invite_html(inv: dict[str, Any]) -> str:
    """Render a self-contained dark-mode friend invitation & RSVP page."""
    e = html.escape
    game = e(str(inv.get("game") or "Game Night"))
    platform = e(str(inv.get("platform") or "Multi-platform"))
    session_label = e(str(inv.get("session_label") or "Netplay"))
    host_name = e(str(inv.get("host_name") or "Host"))
    status = e(str(inv.get("status") or "open"))
    token = e(str(inv.get("token") or ""))
    join_inst = e(str(inv.get("join_instructions") or ""))
    note = e(str(inv.get("note") or ""))
    sha1 = e(str(inv.get("sha1") or ""))
    discord_url = _safe_http_url(str(inv.get("discord_url") or ""))
    join_url = _safe_http_url(str(inv.get("join_url") or ""))
    going = int(inv.get("going_count") or 0)
    max_p = int(inv.get("max_players") or 4)

    roster_rows = "".join(
        f"<li><b>{e(str(r.get('player') or ''))}</b> â€” <span class='pill'>{e(str(r.get('status') or ''))}</span>"
        + (f" <span class='dim'>({e(str(r.get('note') or ''))})</span>" if r.get("note") else "")
        + "</li>"
        for r in (inv.get("rsvps") or [])
    ) or "<li class='dim'>No RSVPs yet â€” be the first to join!</li>"

    links_html = ""
    if join_url:
        links_html += f"<a class='btn' href='{e(join_url)}' target='_blank' rel='noopener'>Open Session Link</a> "
    if discord_url:
        links_html += f"<a class='btn ghost' href='{e(discord_url)}' target='_blank' rel='noopener'>Join Discord</a>"

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ROMarr Netplay Invite â€” {game}</title>
<style>
body{{margin:0;background:#0d1117;color:#e6edf3;font:15px/1.55 system-ui,-apple-system,sans-serif;padding:24px}}
.wrap{{max-width:680px;margin:0 auto;background:#161b22;border:1px solid #30363d;border-radius:14px;padding:24px}}
.pill{{display:inline-block;padding:2px 9px;border-radius:999px;background:#1f6feb33;color:#79c0ff;font-size:12px;font-weight:600;margin-right:6px}}
.dim{{color:#8b949e;font-size:13px}}
.box{{background:#0d1117;border:1px solid #30363d;border-radius:10px;padding:12px 14px;margin:12px 0}}
code{{background:#21262d;padding:2px 6px;border-radius:6px;font-size:13px}}
.btn{{display:inline-block;background:#238636;color:#fff;text-decoration:none;border:0;border-radius:8px;padding:9px 14px;font-weight:600;cursor:pointer}}
.btn.ghost{{background:#21262d;color:#e6edf3;border:1px solid #30363d}}
input,select{{background:#0d1117;color:#e6edf3;border:1px solid #30363d;border-radius:8px;padding:8px 10px;margin-right:8px}}
ul{{padding-left:18px}}
</style></head><body><div class="wrap">
<div><span class="pill">{session_label}</span><span class="pill">{platform}</span><span class="pill">{status.upper()}</span></div>
<h1 style="margin:10px 0 4px">{game}</h1>
<div class="dim">Hosted by <b>{host_name}</b> Â· {going}/{max_p} players</div>
<div class="box"><b>How to join:</b><div style="margin-top:6px"><code>{join_inst}</code></div>
{f'<div class="dim" style="margin-top:6px">ROM SHA-1 Proof: <code>{sha1}</code></div>' if sha1 else ''}
{f'<div style="margin-top:6px">{note}</div>' if note else ''}
</div>
{f'<div style="margin:12px 0">{links_html}</div>' if links_html else ''}
<h3>Players ({going}/{max_p})</h3><ul>{roster_rows}</ul>
<h3>RSVP to this session</h3>
<form id="rsvp-form" style="display:flex;flex-wrap:wrap;gap:8px;align-items:center">
<input id="p-name" placeholder="Your gamer tag" required>
<select id="p-status"><option value="going">Going</option><option value="in_lobby">In Lobby Now</option><option value="maybe">Maybe</option><option value="declined">Can't make it</option></select>
<input id="p-note" placeholder="Optional note (controller / core)">
<button class="btn" type="submit">Send RSVP</button>
</form>
<div id="rsvp-msg" class="dim" style="margin-top:10px"></div>
</div>
<script>
document.getElementById('rsvp-form').onsubmit=async(ev)=>{{
  ev.preventDefault();
  const msg=document.getElementById('rsvp-msg');
  msg.textContent='Sending RSVP...';
  try{{
    const r=await fetch('/api/v1/netplay/public/{token}/rsvp',{{
      method:'POST',headers:{{'Content-Type':'application/json'}},
      body:JSON.stringify({{
        player_name:document.getElementById('p-name').value.trim(),
        status:document.getElementById('p-status').value,
        note:document.getElementById('p-note').value.trim()
      }})
    }});
    const d=await r.json();
    if(d.ok){{msg.textContent='RSVP saved! Reloading...';setTimeout(()=>location.reload(),600);}}
    else{{msg.textContent=d.error||'Could not save RSVP.';}}
  }}catch(e){{msg.textContent='Network error sending RSVP.';}}
}};
</script></body></html>"""


# =====================================================================
# Discover Discords ROM Hub Plugin Bridge
# =====================================================================

_DISCOVER_DISCORDS_INSTALL_URL = "https://git.romarr.app/romarr/rom-hub-discover-discords"


def _find_discover_discords_dir(hub_home: Path | str | None = None) -> Path | None:
    candidates: list[Path] = []
    if hub_home:
        base = Path(hub_home)
        candidates.extend([
            base / "plugins" / "discover-discords",
            base / "plugins" / "rom-hub-discover-discords",
        ])
    env_home = os.environ.get("ROM_HUB_HOME")
    if env_home:
        eb = Path(env_home)
        candidates.extend([
            eb / "plugins" / "discover-discords",
            eb / "plugins" / "rom-hub-discover-discords",
        ])
    for root in (
        Path.home() / ".rom-hub" / "plugins",
        Path.home() / ".config" / "rom-hub" / "plugins",
        Path("/config/rom-hub/plugins"),
        Path("/var/lib/romarr/rom-hub/plugins"),
    ):
        candidates.extend([
            root / "discover-discords",
            root / "rom-hub-discover-discords",
        ])
    for cand in candidates:
        if (cand / "discover_discords" / "directory.py").is_file():
            return cand
    return None


def _load_plugin_directory_module(plugin_dir: Path):
    mod_path = plugin_dir / "discover_discords" / "directory.py"
    spec = importlib.util.spec_from_file_location("rom_hub_discover_discords_directory", mod_path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def query_discover_discords_plugin(
    *,
    hub_home: Path | str | None = None,
    game: str = "",
    platform: str = "",
    query: str = "",
    category: str = "",
    netplay_only: bool = False,
    mode: str = "search",
    library_games: list[dict[str, Any]] | None = None,
    limit: int = 12,
) -> dict[str, Any]:
    """Query the installed `discover-discords` ROM Hub plugin if present."""
    plugin_dir = _find_discover_discords_dir(hub_home)
    if plugin_dir is None:
        return {
            "ok": True,
            "installed": False,
            "plugin": "discover-discords",
            "install_url": _DISCOVER_DISCORDS_INSTALL_URL,
            "message": "Discover Discords plugin is not installed yet. Install it from ROM Hub with 1 click.",
            "results": [],
            "categories": [],
        }
    mod = _load_plugin_directory_module(plugin_dir)
    if mod is None:
        return {
            "ok": False,
            "installed": True,
            "error": "Could not load discover-discords plugin module.",
            "results": [],
        }
    custom_path = str(plugin_dir.parent.parent / "discover-discords-custom.json")
    if mode == "library" and library_games is not None:
        res = mod.for_library(library_games, limit=limit)
    else:
        kwargs: dict[str, Any] = {
            "game": game,
            "platform": platform,
            "query": query,
            "category": category,
            "netplay_only": netplay_only,
            "limit": limit,
        }
        try:
            res = mod.find_discords(**kwargs, custom_catalog_path=custom_path)
        except TypeError:
            res = mod.find_discords(**kwargs)
    res["installed"] = True
    res["plugin_dir"] = str(plugin_dir)
    res["install_url"] = _DISCOVER_DISCORDS_INSTALL_URL
    return res


def submit_discord_to_plugin(
    *,
    hub_home: Path | str | None = None,
    url: str = "",
    name: str = "",
    keywords: str = "",
    platform: str = "",
    category: str = "franchise",
    description: str = "",
    netplay: bool = False,
) -> dict[str, Any]:
    """Submit a Discord server to the local Discover Discords catalog and generate an upstream submission link."""
    plugin_dir = _find_discover_discords_dir(hub_home)
    if plugin_dir is None:
        return {"ok": False, "error": "Discover Discords plugin is not installed yet."}
    mod = _load_plugin_directory_module(plugin_dir)
    if mod is None or not hasattr(mod, "submit_discord"):
        return {"ok": False, "error": "Please update the Discover Discords plugin to v1.2.1+ to submit servers."}
    custom_path = str(plugin_dir.parent.parent / "discover-discords-custom.json")
    return mod.submit_discord(
        url=url,
        name=name,
        keywords=keywords,
        platform=platform,
        category=category,
        description=description,
        netplay=netplay,
        custom_catalog_path=custom_path,
    )


_GAME_COMMUNITIES_INSTALL_URL = "https://git.romarr.app/romarr/rom-hub-game-communities"


def _find_game_communities_dir(hub_home: Path | str | None = None) -> Path | None:
    candidates: list[Path] = []
    if hub_home:
        base = Path(hub_home)
        candidates.extend([base / "plugins" / "game-communities", base / "plugins" / "rom-hub-game-communities"])
    env_home = os.environ.get("ROM_HUB_HOME")
    if env_home:
        eb = Path(env_home)
        candidates.extend([eb / "plugins" / "game-communities", eb / "plugins" / "rom-hub-game-communities"])
    for root in (
        Path.home() / ".rom-hub" / "plugins",
        Path.home() / ".config" / "rom-hub" / "plugins",
        Path("/config/rom-hub/plugins"),
        Path("/var/lib/romarr/rom-hub/plugins"),
    ):
        candidates.extend([root / "game-communities", root / "rom-hub-game-communities"])
    for cand in candidates:
        if (cand / "game_communities" / "directory.py").is_file():
            return cand
    return None


def _load_communities_module(plugin_dir: Path):
    mod_path = plugin_dir / "game_communities" / "directory.py"
    spec = importlib.util.spec_from_file_location("rom_hub_game_communities_directory", mod_path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def query_game_communities_plugin(
    *,
    hub_home: Path | str | None = None,
    game: str = "",
    platform: str = "",
    query: str = "",
    kind: str = "",
    mode: str = "search",
    library_games: list[dict[str, Any]] | None = None,
    limit: int = 14,
) -> dict[str, Any]:
    plugin_dir = _find_game_communities_dir(hub_home)
    if plugin_dir is None:
        return {
            "ok": True,
            "installed": False,
            "plugin": "game-communities",
            "install_url": _GAME_COMMUNITIES_INSTALL_URL,
            "message": "Game Communities plugin is not installed yet.",
            "results": [],
            "kinds": ["reddit", "forum", "wiki", "site"],
        }
    mod = _load_communities_module(plugin_dir)
    if mod is None:
        return {"ok": False, "installed": True, "error": "Could not load game-communities module.", "results": []}
    custom_path = str(plugin_dir.parent.parent / "game-communities-custom.json")
    if mode == "library" and library_games is not None:
        res = mod.for_library(library_games, limit=limit)
    else:
        res = mod.find_communities(
            game=game,
            platform=platform,
            query=query,
            kind=kind,
            limit=limit,
            custom_catalog_path=custom_path,
        )
    res["installed"] = True
    res["plugin_dir"] = str(plugin_dir)
    res["install_url"] = _GAME_COMMUNITIES_INSTALL_URL
    return res


def submit_game_community_to_plugin(
    *,
    hub_home: Path | str | None = None,
    url: str = "",
    name: str = "",
    kind: str = "forum",
    keywords: str = "",
    platform: str = "",
    description: str = "",
) -> dict[str, Any]:
    plugin_dir = _find_game_communities_dir(hub_home)
    if plugin_dir is None:
        return {"ok": False, "error": "Game Communities plugin is not installed yet."}
    mod = _load_communities_module(plugin_dir)
    if mod is None or not hasattr(mod, "submit_community"):
        return {"ok": False, "error": "Game Communities plugin does not support submissions."}
    custom_path = str(plugin_dir.parent.parent / "game-communities-custom.json")
    return mod.submit_community(
        url=url,
        name=name,
        kind=kind,
        keywords=keywords,
        platform=platform,
        description=description,
        custom_catalog_path=custom_path,
    )


_GAME_TRAILERS_INSTALL_URL = "https://git.romarr.app/romarr/rom-hub-game-trailers"


def _find_game_trailers_dir(hub_home: Path | str | None = None) -> Path | None:
    candidates: list[Path] = []
    if hub_home:
        base = Path(hub_home)
        candidates.extend([base / "plugins" / "game-trailers", base / "plugins" / "rom-hub-game-trailers"])
    env_home = os.environ.get("ROM_HUB_HOME")
    if env_home:
        eb = Path(env_home)
        candidates.extend([eb / "plugins" / "game-trailers", eb / "plugins" / "rom-hub-game-trailers"])
    for root in (
        Path.home() / ".rom-hub" / "plugins",
        Path.home() / ".config" / "rom-hub" / "plugins",
        Path("/config/rom-hub/plugins"),
        Path("/var/lib/romarr/rom-hub/plugins"),
    ):
        candidates.extend([root / "game-trailers", root / "rom-hub-game-trailers"])
    for cand in candidates:
        if (cand / "game_trailers" / "trailers.py").is_file():
            return cand
    return None


def query_game_trailers_plugin(
    *,
    hub_home: Path | str | None = None,
    game: str = "",
    platform: str = "",
    limit: int = 8,
) -> dict[str, Any]:
    plugin_dir = _find_game_trailers_dir(hub_home)
    if plugin_dir is None:
        return {
            "ok": True,
            "installed": False,
            "plugin": "game-trailers",
            "install_url": _GAME_TRAILERS_INSTALL_URL,
            "message": "Game Trailers plugin is not installed yet.",
            "results": [],
        }
    mod_path = plugin_dir / "game_trailers" / "trailers.py"
    spec = importlib.util.spec_from_file_location("rom_hub_game_trailers_mod", mod_path)
    if spec is None or spec.loader is None:
        return {"ok": False, "installed": True, "error": "Could not load game-trailers module.", "results": []}
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    res = mod.search_trailers(game=game, platform=platform, limit=limit)
    res["installed"] = True
    res["install_url"] = _GAME_TRAILERS_INSTALL_URL
    return res
