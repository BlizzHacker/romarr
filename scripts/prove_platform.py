"""Boot ROMarr from source on this machine and prove the recent features answer.

Run by the "Every platform" workflow on Linux, Windows and macOS, and usable by
hand on any of them:

    python scripts/prove_platform.py            # features only
    python scripts/prove_platform.py --plugins  # also install and load plugins

It starts a real server on a free loopback port with a throwaway data folder
and folder library, the way the Windows launcher and the Homebrew wrapper do,
then talks to it only over HTTP:

* health, and that the private API needs the key;
* themes: the gallery lists the shipped themes, a good theme passes the
  server's check, a bad one is refused with its reason, and a custom theme
  survives a restart;
* Handheld Sync: off by default, switches on, seeds its folder tables and
  reports its health; a local projection of a real file into a device folder
  works (hardlink or copy, whatever this file system allows);
* linked instances: an invitation can be minted;
* the queue answers.

With --plugins it also installs the starter pack of ROM Hub plugins through
the same endpoint Settings uses, then starts each
installed plugin through ROM Hub's own host, checks the handshake (confined on
Linux, reported as unconfined elsewhere) and imports every capability the
plugin's manifest names.

Exit status is the number of failed checks (0 = all passed).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEY = "platform-proof-temporary-api-key"
FAILURES: list[str] = []


def check(step: str, ok: bool, detail: str = "") -> bool:
    if not ok:
        FAILURES.append(step)
    print(f"  [{'PASS' if ok else 'FAIL'}] {step}" + (f" -- {detail}" if detail else ""),
          flush=True)
    return ok


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Server:
    """One ROMarr process with its own data folder, started like an install."""

    def __init__(self, root: Path):
        self.root = root
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.data = root / "config"
        self.library = root / "roms"
        self.hub_home = root / "config" / "rom-hub"
        self.log = root / "server.log"
        self.proc: subprocess.Popen | None = None

    def env(self) -> dict:
        env = dict(os.environ)
        for name in ("LIBRARY_PATH", "ROMM_LIBRARY", "ROMARR_INSTALL_PROFILE"):
            env.pop(name, None)
        env.update({
            "ROMARR_HOST": "127.0.0.1",
            "ROMARR_PORT": str(self.port),
            "ROMARR_DATA": str(self.data / "romarr.json"),
            "ROMARR_API_KEY": KEY,
            "ROMARR_PUBLIC_URL": self.base,
            "LIBRARY_KIND": "folder",
            "LIBRARY_PATH": str(self.library),
            "ROM_HUB_HOME": str(self.hub_home),
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
        })
        return env

    def start(self) -> None:
        self.data.mkdir(parents=True, exist_ok=True)
        self.library.mkdir(parents=True, exist_ok=True)
        handle = self.log.open("ab")
        self.proc = subprocess.Popen([sys.executable, "-m", "romarr"], cwd=ROOT,  # noqa: S603
                                     env=self.env(), stdout=handle,
                                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"ROMarr exited with {self.proc.returncode}")
            try:
                status, body = self.call("GET", "/api/health", auth=False, timeout=2)
                if status == 200 and body.get("ok"):
                    return
            except OSError:
                pass
            time.sleep(0.5)
        raise RuntimeError("ROMarr did not become healthy within 120 seconds")

    def stop(self) -> None:
        if self.proc is None or self.proc.poll() is not None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=10)

    def call(self, method: str, path: str, body: dict | None = None, *,
             auth: bool = True, timeout: float = 30) -> tuple[int, dict]:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if auth:
            request.add_header("X-Api-Key", KEY)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as reply:  # noqa: S310
                raw = reply.read()
                status = reply.status
        except urllib.error.HTTPError as err:
            raw = err.read()
            status = err.code
        try:
            parsed = json.loads(raw or b"{}")
        except ValueError:
            parsed = {"_raw": raw[:200].decode("utf-8", "replace")}
        return status, parsed if isinstance(parsed, dict) else {"_list": parsed}

    def tail(self, lines: int = 60) -> str:
        try:
            text = self.log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return "\n".join(text.splitlines()[-lines:])


GOOD_THEME = {
    "romarr_theme": 1, "id": "platform-proof", "name": "Platform proof",
    "base": "dark", "radius": "default",
}


def good_theme() -> dict:
    """A copy of the shipped dark theme under a new id, so its colours pass."""
    shipped = json.loads((ROOT / "romarr" / "themes" / "dark.json").read_text(encoding="utf-8"))
    theme = dict(shipped)
    theme.update(GOOD_THEME)
    return theme


def theme_ids(listing: dict) -> set[str]:
    rows = listing.get("themes") or listing.get("builtin") or []
    rows = list(rows) + list(listing.get("custom") or [])
    return {str(row.get("id")) for row in rows if isinstance(row, dict)}


def prove_features(server: Server) -> None:
    print("features", flush=True)
    status, _ = server.call("GET", "/api/v1/config", auth=False)
    check("the private API needs the key", status == 401, f"HTTP {status}")

    status, listing = server.call("GET", "/api/v1/themes")
    ids = theme_ids(listing)
    shipped = {p.stem for p in (ROOT / "romarr" / "themes").glob("*.json")}
    check("themes: every shipped theme is listed", status == 200 and shipped <= ids,
          f"missing {sorted(shipped - ids)}" if shipped - ids else f"{len(ids)} themes")

    status, reply = server.call("POST", "/api/v1/themes", {"check": True, "theme": good_theme()})
    check("themes: a good theme passes the server's check",
          status == 200 and reply.get("ok") is True, json.dumps(reply)[:200])
    bad = good_theme()
    bad["colors"] = dict(bad.get("colors") or {})
    first = next(iter(bad["colors"]), "bg")
    bad["colors"][first] = "not-a-colour"
    status, reply = server.call("POST", "/api/v1/themes", {"check": True, "theme": bad})
    check("themes: a bad theme is refused with a reason", status == 400 and bool(reply),
          json.dumps(reply)[:200])
    status, reply = server.call("POST", "/api/v1/themes", {"theme": good_theme()})
    check("themes: a custom theme saves", status == 200, json.dumps(reply)[:200])

    status, catalogue = server.call("GET", "/api/v1/plugins/builtin")
    rows = catalogue.get("plugins") or catalogue.get("_list") or []
    handheld = next((r for r in rows if isinstance(r, dict) and r.get("slug") == "handheld-sync"), {})
    check("Handheld Sync: listed and off on a new install",
          status == 200 and handheld and not handheld.get("enabled"), json.dumps(handheld)[:200])
    status, _ = server.call("GET", "/api/v1/handheld/status")
    check("Handheld Sync: its API is closed while it is off", status in (403, 404, 409), f"HTTP {status}")
    status, reply = server.call("POST", "/api/v1/plugins/builtin/toggle",
                                {"slug": "handheld-sync", "enabled": True})
    check("Handheld Sync: switches on", status == 200 and reply.get("enabled") is True,
          json.dumps(reply)[:200])
    status, reply = server.call("GET", "/api/v1/handheld/status")
    check("Handheld Sync: status answers once on", status == 200, json.dumps(reply)[:200])
    status, reply = server.call("GET", "/api/v1/handheld/mappings")
    tables = reply.get("tables") or []
    check("Handheld Sync: device folder tables are seeded", status == 200 and len(tables) > 0,
          f"{len(tables)} tables")
    status, reply = server.call("GET", "/api/v1/handheld/health")
    check("Handheld Sync: health check runs", status == 200, json.dumps(reply)[:300])

    status, reply = server.call("POST", "/api/v1/peer/invite", {"name": "platform proof"})
    check("linked instances: an invitation is minted with this server's address",
          status == 200 and bool(reply.get("link")) and not reply.get("warning"),
          json.dumps({k: reply.get(k) for k in ("warning", "error")})[:200])

    status, reply = server.call("GET", "/api/v1/queue")
    check("queue: answers", status == 200, f"HTTP {status}")

    # Restart: the custom theme and the switch are on disk, not in memory.
    server.stop()
    server.start()
    status, listing = server.call("GET", "/api/v1/themes")
    check("themes: a custom theme survives a restart",
          status == 200 and "platform-proof" in theme_ids(listing))
    status, _ = server.call("GET", "/api/v1/handheld/status")
    check("Handheld Sync: stays on after a restart", status == 200, f"HTTP {status}")


def prove_handheld_projection(root: Path) -> None:
    """Place one real file the way a Handheld Sync projection does, on this disk."""
    print("Handheld Sync projection on this file system", flush=True)
    sys.path.insert(0, str(ROOT))
    from romarr import handheld_projection  # noqa: PLC0415
    from romarr.handheld_sync import hardlinks_work  # noqa: PLC0415

    source = root / "projection-library" / "gba" / "Proof (World).gba"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"ROMarr platform proof\n" * 64)
    target = root / "projection-device"
    target.mkdir(parents=True, exist_ok=True)
    dest = target / "gba" / source.name
    try:
        # The projection's own staging folder, exactly as apply_roms uses it.
        stage = handheld_projection.stage_dir(target)
        how = handheld_projection._link(source, dest, target, stage)  # noqa: SLF001
    except OSError as err:
        check("a ROM is placed in a device folder", False, f"{err.__class__.__name__}: {err}")
        return
    check("a ROM is placed in a device folder", dest.read_bytes() == source.read_bytes(), how)
    check("nothing is left in the staging folder", not any(stage.iterdir()))
    check("the health check agrees with what happened",
          hardlinks_work(target) == (how == "link"), f"hardlinks_work={hardlinks_work(target)}")


def install_starter_pack(server: Server) -> list[str]:
    """Install the starter plugins the way an operator does, from Settings."""
    sys.path.insert(0, str(ROOT))
    from romarr import preinstalled_plugins  # noqa: PLC0415

    wanted = [slug for slug, _, _ in preinstalled_plugins.DEFAULT_PLUGINS]
    status, reply = server.call("POST", "/api/v1/hub/starter-pack", {}, timeout=600)
    results = reply.get("results") if isinstance(reply.get("results"), dict) else {}
    for slug in wanted:
        outcome = str(results.get(slug, "missing"))
        check(f"the starter pack installs the {slug} plugin",
              outcome in {"installed", "present", "offered", "repaired"}, outcome)
    check("the starter pack reports success", status == 200 and reply.get("ok") is True,
          f"HTTP {status} {reply.get('error') or ''}".strip())
    try:
        state = json.loads((server.hub_home / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    return sorted(state)


IMPORT_PROBE = (
    "import importlib, sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "module, _, name = sys.argv[2].partition(':')\n"
    "obj = importlib.import_module(module)\n"
    "obj = getattr(obj, name) if name else obj\n"
    "print(getattr(obj, '__name__', type(obj).__name__))\n"
)


class _NoNetwork:
    """A fetcher that refuses everything: the handshake needs no network."""

    def __getattr__(self, name):
        def refuse(*_args, **_kwargs):
            raise RuntimeError("the platform proof allows no plugin network traffic")
        return refuse


def prove_plugins(server: Server) -> None:
    print("ROM Hub plugins", flush=True)
    try:
        from rom_hub import registry as hub_registry  # noqa: PLC0415
        from rom_hub.broker.host import PluginProcess  # noqa: PLC0415
    except Exception as err:  # noqa: BLE001
        check("ROM Hub is installed", False, f"{err.__class__.__name__}: {err}")
        return
    check("ROM Hub is installed", True)
    linux = sys.platform.startswith("linux")
    installed = install_starter_pack(server)
    if not installed:
        print(server.tail(), flush=True)
        return
    os.environ["ROM_HUB_HOME"] = str(server.hub_home)
    reg = hub_registry.Registry(server.hub_home)
    for plugin in reg.installed():
        slug = plugin.slug
        try:
            with PluginProcess(plugin.path, plugin.manifest, dict(plugin.config or {}),
                               _NoNetwork(), timeout=60,
                               allow_unsandboxed=not linux) as proc:
                confined = proc.sandboxed
                reason = proc.sandbox_reason
        except Exception as err:  # noqa: BLE001
            check(f"{slug}: the plugin process starts and answers the handshake", False,
                  f"{err.__class__.__name__}: {err}")
            continue
        if linux:
            check(f"{slug}: starts confined by seccomp", confined, reason)
        else:
            check(f"{slug}: starts (unconfined on this OS, as documented)", True, reason)
        for capability, entrypoint in sorted(plugin.manifest.capabilities.items()):
            done = subprocess.run(  # noqa: S603
                [sys.executable, "-c", IMPORT_PROBE, str(plugin.path), entrypoint],
                cwd=plugin.path, capture_output=True, text=True, timeout=120,
                env={**os.environ, "PYTHONUTF8": "1"})
            last = (done.stderr.strip().splitlines() or [""])[-1]
            check(f"{slug}: {capability} loads ({entrypoint})", done.returncode == 0, last)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--plugins", action="store_true",
                        help="also install the starter plugins and load each one")
    parser.add_argument("--keep", action="store_true", help="keep the data folder afterwards")
    args = parser.parse_args()

    root = Path(tempfile.mkdtemp(prefix="romarr platform proof "))
    print(f"ROMarr platform proof on {sys.platform} / Python {sys.version.split()[0]}")
    print(f"data folder: {root}", flush=True)
    server = Server(root)
    try:
        server.start()
        check("ROMarr starts and reports healthy", True, server.base)
        prove_features(server)
        prove_handheld_projection(root)
        if args.plugins:
            prove_plugins(server)
    except Exception as err:  # noqa: BLE001
        check("the proof ran to the end", False, f"{err.__class__.__name__}: {err}")
    finally:
        server.stop()
        if FAILURES:
            print("--- server log (tail) ---")
            print(server.tail())
        if not args.keep:
            shutil.rmtree(root, ignore_errors=True)
    print(f"{len(FAILURES)} failed" + (f": {', '.join(FAILURES)}" if FAILURES else ""))
    return len(FAILURES)


if __name__ == "__main__":
    sys.exit(main())
