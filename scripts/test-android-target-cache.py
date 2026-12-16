#!/usr/bin/env python3
"""Offline regression tests for the Linux Chaquopy archive preparation step."""

import hashlib
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("build-android-wheels.sh")
ABIS = ("arm64-v8a", "x86_64")
PAYLOADS = {abi: f"synthetic target: {abi}".encode() for abi in ABIS}
VERSION = re.search(r"^chaquopy_target=(\S+)$", SCRIPT.read_text(), re.M)[1]


class TargetCacheTests(unittest.TestCase):
    """Execute the shell entry point with real hashes and mocked downloads."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.log = self.root / "requests.jsonl"
        self.script = self.root / "build-android-wheels.sh"
        # Use fixture content, not production hashes; the real sha256sum runs.
        body = SCRIPT.read_text()
        for abi, payload in PAYLOADS.items():
            body, count = re.subn(
                rf"(\[{re.escape(abi)}\]=)[0-9a-f]{{64}}",
                lambda match: match[1] + hashlib.sha256(payload).hexdigest(),
                body,
            )
            self.assertEqual(count, 1)
        self.script.write_text(body)
        curl = self.root / "curl"
        curl.write_text("""#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["MOCK_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
url = args[-1]
abi = "arm64-v8a" if url.endswith("-arm64-v8a.zip") else "x86_64"
dest = Path(args[args.index("--output") + 1])
mode = os.environ.get("MOCK_MODE", "ok")
if mode == "failure":
    dest.write_bytes(b"partial response")
    sys.exit(22)
dest.write_bytes(b"wrong digest" if mode == "bad_hash" else f"synthetic target: {abi}".encode())
""")
        curl.chmod(0o755)

    def archive(self, abi):
        return self.cache / f"target-{VERSION}-{abi}.zip"

    def run_script(self, *args, mode="ok", script=None):
        env = dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}",
                   MOCK_LOG=str(self.log), MOCK_MODE=mode)
        return subprocess.run(["bash", str(script or self.script), *args],
                              env=env, text=True, capture_output=True, timeout=30)

    def prepare(self, mode="ok"):
        return self.run_script("--prepare-targets", str(self.cache), mode=mode)

    def requests(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_cold_cache_and_bounded_retry_options(self):
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.requests()), 2)
        for abi, args in zip(ABIS, self.requests()):
            self.assertEqual(self.archive(abi).read_bytes(), PAYLOADS[abi])
            self.assertEqual(args[-1], f"https://repo.maven.apache.org/maven2/com/chaquo/python/target/{VERSION}/target-{VERSION}-{abi}.zip")
            for flag, value in (("--retry", "1"), ("--retry-delay", "60"),
                                ("--retry-max-time", "180"), ("--max-time", "90")):
                self.assertEqual(args[args.index(flag) + 1], value)
        self.assertEqual(len(list(self.cache.iterdir())), 2)

    def test_warm_cache_never_calls_curl(self):
        for abi, payload in PAYLOADS.items():
            self.archive(abi).write_bytes(payload)
        result = self.prepare(mode="failure")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.requests(), [])

    def test_corrupt_archive_is_replaced_only_with_verified_download(self):
        self.archive("arm64-v8a").write_bytes(b"corrupt")
        self.archive("x86_64").write_bytes(PAYLOADS["x86_64"])
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.requests()), 1)
        self.assertEqual(self.archive("arm64-v8a").read_bytes(), PAYLOADS["arm64-v8a"])

    def test_bad_hash_is_not_published_or_retried(self):
        result = self.prepare(mode="bad_hash")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Hash mismatch", result.stderr)
        self.assertEqual(len(self.requests()), 1)
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_terminal_download_failure_leaves_no_partial_archive(self):
        result = self.prepare(mode="failure")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.requests()), 1)
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_cache_key_tracks_version_and_both_digests(self):
        result = self.run_script("--target-cache-key")
        expected = hashlib.sha256(("\n".join(
            [VERSION] + [hashlib.sha256(PAYLOADS[abi]).hexdigest() for abi in ABIS]
        ) + "\n").encode()).hexdigest()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), expected)
        self.assertEqual(self.requests(), [])


if __name__ == "__main__":
    unittest.main()
