"""Exercise the actual share-link CLI and its native Android parser offline."""
import os
from pathlib import Path
from shutil import which
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "desktop/android/app/src/main/java/org/romarr/android"


def cli(origin):
    return subprocess.run([sys.executable, str(ROOT / "scripts/android_pairing_link.py"), origin],
                          check=True, text=True, capture_output=True, timeout=5).stdout.strip()


def test_user_cli_outputs_address_only():
    assert cli("https://ROMarr.Example.org:443/") == (
        "romarr://pair?server=https%3A%2F%2Fromarr.example.org")
    assert cli("https://romarr.example.org:8443").endswith("example.org%3A8443")
    with pytest.raises(subprocess.CalledProcessError):
        cli("http://romarr.example.org")


def test_native_parser_reads_cli_link(tmp_path):
    java = which("java")
    if java is None:
        if os.environ.get("ROMARR_REQUIRE_ANDROID_PAIRING_JAVA") == "1":
            pytest.fail("Install a Java compiler/runtime to prove Android pairing")
        pytest.skip("Java runtime unavailable")
    # Shared Windows runners have timed out before the compiler or parser ran.
    # Bound JVM detection and compilation separately; keep the parser deadline.
    windows = os.name == "nt"
    modules = subprocess.check_output([java, "--list-modules"], text=True,
                                      timeout=30 if windows else 5)
    if "jdk.compiler@" not in modules:
        if os.environ.get("ROMARR_REQUIRE_ANDROID_PAIRING_JAVA") == "1":
            pytest.fail("Java compiler module unavailable")
        pytest.skip("Java compiler module unavailable")
    harness = tmp_path / "PairingProof.java"
    harness.write_text("""package org.romarr.android;
public final class PairingProof {
 public static void main(String[] args) {
  String actual=PairingLink.origin(args[0]);
  if (!actual.equals(args[1])) throw new AssertionError(actual);
  for (String wrong : new String[]{"", "https://romarr.example.org"}) {
   try { PairingLink.origin(wrong); throw new AssertionError("Accepted unpaired format"); }
   catch (IllegalArgumentException approved) { }
  }
 }
}
""")
    subprocess.run([java, "--module", "jdk.compiler/com.sun.tools.javac.Main",
                    "-d", str(tmp_path), str(APP / "PairingLink.java"), str(harness)],
                   check=True, timeout=60 if windows else 20)
    subprocess.run([java, "-cp", str(tmp_path), "org.romarr.android.PairingProof",
                    cli("https://romarr.example.org:8443/"), "https://romarr.example.org:8443"],
                   check=True, timeout=5)


def test_qr_invitation_contains_the_canonical_link_and_quiet_zone():
    from romarr.device_pairing import qr_invitation

    address = "https://romarr.example.org:8443"
    qr = qr_invitation(address)
    assert qr["link"] == cli(address)
    rows = qr["rows"]
    assert len(rows) > 29
    assert all(len(row) == len(rows) and set(row) <= {"0", "1"} for row in rows)
    assert all("1" not in row for row in rows[:4] + rows[-4:])
    assert all(row.startswith("0000") and row.endswith("0000") for row in rows)
    with pytest.raises(ValueError):
        qr_invitation("https://romarr.example.org/?apikey=never-include")
