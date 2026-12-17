from pathlib import Path
import runpy

import pytest

from romarr.app import _comparable_version


@pytest.mark.parametrize("value", ["1.2", " V1.2.3-rc.1 ", "1.2preview2",
                                   "1.2rc1.post1", "1.2post1.dev2", "1.2.3"])
def test_release_spellings_are_comparable(value):
    assert _comparable_version(value)


@pytest.mark.parametrize("value", [None, "unknown", "rubbish", "1.2post",
                                   "1.2+dirty", "1.2-", "1.2.invalid", "1.2.٣", "1." + "2" * 127])
def test_invalid_release_spellings_are_not_comparable(value):
    assert not _comparable_version(value)


def test_dynamic_names_follow_readelf_lines():
    script = Path(__file__).resolve().parents[1] / "scripts/romm-on-demand-android-abi/verify.py"
    parse = runpy.run_path(str(script))["_dynamic_names"]
    output = (" 0x001 (NEEDED) Shared library: [libc.so]\n"
              " 0x001 (NEEDED) Shared library: [libm.so]\n"
              " 0x00e (SONAME) Library soname: [libromm.so]\n")
    assert parse(output, "(NEEDED)") == ["libc.so", "libm.so"]
    assert parse(output, "(SONAME)") == ["libromm.so"]
    assert parse(" 0x001 (RUNPATH) Library runpath: [lib(NEEDED).so]", "(NEEDED)") == []
    assert parse(output + output, "(SONAME)") == ["libromm.so", "libromm.so"]
    for line in (" 0x00e (SONAME) Library soname: []", " 0x00e (SONAME)"):
        with pytest.raises(ValueError, match="malformed"):
            parse(line, "(SONAME)")
