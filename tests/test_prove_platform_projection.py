"""The platform proof's Handheld Sync step runs against the real projection code."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_proof():
    """Import scripts/prove_platform.py as a module without running it."""
    spec = importlib.util.spec_from_file_location("prove_platform", ROOT / "scripts" / "prove_platform.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_projection_proof_matches_the_projection_code(tmp_path):
    """A signature change in handheld_projection._link must not silently break
    the cross-platform proof, which no other test runs."""
    proof = load_proof()
    proof.FAILURES.clear()
    proof.prove_handheld_projection(tmp_path)
    assert proof.FAILURES == []
    placed = tmp_path / "projection-device" / "gba" / "Proof (World).gba"
    assert placed.read_bytes() == (tmp_path / "projection-library" / "gba" / "Proof (World).gba").read_bytes()
