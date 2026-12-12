"""Native proof of the isolated Windows writer (never reads production libraries)."""
import os
import stat
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from romarr.file_reports import _PinnedLibrary

def windows_junction(link, target):
    # Pass paths as data, not interpolated PowerShell syntax.
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "$ErrorActionPreference='Stop'; New-Item -ItemType Junction "
                    "-Path $env:ROMARR_TEST_LINK -Target $env:ROMARR_TEST_TARGET | Out-Null"],
                   env={**os.environ, "ROMARR_TEST_LINK": str(link), "ROMARR_TEST_TARGET": str(target)},
                   capture_output=True, check=True, timeout=10)


@unittest.skipUnless(sys.platform == "win32", "confined Win32 handle semantics")
class WindowsConfinedWriter(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="romarr-writer-fixture-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        (self.root / "nested").mkdir()

    def assert_clean(self):
        self.assertEqual(list(self.root.rglob(".romarr-stage-*.tmp")), [])

    def test_exclusive_relative_publish(self):
        data = b"synthetic fixture" * 100000
        with _PinnedLibrary(self.root) as lib:
            lib.publish_new_windows("nested/native-🎮.bin", data)
        self.assertEqual((self.root / "nested/native-🎮.bin").read_bytes(), data)
        self.assert_clean()

    def test_existing_destination_not_replaced(self):
        dst = self.root / "nested/existing.bin"
        dst.write_bytes(b"preserve")
        with _PinnedLibrary(self.root) as lib:
            with self.assertRaises(OSError):
                lib.publish_new_windows("nested/EXISTING.bin", b"new")
        self.assertEqual(dst.read_bytes(), b"preserve")
        self.assert_clean()

    def test_failed_write_cleanup(self):
        with _PinnedLibrary(self.root) as lib:
            with patch.object(os, "write", side_effect=OSError("controlled fixture I/O fault")):
                with self.assertRaisesRegex(OSError, "controlled fixture I/O fault"):
                    lib.publish_new_windows("nested/failed.bin", b"fixture")
        self.assertFalse((self.root / "nested/failed.bin").exists())
        self.assert_clean()

    def test_invalid_relative_path_rejected(self):
        with _PinnedLibrary(self.root) as lib:
            with self.assertRaises(ValueError):
                lib.publish_new_windows("nested/../failed.bin", b"fixture")
        self.assert_clean()

    def test_reparse_parent_rejected(self):
        linked = self.root / "linked"
        windows_junction(linked, self.root / "nested")
        self.assertTrue(linked.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        with _PinnedLibrary(self.root) as lib:
            with self.assertRaises((OSError, ValueError)):
                lib.publish_new_windows("linked/refused.bin", b"fixture")
        self.assertFalse((self.root / "nested/refused.bin").exists())
        self.assert_clean()

    def test_short_writes_are_retried(self):
        real_write = os.write

        def short_write(fd, buffer):
            return real_write(fd, buffer[:5])

        data = b"synthetic short write" * 50
        with _PinnedLibrary(self.root) as lib:
            with patch.object(os, "write", side_effect=short_write):
                lib.publish_new_windows("nested/short-write.bin", data)
        self.assertEqual((self.root / "nested/short-write.bin").read_bytes(), data)
        self.assert_clean()

    def test_non_directory_parent_rejected(self):
        (self.root / "file").write_bytes(b"not a directory")
        with _PinnedLibrary(self.root) as lib:
            with self.assertRaises(OSError):
                lib.publish_new_windows("file/failed.bin", b"fixture")
        self.assert_clean()

if __name__ == "__main__":
    unittest.main()
