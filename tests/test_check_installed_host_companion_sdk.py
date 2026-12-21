from hashlib import sha256
from zipfile import ZipFile

import pytest

from scripts.check_installed_host_companion_sdk import REQUIRED, check_payload


@pytest.fixture
def installed_sdk(tmp_path):
    wheel = tmp_path / "sdk.whl"
    package = tmp_path / "rom_hub"
    with ZipFile(wheel, "w") as archive:
        for name in sorted(REQUIRED):
            payload = name.encode()
            archive.writestr("rom_hub/" + name, payload)
            target = package / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
    return wheel, package, sha256(wheel.read_bytes()).hexdigest()


def test_installed_sdk_bytes_match_reviewed_wheel(installed_sdk):
    wheel, package, digest = installed_sdk
    assert check_payload(wheel, package, expected_sha=digest) == len(REQUIRED)


@pytest.mark.parametrize("violation", ["extra", "changed", "missing", "wrong-wheel"])
def test_modified_installed_sdk_does_not_prove_package(installed_sdk, violation):
    wheel, package, digest = installed_sdk
    if violation == "extra":
        (package / "unexpected.py").write_bytes(b"unexpected")
    elif violation == "changed":
        (package / "host_companion.py").write_bytes(b"changed")
    elif violation == "missing":
        (package / "host_companion.py").unlink()
    else:
        digest = "0" * 64
    with pytest.raises(ValueError):
        check_payload(wheel, package, expected_sha=digest)
