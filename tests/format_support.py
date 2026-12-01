"""Synthetic fixtures for the conversion tests. No real ROM is ever used.

`FakeService` stands in for a Compressatorium container: it "compresses" a
source by wrapping its bytes in a zlib container and "restores" it by
unwrapping, so a round trip is exact -- unless a test asks it to misbehave.
The HTTP contract itself is covered against the real service in deployment;
what these tests pin is ROMarr's own decisions around it.
"""

from __future__ import annotations

import json
import random
import zlib
from pathlib import Path

from romarr.compressatorium import COMPLETED, FAILED, JobResult

MAGIC = b"FAKECONTAINER1"

CREATE_EXT = {
    "createcd": ".chd", "createdvd": ".chd", "dolphin_rvz": ".rvz",
    "dolphin_wia": ".wia", "dolphin_gcz": ".gcz", "cso_compress": ".cso",
    "zso_compress": ".zso", "jwud_compress": ".wux", "romz_7z": ".7z",
    "romz_zip": ".zip", "zar_compress": ".zar", "xiso_rewrite": ".iso",
    "z3ds_compress": None, "nsz_compress": None,
}
Z3DS = {".cci": ".zcci", ".3ds": ".zcci", ".cia": ".zcia", ".cxi": ".zcxi"}
NSZ = {".nsp": ".nsz", ".xci": ".xcz"}


def blob(seed: str, size: int = 4096) -> bytes:
    """Deterministic fake game data."""
    return random.Random(seed).randbytes(size)


def write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def make_cue_set(folder: Path, name: str, tracks: int = 2, *,
                 sbi: bool = False, extras: bool = False) -> Path:
    """`name.cue` naming `tracks` bin files; returns the cue."""
    lines = []
    for n in range(1, tracks + 1):
        bin_name = f"{name} (Track {n}).bin"
        write(folder / bin_name, blob(f"{name}{n}", 2352 * 3))
        mode = "MODE2/2352" if n == 1 else "AUDIO"
        lines += [f'FILE "{bin_name}" BINARY', f"  TRACK {n:02d} {mode}",
                  "    INDEX 01 00:00:00"]
    cue = write(folder / f"{name}.cue", ("\n".join(lines) + "\n").encode())
    if sbi:
        write(folder / f"{name}.sbi", b"SBI-DATA")
    if extras:
        write(folder / f"{name}.srm", b"SAVE")
        write(folder / f"{name}.nfo", b"INFO")
        write(folder / f"{name}.jpg", b"ART")
    return cue


def make_gdi_set(folder: Path, name: str) -> Path:
    write(folder / "track01.bin", blob("t1", 2352 * 2))
    write(folder / "track02.raw", blob("t2", 2352 * 2))
    gdi = write(folder / f"{name}.gdi",
                b'2\n1 0 4 2352 track01.bin 0\n2 600 0 2352 "track02.raw" 0\n')
    return gdi


def make_iso(folder: Path, name: str, size: int = 8192, sparse: bool = False) -> Path:
    path = folder / f"{name}.iso"
    if sparse:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as handle:
            handle.truncate(size)
        return path
    return write(path, blob(name, size))


class FakeService:
    """A stand-in conversion service that records every call."""

    def __init__(self, *, version: str = "4.5.2", tools=None,
                 corrupt_restore: bool = False, fail_modes=(),
                 fail_restore: bool = False, reachable: bool = True,
                 on_create=None, list_tools: bool = True):
        self.version = version
        self.tools = (frozenset(tools) if tools is not None else
                      frozenset({"chdman", "dolphin", "cso", "z3ds", "nsz", "jwud",
                                 "romz", "rom_converto", "xiso"}))
        self.list_tools = list_tools
        self.corrupt_restore = corrupt_restore
        self.fail_modes = set(fail_modes)
        self.fail_restore = fail_restore
        self.is_reachable = reachable
        self.on_create = on_create
        self.calls: list[dict] = []
        self.jobs: dict[str, JobResult] = {}

    # ------------------------------------------------------- the client --
    configured = True

    def reachable(self) -> bool:
        return self.is_reachable

    def health(self) -> dict:
        return {"ok": True, "status": "ok", "version": self.version}

    def available_tools(self):
        return self.tools if self.list_tools else None

    def submit_job(self, *, file_path: str, mode: str, output_dir=None,
                   duplicate_action: str = "skip", delete_on_verify: bool = False,
                   compression=None) -> JobResult:
        self.calls.append({"file": file_path, "mode": mode, "out": output_dir,
                           "delete_on_verify": delete_on_verify})
        job_id = f"job{len(self.calls)}"
        if mode in self.fail_modes or (self.fail_restore and mode not in CREATE_EXT):
            self.jobs[job_id] = JobResult(job_id, FAILED, file_path, mode,
                                          error="tool exploded")
            return self.jobs[job_id]
        if mode in CREATE_EXT:
            out = self._create(Path(file_path), mode, Path(output_dir))
        else:
            out = self._restore(Path(file_path), Path(output_dir))
        self.jobs[job_id] = JobResult(job_id, COMPLETED, file_path, mode,
                                      output_path=str(out))
        return JobResult(job_id, "queued")

    def wait_for_jobs(self, job_ids, *, timeout=0, poll_interval=0):
        return {j: self.jobs[j] for j in job_ids}

    # ------------------------------------------------------- the engine --
    def _source_bytes(self, source: Path) -> tuple[bytes, list[str]]:
        if source.suffix.lower() == ".cue":
            names = [line.split('"')[1] for line in source.read_text().splitlines()
                     if line.strip().upper().startswith("FILE")]
            return b"".join((source.parent / n).read_bytes() for n in names), names
        if source.suffix.lower() == ".gdi":
            rows = source.read_text().splitlines()[1:]
            names = [r.split('"')[1] if '"' in r else r.split()[4] for r in rows]
            return b"".join((source.parent / n).read_bytes() for n in names), names
        return source.read_bytes(), [source.name]

    def _create(self, source: Path, mode: str, out_dir: Path) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        ext = CREATE_EXT[mode]
        if ext is None:
            ext = (Z3DS if mode == "z3ds_compress" else NSZ)[source.suffix.lower()]
        data, names = self._source_bytes(source)
        out = out_dir / (source.stem + ext)
        out.write_bytes(MAGIC + json.dumps({"stem": source.stem, "src": source.name,
                                            "cue": source.suffix.lower() == ".cue"}
                                           ).encode() + b"\n" + zlib.compress(data))
        if self.on_create:
            self.on_create(source, out)
        return out

    def _restore(self, container: Path, out_dir: Path) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        raw = container.read_bytes()
        header, _, body = raw[len(MAGIC):].partition(b"\n")
        meta = json.loads(header)
        data = bytearray(zlib.decompress(body))
        if self.corrupt_restore:
            data[len(data) // 2] ^= 0xFF
        if meta["cue"]:
            (out_dir / f"{meta['stem']}.bin").write_bytes(bytes(data))
            (out_dir / f"{meta['stem']}.cue").write_text(
                f'FILE "{meta["stem"]}.bin" BINARY\n  TRACK 01 MODE2/2352\n'
                "    INDEX 01 00:00:00\n")
            return out_dir
        out = out_dir / meta["src"]
        out.write_bytes(bytes(data))
        return out
