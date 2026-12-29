"""Run ROMarr's own RomM clients against a real RomM and report what broke.

The unit tests prove ROMarr agrees with the RomM responses we recorded. They
cannot notice RomM changing under us, and RomM ships an alpha, a beta or a
stable build most weeks. This script is the other half: it drives the same
client code the app uses (``clients.Romm``, the Handheld Sync
``handheld_romm.RommApi``, the soundtrack ``soundtracks.RommApi`` and
rom-hub's ``RommClient``) against a live, throwaway RomM started by
``start_romm.sh``, and writes a JSON report plus a Markdown summary.

    python scripts/romm_contract/contract.py --url http://127.0.0.1:8089 \
        --expect-version 5.5.2 --report report.json --summary summary.md

Every check is one call ROMarr really makes. A check marked optional covers a
RomM feature that older RomM builds never had; it may report "skipped" but
must not report "failed". The exit status is 1 when a required check failed.
"""
from __future__ import annotations

import argparse
import json
import secrets
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import requests  # noqa: E402

from romarr import handheld_romm, soundtracks  # noqa: E402
from romarr.clients import Romm, RommConfig  # noqa: E402

#: What start_romm.sh seeds. Kept here as well so the two can be read together.
SEEDED_ROMS = {"nes": "Contract Test Game (USA).nes",
               "gba": "Another Contract Game (USA).gba"}
SEEDED_FIRMWARE = ("gba", "gba_bios.bin")
SCAN_TIMEOUT = 300


class Skip(Exception):
    """The RomM under test does not have this feature at all."""


class Contract:
    def __init__(self, base_url: str, expect_version: str = ""):
        self.base = base_url.rstrip("/")
        self.expect_version = expect_version
        self.username = "romarrcontract"
        self.password = "Rc-" + secrets.token_hex(12)
        self.results: list[dict] = []
        self.romm: Romm | None = None
        self.rom_ids: dict[str, int] = {}
        self.collection_id: int | None = None

    # ------------------------------------------------------------ harness --
    def check(self, name: str, fn: Callable[[], object], *, optional: bool = False,
              needs: tuple[str, ...] = ()) -> None:
        failed = [n for n in needs if self._status(n) != "passed"]
        if failed:
            self.results.append({"name": name, "status": "skipped", "optional": optional,
                                 "detail": "needs " + ", ".join(failed)})
            return
        started = time.monotonic()
        try:
            detail = fn()
            status = "passed"
        except Skip as why:
            status, detail = "skipped", str(why)
        except Exception as err:  # noqa: BLE001 - the report is the point
            status = "failed"
            detail = f"{err.__class__.__name__}: {err}"
            tb = traceback.format_exc(limit=4)
            detail += "\n" + tb[-1500:]
        self.results.append({"name": name, "status": status, "optional": optional,
                             "seconds": round(time.monotonic() - started, 2),
                             "detail": "" if detail is None else str(detail)[:2000]})
        print(f"[{status:7}] {name}: {str(detail or '').splitlines()[0][:160] if detail else ''}",
              flush=True)

    def _status(self, name: str) -> str:
        for row in self.results:
            if row["name"] == name:
                return row["status"]
        return "missing"

    # ------------------------------------------------------------- checks --
    def heartbeat(self):
        reply = requests.get(self.base + "/api/heartbeat", timeout=15)
        reply.raise_for_status()
        version = (reply.json().get("SYSTEM") or {}).get("VERSION") or ""
        if self.expect_version and self.expect_version not in ("nightly", "latest", "develop"):
            if version.lstrip("v") != self.expect_version.lstrip("v"):
                raise AssertionError(f"RomM says {version!r}, expected {self.expect_version!r}")
        return version

    def create_admin(self):
        body = {"username": self.username, "email": "contract@romarr.invalid",
                "password": self.password, "role": "admin"}
        # The setup wizard is a browser flow: RomM's CSRF middleware wants the
        # `romm_csrftoken` cookie it hands out echoed back in a header.
        session = requests.Session()
        session.get(self.base + "/api/heartbeat", timeout=15)
        csrf = session.cookies.get("romm_csrftoken") or ""
        headers = {"x-csrftoken": csrf} if csrf else {}
        reply = session.post(self.base + "/api/users", json=body, headers=headers, timeout=30)
        if reply.status_code == 422:
            # Older RomM took these as query parameters.
            reply = session.post(self.base + "/api/users", params=body, headers=headers, timeout=30)
        if reply.status_code not in (200, 201):
            raise AssertionError(f"POST /api/users answered {reply.status_code}: {reply.text[:300]}")
        return f"admin created ({reply.status_code})"

    def login(self):
        self.romm = Romm(RommConfig(base_url=self.base, username=self.username,
                                    password=self.password, timeout=60))
        token = self.romm.token()
        if not token:
            raise AssertionError("the password grant returned no token")
        return "token issued"

    def write_token(self):
        assert self.romm is not None
        if not self.romm.write_token():
            raise AssertionError("RomM refused the write-scoped token ROMarr asks for")
        return "write token issued"

    def reachable(self):
        assert self.romm is not None
        if not self.romm.reachable():
            raise AssertionError("Romm.reachable() is False")

    def rescan_and_wait(self):
        assert self.romm is not None
        accepted = self.romm.rescan()
        if not accepted:
            raise AssertionError("Romm.rescan() was refused")
        deadline = time.monotonic() + SCAN_TIMEOUT
        count = 0
        last_reason = ""
        while time.monotonic() < deadline:
            count = self.romm.count()
            if count >= len(SEEDED_ROMS):
                # Wait until RomM finishes attaching file rows to every scanned ROM;
                # returning as soon as the ROM rows appear races /content/ downloads
                # (RomM answers 404 "No files found for ROM <id>") and soundtrack moves.
                try:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        break
                    resp = requests.get(
                        f"{self.base}/api/roms",
                        params={"limit": max(10, len(SEEDED_ROMS)), "with_files": "true"},
                        headers=self.romm._headers(),
                        timeout=min(30.0, rem),
                    )
                    payload = resp.json() if resp.ok else None
                    items = payload.get("items") if isinstance(payload, dict) else payload
                    if not isinstance(items, list) or len(items) < len(SEEDED_ROMS):
                        last_reason = f"/api/roms status={resp.status_code} items={type(items).__name__}"
                    else:
                        if all(item.get("files") for item in items):
                            if time.monotonic() <= deadline:
                                return f"scan found {count} ROMs"
                            break
                        # RomM 5.4.x ignores `with_files=true` on the list
                        # endpoint and may leave `files` empty for single-file
                        # ROMs on /api/roms/{id}. Verify each ROM is actually
                        # downloadable via /content/ within the remaining budget.
                        from urllib.parse import quote
                        ready = True
                        for item in items:
                            rem = deadline - time.monotonic()
                            if rem <= 0:
                                ready = False
                                last_reason = "deadline exceeded before detail check"
                                break
                            rom_id = item.get("id")
                            if rom_id is None:
                                ready = False
                                last_reason = "item missing id"
                                break
                            detail_resp = requests.get(
                                f"{self.base}/api/roms/{rom_id}",
                                headers=self.romm._headers(),
                                timeout=min(30.0, rem),
                            )
                            detail = detail_resp.json() if detail_resp.ok else {}
                            if not isinstance(detail, dict):
                                ready = False
                                last_reason = f"/api/roms/{rom_id} status={detail_resp.status_code}"
                                break
                            if detail.get("files"):
                                continue
                            fs_name = str(detail.get("fs_name") or item.get("fs_name") or "").strip()
                            rem = deadline - time.monotonic()
                            if not fs_name or rem <= 0:
                                ready = False
                                last_reason = f"rom {rom_id} missing fs_name or deadline exceeded"
                                break
                            with requests.get(
                                f"{self.base}/api/roms/{rom_id}/content/{quote(fs_name, safe='')}",
                                headers=self.romm._headers(),
                                stream=True,
                                timeout=min(30.0, rem),
                            ) as probe:
                                if probe.status_code not in (200, 206):
                                    ready = False
                                    last_reason = f"/content/ rom {rom_id} status={probe.status_code}"
                                    break
                        if ready and time.monotonic() <= deadline:
                            return f"scan found {count} ROMs"
                except Exception as exc:
                    last_reason = f"{exc.__class__.__name__}: {exc}"
            time.sleep(3)
        suffix = f" ({last_reason})" if last_reason else ""
        raise AssertionError(f"after {SCAN_TIMEOUT}s RomM lists {count} ROMs, "
                             f"expected {len(SEEDED_ROMS)}{suffix}")

    def platform_rescan(self):
        assert self.romm is not None
        # A per-platform rescan is what every import sends. A 409 (another scan
        # running) is deferred by the client and still counts as accepted.
        if not self.romm.rescan("nes"):
            raise AssertionError("Romm.rescan('nes') was refused")

    def counts(self):
        assert self.romm is not None
        got = self.romm.counts()
        if got.get("total", 0) < len(SEEDED_ROMS):
            raise AssertionError(f"counts() = {got}")
        return json.dumps(got)

    def fingerprint(self):
        assert self.romm is not None
        marks = self.romm.fingerprint()
        if not marks or marks[0][0] in (None, 0):
            raise AssertionError(f"fingerprint() = {marks}")
        return str(marks)

    def platforms(self):
        assert self.romm is not None
        slugs = {row["slug"] for row in self.romm.platforms()}
        missing = set(SEEDED_ROMS) - slugs
        if missing:
            raise AssertionError(f"platforms() lacks {sorted(missing)}; has {sorted(slugs)}")
        bound = {row["slug"] for row in self.romm.platform_bindings()}
        if set(SEEDED_ROMS) - bound:
            raise AssertionError(f"platform_bindings() = {sorted(bound)}")
        return ", ".join(sorted(slugs))

    def games(self):
        assert self.romm is not None
        rows = self.romm.games(limit=10)
        if len(rows) < len(SEEDED_ROMS):
            raise AssertionError(f"games() returned {len(rows)} rows")
        titles = sorted(str(getattr(row, "title", "") or getattr(row, "name", "")) for row in rows)
        if not all(titles):
            raise AssertionError(f"games() rows without a title: {rows}")
        return ", ".join(titles)

    def hashes(self):
        assert self.romm is not None
        rows, seen = self.romm.hashes(limit=50)
        if seen < len(SEEDED_ROMS):
            raise AssertionError(f"hashes() saw {seen} rows")
        if not rows:
            raise AssertionError("hashes() returned no SHA-1 for the seeded files")
        return f"{len(rows)} hashed of {seen}"

    def friend_page(self):
        assert self.romm is not None
        page = self.romm.friend_page(limit=10)
        names = {row["filename"]: row for row in page["items"]}
        for platform, filename in SEEDED_ROMS.items():
            row = names.get(filename)
            if not row:
                raise AssertionError(f"friend_page() lacks {filename}; has {sorted(names)}")
            if row["platform"] != platform:
                raise AssertionError(f"{filename} reports platform {row['platform']!r}")
            if not row["downloadable"]:
                raise AssertionError(f"{filename} is not downloadable: {row}")
            self.rom_ids[platform] = int(row["rom_id"])
        filtered = self.romm.friend_page(limit=10, platform="nes")
        if [r["filename"] for r in filtered["items"]] != [SEEDED_ROMS["nes"]]:
            raise AssertionError(f"platform filter returned {filtered['items']}")
        found = self.romm.friend_page(limit=10, q="Another Contract")
        if SEEDED_ROMS["gba"] not in [r["filename"] for r in found["items"]]:
            raise AssertionError(f"search_term returned {found['items']}")
        return f"total {page['total']}"

    def friend_rom(self):
        assert self.romm is not None
        rom_id = str(self.rom_ids["nes"])
        row = self.romm.friend_rom(rom_id)
        if row["filename"] != SEEDED_ROMS["nes"] or not row["sha1"]:
            raise AssertionError(f"friend_rom() = {row}")
        return row["sha1"]

    def download(self):
        """ROMarr builds /api/roms/{id}/content/{name} links for friends and players."""
        from urllib.parse import quote
        assert self.romm is not None
        rom_id = self.rom_ids["nes"]
        name = SEEDED_ROMS["nes"]
        reply = requests.get(f"{self.base}/api/roms/{rom_id}/content/{quote(name, safe='')}",
                             headers=self.romm._headers(), timeout=60)
        if reply.status_code != 200 or not reply.content.startswith(b"NES"):
            raise AssertionError(f"content download answered {reply.status_code}, "
                                 f"{len(reply.content)} bytes")
        return f"{len(reply.content)} bytes"

    def _handheld(self) -> handheld_romm.RommApi:
        """The client exactly as Handheld Sync builds it: from ROMarr's RomM."""
        assert self.romm is not None

        class Service:  # the only attribute from_service reads
            romm = self.romm

        return handheld_romm.from_service(Service(), {})

    def handheld_version(self):
        version = self._handheld().version()
        if not version:
            raise AssertionError("RommApi.version() is empty")
        return version

    def handheld_library(self):
        api = self._handheld()
        platforms = api.platforms()
        ids = [int(p["id"]) for p in platforms if p.get("slug") in SEEDED_ROMS]
        roms = api.roms(platform_ids=ids)
        names = {r.get("fs_name") for r in roms}
        if set(SEEDED_ROMS.values()) - names:
            raise AssertionError(f"RommApi.roms() returned {sorted(n for n in names if n)}")
        return f"{len(platforms)} platforms, {len(roms)} roms"

    def handheld_firmware(self):
        api = self._handheld()
        firmware = api.firmware()
        names = {f.get("file_name") for f in firmware}
        if SEEDED_FIRMWARE[1] not in names:
            raise AssertionError(f"RommApi.firmware() returned {sorted(n for n in names if n)}")
        entry = next(f for f in firmware if f.get("file_name") == SEEDED_FIRMWARE[1])
        data = api.firmware_bytes(entry)
        if data != b"ROMarr contract gba bios":
            raise AssertionError(f"firmware_bytes() returned {len(data)} unexpected bytes")
        return f"{len(firmware)} firmware files"

    def handheld_collections(self):
        api = self._handheld()
        created = api.create_collection("ROMarr contract", "made by the RomM contract check")
        self.collection_id = int(created["id"])
        added = api.add_to_collection(self.collection_id, list(self.rom_ids.values()))
        listed = api.collections()
        mine = [c for c in listed if int(c.get("id") or 0) == self.collection_id]
        if not mine:
            raise AssertionError(f"collections() lacks the new collection; has {listed}")
        return f"collection {self.collection_id}, added {added}"

    def _sound_api(self) -> soundtracks.RommApi:
        """The client exactly as app.py builds it for soundtrack uploads."""
        assert self.romm is not None
        return soundtracks.RommApi(self.base, self.romm.write_token)

    def soundtrack_round_trip(self):
        api = self._sound_api()
        rom_id = str(self.rom_ids["nes"])
        if api.rom(rom_id).get("id") != int(rom_id):
            raise AssertionError("soundtracks RommApi.rom() returned another ROM")
        try:
            before = api.tracks(rom_id)
        except soundtracks.RommError as err:
            if "404" in str(err) or "405" in str(err):
                raise Skip("this RomM has no soundtrack endpoints") from err
            raise
        with tempfile.TemporaryDirectory() as tmp:
            track = Path(tmp) / "01 - Contract Theme.mp3"
            payload = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 512
            track.write_bytes(payload)
            api.upload(rom_id, track.name, str(track), track.stat().st_size)
        after = api.tracks(rom_id)
        mine = [t for t in after if t.get("file_name") == "01 - Contract Theme.mp3"]
        if len(after) != len(before) + 1 or not mine:
            raise AssertionError(f"tracks() after upload = {after}")
        file_id = str(mine[0].get("file_id") or mine[0].get("id"))
        data = b"".join(api.iter_track(rom_id, file_id, "01 - Contract Theme.mp3"))
        if data != payload:
            raise AssertionError(f"downloaded track is {len(data)} bytes, uploaded {len(payload)}")
        if not api.delete_track(rom_id, file_id):
            raise AssertionError("delete_track() refused")
        if api.tracks(rom_id) != before:
            raise AssertionError("the track is still listed after delete_track()")
        return "upload, list, download, delete"

    def soundtrack_listing(self):
        api = self._sound_api()
        rows = 0
        for row in api.roms_with_files():
            rows += 1
            if "files" not in row:
                raise AssertionError(f"with_files=true rows have no files: {sorted(row)[:20]}")
        if rows < len(SEEDED_ROMS):
            raise AssertionError(f"roms_with_files() yielded {rows} rows")
        return f"{rows} rows"

    def rom_hub_client(self):
        try:
            from rom_hub.backends.romm.client import RommClient
        except ImportError as err:
            raise Skip("rom-hub is not installed here") from err
        with RommClient(self.base, self.username, self.password, timeout=60) as hub:
            hub.authenticate()
            sources = hub.metadata_sources()
            platform_id = hub.platform_id("nes")
            roms = hub.list_roms(platform_id)
            if SEEDED_ROMS["nes"] not in {r.get("fs_name") for r in roms}:
                raise AssertionError(f"rom-hub list_roms() = {[r.get('fs_name') for r in roms]}")
            rom = hub.get_rom(int(roms[0]["id"]))
            gba = hub.platform_id("gba")
            firmware = hub.list_firmware(gba)
            if SEEDED_FIRMWARE[1] not in {f.get("file_name") for f in firmware}:
                raise AssertionError("rom-hub list_firmware() lacks the seeded BIOS")
            hub.list_collections()
            col = hub.ensure_collection("ROMarr contract via rom-hub")
            hub.add_to_collection(col, [int(rom["id"])])
        return f"{len(sources)} metadata flags, rom {rom.get('id')}"

    # --------------------------------------------------------------- run --
    def run(self) -> None:
        self.check("heartbeat reports the expected version", self.heartbeat)
        self.check("first admin can be created", self.create_admin, needs=("heartbeat reports the expected version",))
        self.check("password grant (Romm.token)", self.login, needs=("first admin can be created",))
        login = ("password grant (Romm.token)",)
        self.check("write-scoped token (Romm.write_token)", self.write_token, needs=login)
        self.check("Romm.reachable", self.reachable, needs=login)
        self.check("library rescan finds the seeded ROMs", self.rescan_and_wait, needs=login)
        scanned = ("library rescan finds the seeded ROMs",)
        self.check("per-platform rescan after an import", self.platform_rescan, needs=scanned)
        self.check("Romm.counts", self.counts, needs=scanned)
        self.check("Romm.fingerprint", self.fingerprint, needs=scanned)
        self.check("Romm.platforms and platform_bindings", self.platforms, needs=scanned)
        self.check("Romm.games (poster shelf)", self.games, needs=scanned)
        self.check("Romm.hashes (dump matching)", self.hashes, needs=scanned)
        self.check("Romm.friend_page (friends library)", self.friend_page, needs=scanned)
        friends = ("Romm.friend_page (friends library)",)
        self.check("Romm.friend_rom", self.friend_rom, needs=friends)
        self.check("ROM content download link", self.download, needs=friends)
        self.check("Handheld Sync: version", self.handheld_version, needs=login)
        self.check("Handheld Sync: platforms and roms", self.handheld_library, needs=scanned)
        self.check("Handheld Sync: firmware list and download", self.handheld_firmware, needs=scanned)
        self.check("Handheld Sync: create and fill a collection", self.handheld_collections, needs=friends)
        self.check("rom-hub RommClient", self.rom_hub_client, needs=scanned)
        self.check("Soundtracks: library listing with files", self.soundtrack_listing, needs=scanned)
        # Last on purpose: RomM moves a ROM into a folder of its own when it
        # gets a soundtrack, which changes the names the checks above expect.
        self.check("Soundtracks: upload, list, download, delete", self.soundtrack_round_trip,
                   optional=True, needs=friends)

    @property
    def failed(self) -> list[dict]:
        return [r for r in self.results if r["status"] == "failed"
                or (r["status"] == "skipped" and not r["optional"] and r["detail"].startswith("needs"))]


def summary_markdown(contract: Contract, version: str, label: str) -> str:
    icon = {"passed": "✅", "failed": "❌", "skipped": "⏭️"}
    lines = [f"### RomM {version or '?'} ({label})", "",
             "| Check | Result | Detail |", "|---|---|---|"]
    for row in contract.results:
        detail = (row["detail"] or "").splitlines()[0][:140].replace("|", "\\|") if row["detail"] else ""
        lines.append(f"| {row['name']} | {icon.get(row['status'], row['status'])} {row['status']} | {detail} |")
    passed = sum(r["status"] == "passed" for r in contract.results)
    lines += ["", f"{passed} of {len(contract.results)} checks passed, "
              f"{len(contract.failed)} blocking failure(s)."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", required=True)
    parser.add_argument("--expect-version", default="")
    parser.add_argument("--label", default="", help="channel label for the summary, e.g. stable")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--summary", type=Path)
    args = parser.parse_args(argv)

    contract = Contract(args.url, args.expect_version)
    contract.run()
    version = next((r["detail"] for r in contract.results
                    if r["name"] == "heartbeat reports the expected version" and r["status"] == "passed"),
                   args.expect_version)
    report = {"romm_version": version, "requested": args.expect_version, "label": args.label,
              "ok": not contract.failed, "checks": contract.results}
    if args.report:
        args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    text = summary_markdown(contract, version, args.label or args.expect_version)
    if args.summary:
        args.summary.write_text(text, encoding="utf-8")
    print(text)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
