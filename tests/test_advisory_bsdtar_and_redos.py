"""Regression tests for GHSA-2j8r-q4gc-xfjv (bsdtar option injection) and
GHSA-4jwc-vjvm-xhv2 (quadratic ReDoS in _strip_brackets and _connector)."""

from pathlib import Path
import subprocess
import time
from types import SimpleNamespace

from romarr.game_packages import release_parts, title_before_parts
from romarr.library import _BsdtarSource, bsdtar_pattern, is_safe_name
from romarr.selection import _BRACKET_GROUP_RE, _normalise, _strip_brackets
from romarr import sniff


def _legacy_strip_brackets(text: str) -> str:
    stripped = text
    while True:
        updated = _BRACKET_GROUP_RE.sub(" ", stripped)
        if updated == stripped:
            break
        stripped = updated
    return stripped if _normalise(stripped) else text


def test_bsdtar_extract_command_terminates_options_before_member(tmp_path):
    """GHSA-2j8r-q4gc-xfjv: `--` must precede archive member names in bsdtar."""
    archive = tmp_path / "crafted.7z"
    archive.write_bytes(b"")
    src = _BsdtarSource(archive, "/usr/bin/bsdtar")
    member = "--use-compress-program=touch PWNED"
    cmd = src._extract_command(member)
    assert cmd == ["/usr/bin/bsdtar", "-xOf", str(archive), "--", bsdtar_pattern(member)]


def test_sniff_bsdtar_terminates_options_before_member(tmp_path, monkeypatch):
    """GHSA-2j8r-q4gc-xfjv: archive sniffer passes `--` before member pattern."""
    archive = tmp_path / "crafted.7z"
    archive.write_bytes(b"")
    member = "--use-compress-program=touch PWNED"
    seen_popen: list[list[str]] = []

    monkeypatch.setattr("romarr.library.bsdtar_path", lambda: "/usr/bin/bsdtar")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=0, stdout=member + "\n"),
    )

    class _FakeStdout:
        def read(self, _n):
            return b""

        def close(self):
            pass

    class _FakeProc:
        def __init__(self, args, **_kw):
            seen_popen.append(list(args))
            self.stdout = _FakeStdout()

        def kill(self):
            pass

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(subprocess, "Popen", _FakeProc)
    sniff._identify_via_bsdtar(archive)
    assert seen_popen == [["/usr/bin/bsdtar", "-xOf", str(archive), "--", bsdtar_pattern(member)]]


def test_is_safe_name_rejects_leading_dash(tmp_path):
    """Defense in depth: archive members beginning with '-' are rejected."""
    assert not is_safe_name("--use-compress-program=sh", tmp_path)
    assert not is_safe_name("-evil.bin", tmp_path)
    assert is_safe_name("subdir/Game (USA) - Disc 1.chd", tmp_path)


def test_strip_brackets_matches_legacy_semantics_and_scales_linearly():
    """GHSA-4jwc-vjvm-xhv2: O(n) _strip_brackets preserves years & braces and avoids ReDoS."""
    cases = [
        "Doom (2016) [USA] {Rev 1}",
        "Legend of Zelda, The (USA) ((Rev A)) [!] {verified}",
        "Game ((2016)) [v1.2]",
        "Game ([2016])",
        "Game (foo [bar) baz]",
        "(Only Bracketed)",
        "Super Mario 64 (1996) (USA)",
    ]
    for sample in cases:
        assert _strip_brackets(sample) == _legacy_strip_brackets(sample), sample

    evil = "Probe Game " + "(" * 16000 + "Z" + ")" * 16000
    t0 = time.perf_counter()
    got = _strip_brackets(evil)
    elapsed = time.perf_counter() - t0
    assert got.strip() == "Probe Game"
    assert elapsed < 0.5, f"_strip_brackets took {elapsed:.3f}s on 32KB nested brackets"


def test_game_packages_connector_scales_linearly_and_preserves_long_titles():
    """GHSA-4jwc-vjvm-xhv2: release_parts & title_before_parts run in O(n) time."""
    long_prefix = "A" * 200
    assert title_before_parts(f"{long_prefix} + all 3 DLC") == long_prefix
    assert title_before_parts("Cyberpunk 2077 + Update 2.1 + Phantom Liberty DLC") == "Cyberpunk 2077"

    evil = "Probe Game" + " update" * 8000
    t0 = time.perf_counter()
    parts = release_parts(evil, "Probe Game")
    elapsed = time.perf_counter() - t0
    assert parts == frozenset({"update"})
    assert elapsed < 0.5, f"release_parts took {elapsed:.3f}s on 56KB repeated markers"
