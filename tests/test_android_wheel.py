"""scripts/android_wheel.py packs the Android pydantic-core wheel Chaquopy installs."""

import base64
import hashlib
import importlib.util
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("android_wheel", ROOT / "scripts" / "android_wheel.py")
android_wheel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(android_wheel)


def _sdist(tmp_path: Path) -> Path:
    sdist = tmp_path / "pydantic_core-2.50.5"
    package = sdist / "python" / "pydantic_core"
    (package / "_pydantic_core").mkdir(parents=True)
    (package / "__init__.py").write_text("from ._pydantic_core import *\n")
    (package / "_pydantic_core" / "__init__.pyi").write_text("")
    (package / "__pycache__").mkdir()
    (package / "__pycache__" / "x.pyc").write_bytes(b"stale")
    (sdist / "PKG-INFO").write_text(
        "Metadata-Version: 2.4\nName: pydantic_core\nVersion: 2.50.5\n"
        "Requires-Dist: typing-extensions>=4.16.0\n\nLong description: here\n")
    (sdist / "LICENSE").write_text("MIT")
    return sdist


def test_the_wheel_is_tagged_for_android_and_names_the_module_as_android_python_does(tmp_path):
    library = tmp_path / "lib_pydantic_core.so"
    library.write_bytes(b"\x7fELF fake")
    wheel = android_wheel.build(_sdist(tmp_path), library, "arm64-v8a", 24, tmp_path / "out")
    assert wheel.name == "pydantic_core-2.50.5-cp313-cp313-android_24_arm64_v8a.whl"
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        assert "pydantic_core/_pydantic_core.cpython-313-aarch64-linux-android.so" in names
        assert "pydantic_core/__init__.py" in names
        assert not any("__pycache__" in name for name in names)
        info = "pydantic_core-2.50.5.dist-info/"
        assert "Tag: cp313-cp313-android_24_arm64_v8a" in archive.read(info + "WHEEL").decode()
        assert "Root-Is-Purelib: false" in archive.read(info + "WHEEL").decode()
        assert archive.read(info + "METADATA").decode().startswith("Metadata-Version: 2.4")
        record = archive.read(info + "RECORD").decode().splitlines()
        for line in record:
            name, digest, size = line.rsplit(",", 2)
            if name == info + "RECORD":
                assert (digest, size) == ("", "")
                continue
            data = archive.read(name)
            expected = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            assert digest == f"sha256={expected}" and int(size) == len(data)
        assert len(record) == len(names)


def test_x86_64_uses_its_own_triple_and_the_same_inputs_give_the_same_wheel(tmp_path):
    library = tmp_path / "lib.so"
    library.write_bytes(b"\x7fELF")
    sdist = _sdist(tmp_path)
    first = android_wheel.build(sdist, library, "x86_64", 24, tmp_path / "a").read_bytes()
    second = android_wheel.build(sdist, library, "x86_64", 24, tmp_path / "b")
    assert second.name.endswith("android_24_x86_64.whl")
    assert second.read_bytes() == first
    with zipfile.ZipFile(second) as archive:
        assert "pydantic_core/_pydantic_core.cpython-313-x86_64-linux-android.so" in archive.namelist()
