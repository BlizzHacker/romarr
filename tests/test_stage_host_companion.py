"""Check build-time staging without adding ROMarr runtime trust."""
from hashlib import sha256
from pathlib import Path
import runpy
from zipfile import ZipFile

import pytest
from romarr import host_companion


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "stage_host_companion.py"
api = runpy.run_path(str(SCRIPT))
stage = api["stage"]
RESOURCE = api["RESOURCE"]
DATA = b'{"fixture":"inert"}'


def fixture(tmp_path, entries):
    wheel = tmp_path / "sample.whl"
    with ZipFile(wheel, "w") as archive:
        for name, data in entries:
            archive.writestr(name, data)
    package = tmp_path / "romarr"
    package.mkdir()
    (package / "host_companion.py").write_text("", encoding="utf-8")
    return wheel, package, sha256(wheel.read_bytes()).hexdigest()


def test_stages_only_fixed_descriptor_without_granting_runtime_trust(tmp_path, monkeypatch):
    wheel, package, digest = fixture(tmp_path, [(RESOURCE, DATA), ("some_other.py", b"")])
    descriptor = stage(wheel, package, wheel_sha=digest, descriptor_sha=sha256(DATA).hexdigest())
    assert descriptor.read_bytes() == DATA
    assert {p.name for p in package.iterdir()} == {"host_companion.py", descriptor.name}
    monkeypatch.setattr(host_companion, "__file__", str(package / "host_companion.py"))
    assert not host_companion._REVIEWED_PACKAGE_DIGESTS
    assert host_companion.read_shipped_artifact() is None
    with pytest.raises(FileExistsError):
        stage(wheel, package, wheel_sha=digest, descriptor_sha=sha256(DATA).hexdigest())
    assert descriptor.read_bytes() == DATA


@pytest.mark.parametrize(("wheel_sha", "descriptor_sha", "message"), [
    ("0" * 64, None, "Wheel digest mismatch"),
    (None, "0" * 64, "Descriptor digest mismatch"),
])
def test_rejects_wrong_digests(tmp_path, wheel_sha, descriptor_sha, message):
    wheel, package, digest = fixture(tmp_path, [(RESOURCE, DATA)])
    with pytest.raises(ValueError, match=message):
        stage(wheel, package, wheel_sha=wheel_sha or digest,
              descriptor_sha=descriptor_sha or sha256(DATA).hexdigest())
    assert len(list(package.iterdir())) == 1


@pytest.mark.parametrize("entries", [[], [(RESOURCE, b"x" * 1025)]])
def test_requires_one_bounded_resource(tmp_path, entries):
    wheel, package, digest = fixture(tmp_path, entries)
    with pytest.raises(ValueError, match="Missing, duplicate, or oversized descriptor"):
        stage(wheel, package, wheel_sha=digest, descriptor_sha=sha256(DATA).hexdigest())
    assert len(list(package.iterdir())) == 1


def test_duplicate_resource_fails(tmp_path):
    with pytest.warns(UserWarning, match="Duplicate name"):
        wheel, package, digest = fixture(tmp_path, [(RESOURCE, DATA), (RESOURCE, DATA)])
    with pytest.raises(ValueError, match="Missing, duplicate, or oversized descriptor"):
        stage(wheel, package, wheel_sha=digest, descriptor_sha=sha256(DATA).hexdigest())
