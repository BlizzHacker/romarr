"""The release pipeline's scripts must fail closed on a wrong version, a wrong checksum or a stale package."""
from __future__ import annotations

import http.server
import io
import json
import re
import shutil
import subprocess
import sys
import threading
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "release"))

import rel_notes  # noqa: E402
import rel_packaging as pkg  # noqa: E402
import rel_sources  # noqa: E402
import rel_versions as versions  # noqa: E402
from rel_versions import ReleaseError  # noqa: E402

RELEASE_BODY = """## New in ROMarr 1.18

- Choose a **local folder** with `ROMarr Lite` and add [ROM Hub](https://example.org/hub) as you need it.
- Use TorBox as an optional torrent client & keep verification.

### Try the ecosystem

- [ROM Hub plugin catalog](https://example.org/catalog)

[Star ROMarr on GitHub](https://example.org)
"""
GRADLE = """ defaultConfig {
  versionCode Integer.parseInt(System.getenv('ROMARR_ANDROID_VERSION_CODE') ?: '%d')
  versionName (System.getenv('ROMARR_ANDROID_VERSION') ?: '%s')
 }"""
CSPROJ = "<Project><PropertyGroup><Version>%s</Version></PropertyGroup></Project>"


def facts(**changes):
    values = dict(
        source={"sha256": "a" * 64, "sha1": "b" * 40, "md5": "c" * 32},
        digest="sha256:" + "d" * 64,
        zip_sha256="e" * 64,
        date="2030-01-02",
        notes=("First change.", "Second <change> & more."),
    )
    return pkg.Facts(**(values | changes))


@pytest.fixture
def packaging_tree(tmp_path):
    """A scratch copy of everything the bump script is allowed to touch."""
    for name in ("packaging", "homeassistant"):
        shutil.copytree(ROOT / name, tmp_path / name)
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts/build-windows-desktop.ps1", tmp_path / "scripts")
    return tmp_path


def source_tree(root: Path, version: str, code: int) -> Path:
    """The two files the version guard reads, written at ``root``."""
    gradle = root / versions.GRADLE
    gradle.parent.mkdir(parents=True, exist_ok=True)
    gradle.write_text(GRADLE % (code, version), encoding="utf-8")
    csproj = root / versions.CSPROJ
    csproj.parent.mkdir(parents=True, exist_ok=True)
    csproj.write_text(CSPROJ % version, encoding="utf-8")
    return root


# --- tags and versions ------------------------------------------------------


@pytest.mark.parametrize("tag", ["v1.20.0", "v1.20.0-rc.1", "v2.0.10-beta.3", "v10.0.0-alpha.0"])
def test_release_tags_are_accepted(tag):
    assert versions.parse_tag(tag)["tag"] == tag


@pytest.mark.parametrize("tag", ["1.20.0", "v1.20", "v1.20.0.1", "v1.20.0-preview", "v01.2.3", "v1.2.3-rc", "v1.2.3-rc.01",
                                 "latest", "", "v1.2.3\n", "v1.2.3;rm -rf /"])
def test_anything_else_is_not_a_release_tag(tag):
    with pytest.raises(ReleaseError):
        versions.parse_tag(tag)


def test_prereleases_are_flagged():
    assert versions.parse_tag("v1.2.3-rc.1")["prerelease"] is True
    assert versions.parse_tag("v1.2.3")["prerelease"] is False


def test_the_real_sources_name_one_version():
    """The release PR bumps both together; drift here is what the guard exists to catch."""
    project = versions.csproj_version((ROOT / versions.CSPROJ).read_text(encoding="utf-8"))
    name, code = versions.gradle_defaults((ROOT / versions.GRADLE).read_text(encoding="utf-8"))
    assert project and project == name
    assert isinstance(code, int) and code > 0


def test_matching_sources_pass_and_report_the_version_code(tmp_path):
    source_tree(tmp_path, "1.5.0", 7)
    assert versions.check_versions(tmp_path, "1.5.0") == {"version": "1.5.0", "version_code": 7}


def test_every_mismatch_is_named(tmp_path):
    source_tree(tmp_path, "1.4.0", 7)
    (tmp_path / versions.CSPROJ).write_text(CSPROJ % "1.3.0", encoding="utf-8")
    with pytest.raises(ReleaseError) as error:
        versions.check_versions(tmp_path, "1.5.0")
    message = str(error.value)
    assert "<Version> is 1.3.0" in message and "versionName is 1.4.0" in message


def test_a_version_code_that_does_not_increase_is_refused(tmp_path):
    source_tree(tmp_path, "1.5.0", 7)
    with pytest.raises(ReleaseError, match="does not exceed the previous release's 7"):
        versions.check_versions(tmp_path, "1.5.0", previous_gradle=GRADLE % (7, "1.4.0"))
    assert versions.check_versions(tmp_path, "1.5.0", previous_gradle=GRADLE % (6, "1.4.0"))["version_code"] == 7


def test_the_previous_release_is_the_newest_older_stable_tag():
    tags = ["v1.9.0", "v1.10.0", "v1.10.1-rc.1", "v1.11.0", "junk", "v1.10.1"]
    assert versions.previous_stable_tag(tags, "1.11.0") == "v1.10.1"
    assert versions.previous_stable_tag(tags, "1.9.0") is None


def git_in(root, *args):
    """Run Git only in a test fixture repository, with a test-only identity."""
    executable = shutil.which("git")
    assert executable is not None
    return subprocess.run([executable, "-C", str(root), "-c", "user.email=test@example.invalid", "-c",
                           "user.name=Test", *args], check=True, capture_output=True, text=True).stdout


def test_git_helpers_read_the_tagged_files(tmp_path):
    git_in(tmp_path, "init", "-q")
    source_tree(tmp_path, "1.0.0", 5)
    git_in(tmp_path, "add", "-A")
    git_in(tmp_path, "commit", "-qm", "one")
    git_in(tmp_path, "tag", "v1.0.0")
    source_tree(tmp_path, "1.1.0", 6)
    git_in(tmp_path, "add", "-A")
    git_in(tmp_path, "commit", "-qm", "two")
    git_in(tmp_path, "tag", "v1.1.0")
    assert versions.git_tags(tmp_path) == ["v1.0.0", "v1.1.0"]
    assert versions.gradle_defaults(versions.git_show(tmp_path, "v1.0.0", versions.GRADLE)) == ("1.0.0", 5)
    assert versions.git_show(tmp_path, "v1.0.0", "no/such/file") is None


# --- release notes ----------------------------------------------------------


def test_notes_take_the_new_in_bullets_and_stop_at_the_next_heading():
    items = rel_notes.bullets(RELEASE_BODY)
    assert items == [
        "Choose a local folder with ROMarr Lite and add ROM Hub as you need it.",
        "Use TorBox as an optional torrent client & keep verification.",
    ]


def test_notes_without_a_heading_use_the_first_list():
    assert rel_notes.bullets("Intro\n\n- one\n- two\n") == ["one", "two"]
    assert rel_notes.bullets("") == []


def test_play_notes_never_exceed_the_cap_and_never_cut_a_bullet():
    items = [f"Item number {i} " + "x" * 80 for i in range(20)]
    text = rel_notes.play_changelog(items, "1.0.0")
    assert len(text) <= rel_notes.PLAY_LIMIT
    assert all(line.startswith("- Item number") and line.endswith("x" * 80) for line in text.splitlines())
    assert rel_notes.play_changelog([], "1.0.0") == "ROMarr 1.0.0."
    assert len(rel_notes.play_changelog(["y" * 2000], "1.0.0")) <= rel_notes.PLAY_LIMIT


def test_metainfo_release_escapes_markup():
    block = rel_notes.metainfo_release("1.2.3", "2030-01-02", ["a <b> & c"])
    assert "<li>a &lt;b&gt; &amp; c</li>" in block and 'version="1.2.3" date="2030-01-02"' in block


# --- checksums and sources --------------------------------------------------


def test_sums_parse_and_a_missing_entry_is_named():
    text = f"{'A' * 64}  one.zip\n{'b' * 64} *two.msix\nnot a checksum line\n"
    sums = rel_sources.parse_sums(text)
    assert sums == {"one.zip": "a" * 64, "two.msix": "b" * 64}
    assert rel_sources.required_sum(sums, "one.zip") == "a" * 64
    with pytest.raises(ReleaseError, match="does not list three.zip"):
        rel_sources.required_sum(sums, "three.zip")


def test_hash_stream_gives_all_three_digests():
    out = rel_sources.hash_stream(io.BytesIO(b"abc"))
    assert out["sha256"].startswith("ba7816bf") and out["sha1"].startswith("a9993e36") and out["md5"].startswith("90015098")


class _RangeHandler(http.server.BaseHTTPRequestHandler):
    payload = b""

    def log_message(self, *args):  # keep test output quiet
        pass

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.payload)))
        self.end_headers()

    def do_GET(self):
        start, end = 0, len(self.payload) - 1
        if header := self.headers.get("Range"):
            start, _, stop = header.removeprefix("bytes=").partition("-")
            start, end = int(start), int(stop)
        body = self.payload[start:end + 1]
        self.send_response(206 if self.headers.get("Range") else 200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_zip_members_are_listed_without_downloading_the_archive():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("ROMarr-9.9.9-win-x64/ROMarr.exe", b"x" * 50_000)
        archive.writestr("ROMarr-9.9.9-win-x64/LICENSE.txt", "MIT")
    _RangeHandler.payload = buffer.getvalue()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _RangeHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        names = rel_sources.zip_members(f"http://127.0.0.1:{server.server_address[1]}/a.zip")
    finally:
        server.shutdown()
    assert names == ["ROMarr-9.9.9-win-x64/ROMarr.exe", "ROMarr-9.9.9-win-x64/LICENSE.txt"]


# --- packaging --------------------------------------------------------------


def test_the_checked_in_packaging_is_consistent():
    """A package that names another release than its neighbours is a broken release."""
    assert pkg.verify(ROOT, pkg.detect_version(ROOT)) == []


def test_swap_replaces_whole_versions_only():
    assert pkg.swap("a 1.17.0 b 1.17.01 c 1.17.0.1 d v1.17.0.", "1.17.0", "2.0.0") == "a 2.0.0 b 1.17.01 c 1.17.0.1 d v2.0.0."


def test_bump_moves_every_package_and_verifies_clean(packaging_tree):
    old = pkg.detect_version(packaging_tree)
    changed = pkg.bump(packaging_tree, "99.0.0", facts())
    assert changed and pkg.detect_version(packaging_tree) == "99.0.0"
    assert pkg.verify(packaging_tree, "99.0.0", facts()) == []
    winget = packaging_tree / pkg.WINGET_ROOT
    assert not (winget / old).exists() and (winget / "99.0.0").is_dir()
    assert len(list((winget / "99.0.0").glob("*.yaml"))) == 3
    installer = (winget / "99.0.0/MoveWeight.ROMarr.installer.yaml").read_text(encoding="utf-8")
    assert f"InstallerSha256: {'E' * 64}" in installer and "ReleaseDate: 2030-01-02" in installer
    assert "ROMarr-99.0.0-win-x64\\ROMarr.exe" in installer
    locale = (winget / "99.0.0/MoveWeight.ROMarr.locale.en-US.yaml").read_text(encoding="utf-8")
    assert "  - Second <change> & more.\nReleaseNotesUrl: " in locale and locale.count("ReleaseNotes:") == 1


def test_pipeline_dry_run_rehearses_new_cosmos_channel_in_candidate_tree(
        packaging_tree, tmp_path, monkeypatch, capsys):
    from release_cli import main

    # The historical failure ran candidate scripts against the older default
    # branch. Make the two checkouts distinct, as Actions does.
    rehearsal = tmp_path / "candidate"
    baseline = tmp_path / "main"
    for checkout in (rehearsal, baseline):
        checkout.mkdir()
        for path in ("packaging", "homeassistant", "scripts"):
            shutil.copytree(packaging_tree / path, checkout / path)
    (baseline / pkg.COSMOS).unlink()
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    release_facts = facts()
    record = tmp_path / "record"
    record.mkdir()
    (record / "release.json").write_text(json.dumps({
        "published_at": release_facts.date + "T00:00:00Z", "body": RELEASE_BODY,
    }), encoding="utf-8")
    (record / "SHA256SUMS.txt").write_text(
        f"{release_facts.zip_sha256}  ROMarr-99.0.0-win-x64.zip\n", encoding="utf-8")
    monkeypatch.setattr(rel_sources, "source_hashes", lambda _: release_facts.source)
    monkeypatch.setattr(rel_sources, "image_digest", lambda _: release_facts.digest)
    monkeypatch.setattr(rel_sources, "zip_members",
                        lambda _: ["ROMarr-99.0.0-win-x64/ROMarr.exe"])

    def never_refresh(*_):
        pytest.fail("A rehearsal must never replace the checked-out candidate with the default branch")

    monkeypatch.setattr("release_cli.advance_to_default_branch", never_refresh)
    common = ["--tag", "v99.0.0", "--release-dir", str(record)]
    assert main(["bump", *common, "--root", str(baseline)]) == 1
    assert f"{pkg.COSMOS} is missing" in capsys.readouterr().err
    assert main(["prepare", *common, "--root", str(rehearsal), "--render",
                 "--branch", "main"]) == 1
    assert "do not pass --branch" in capsys.readouterr().err
    assert main(["prepare", *common, "--root", str(rehearsal), "--render", "--check-zip"]) == 0
    assert "packaging_source=rendered" in capsys.readouterr().out
    assert "romarr:99.0.0" in (rehearsal / pkg.COSMOS).read_text(encoding="utf-8")
    assert not (baseline / pkg.COSMOS).exists()
    assert pkg.verify(rehearsal, "99.0.0", release_facts) == []
    assert main(["prepare", *common, "--root", str(rehearsal), "--render", "--check-zip"]) == 0
    assert "packaging_source=checkout" in capsys.readouterr().out


def test_bump_works_on_a_tree_without_the_helm_chart(packaging_tree):
    # The release rehearsal runs the new script against the default branch,
    # which may not have the chart yet.
    shutil.rmtree(packaging_tree / "packaging/helm")
    assert pkg.bump(packaging_tree, "99.0.0", facts())
    assert pkg.verify(packaging_tree, "99.0.0", facts()) == []


def test_bump_records_history_and_raises_the_catalogue_version(packaging_tree):
    app = packaging_tree / pkg.TRUENAS_APP
    before = pkg._first(app.read_text(encoding="utf-8"), r"^version: (\S+)$")
    pkg.bump(packaging_tree, "99.0.0", facts())
    log = (packaging_tree / pkg.ASUSTOR_LOG).read_text(encoding="utf-8")
    assert log.startswith("99.0.0\n- Update ROMarr to 99.0.0.\n\n") and "1.15.0" in log
    metainfo = (packaging_tree / pkg.METAINFO).read_text(encoding="utf-8")
    assert re.search(r'<release version="([^"]+)"', metainfo).group(1) == "99.0.0"
    assert "<li>Second &lt;change&gt; &amp; more.</li>" in metainfo
    after = pkg._first(app.read_text(encoding="utf-8"), r"^version: (\S+)$")
    left, right = before.rsplit(".", 1), after.rsplit(".", 1)
    assert left[0] == right[0] and int(right[1]) == int(left[1]) + 1


def test_bump_repeats_the_digest_and_archive_checksums(packaging_tree):
    pkg.bump(packaging_tree, "99.0.0", facts())
    digests = (packaging_tree / pkg.DIGESTS).read_text(encoding="utf-8")
    assert digests == ("romarr-99.0.0.tar.gz SHA1 " + "b" * 40 + "\nromarr-99.0.0.tar.gz SHA256 " + "a" * 64 +
                       "\nromarr-99.0.0.tar.gz MD5 " + "c" * 32 + "\n")
    umbrel = (packaging_tree / "packaging/umbrel/romarr/docker-compose.yml").read_text(encoding="utf-8")
    assert f"romarr:99.0.0@sha256:{'d' * 64}" in umbrel
    values = (packaging_tree / "packaging/truenas/ix-dev/community/romarr/ix_values.yaml").read_text(encoding="utf-8")
    assert f'tag: "99.0.0@sha256:{"d" * 64}"' in values
    assert f'sha256 "{"a" * 64}"' in (packaging_tree / pkg.FORMULA).read_text(encoding="utf-8")


def test_a_second_bump_changes_nothing(packaging_tree):
    pkg.bump(packaging_tree, "99.0.0", facts())
    snapshot = {p: p.read_bytes() for p in packaging_tree.rglob("*") if p.is_file()}
    assert pkg.bump(packaging_tree, "99.0.0", facts()) == []
    assert snapshot == {p: p.read_bytes() for p in packaging_tree.rglob("*") if p.is_file()}


def test_verify_catches_each_kind_of_drift(packaging_tree):
    pkg.bump(packaging_tree, "99.0.0", facts())
    qnap = packaging_tree / pkg.QPKG
    qnap.write_text(qnap.read_text(encoding="utf-8").replace('QPKG_VER="99.0.0"', 'QPKG_VER="98.0.0"'), encoding="utf-8")
    assert any("QPKG_VER is 98.0.0" in p for p in pkg.verify(packaging_tree, "99.0.0"))
    qnap.write_text(qnap.read_text(encoding="utf-8").replace("98.0.0", "99.0.0"), encoding="utf-8")
    assert pkg.verify(packaging_tree, "99.0.0") == []
    # An unmanaged file still on the old image, and a checksum that disagrees with the release.
    (packaging_tree / "packaging/newnas").mkdir()
    (packaging_tree / "packaging/newnas/docker-compose.yml").write_text("image: ghcr.io/blizzhacker/romarr:1.2.3\n")
    assert any("newnas/docker-compose.yml: still points at 1.2.3" in p for p in pkg.verify(packaging_tree, "99.0.0"))
    wrong = facts(zip_sha256="f" * 64, source={"sha256": "0" * 64, "sha1": "b" * 40, "md5": "c" * 32})
    problems = pkg.verify(packaging_tree, "99.0.0", wrong)
    assert any("InstallerSha256" in p for p in problems)
    assert any(pkg.FORMULA in p and "sha256" in p for p in problems)


def test_a_missing_managed_file_is_an_error_not_a_skip(packaging_tree):
    (packaging_tree / "packaging/ugreen/docker-compose.yml").unlink()
    with pytest.raises(ReleaseError, match="ugreen/docker-compose.yml is missing"):
        pkg.bump(packaging_tree, "99.0.0", facts())


def test_a_prerelease_tag_matches_the_release_its_source_names(tmp_path):
    """RomM-style: v1.5.0-beta.2 is cut from source that already says 1.5.0."""
    source_tree(tmp_path, "1.5.0", 7)
    assert versions.check_versions(tmp_path, "1.5.0-beta.2")["version"] == "1.5.0-beta.2"
    source_tree(tmp_path, "1.5.0-beta.2", 7)
    assert versions.check_versions(tmp_path, "1.5.0-beta.2")["version_code"] == 7


def test_a_prerelease_tag_still_needs_the_same_numeric_core(tmp_path):
    source_tree(tmp_path, "1.4.0", 7)
    with pytest.raises(ReleaseError, match="the tag is 1.5.0-alpha.1"):
        versions.check_versions(tmp_path, "1.5.0-alpha.1")


def test_a_stable_tag_never_matches_prerelease_source(tmp_path):
    source_tree(tmp_path, "1.5.0-rc.1", 7)
    with pytest.raises(ReleaseError):
        versions.check_versions(tmp_path, "1.5.0")


@pytest.mark.parametrize("tags, stage, expected", [
    ([], "alpha", "v1.5.0-alpha.1"),
    (["v1.4.0", "v1.5.0-alpha.1", "v1.5.0-alpha.2"], "alpha", "v1.5.0-alpha.3"),
    (["v1.4.0", "v1.5.0-alpha.2"], "beta", "v1.5.0-beta.1"),
    (["v1.4.0", "v1.5.0-beta.1"], "rc", "v1.5.0-rc.1"),
    (["v1.4.0", "v1.5.0-beta.3"], "stable", "v1.5.0"),
    (["v1.4.0", "v1.4.1-alpha.4"], "alpha", "v1.5.0-alpha.1"),
])
def test_the_next_tag_walks_alpha_beta_rc_stable_like_romm(tags, stage, expected):
    assert versions.next_tag(tags, "1.5.0", stage) == expected


@pytest.mark.parametrize("tags, stage, problem", [
    (["v1.5.0-beta.1"], "alpha", "would go backwards"),
    (["v1.5.0"], "beta", "already released"),
    (["v1.6.0"], "alpha", "older than the latest release"),
    ([], "gamma", "stage must be"),
])
def test_the_next_tag_refuses_to_go_backwards(tags, stage, problem):
    with pytest.raises(ReleaseError, match=problem):
        versions.next_tag(tags, "1.5.0", stage)


def test_rc_tags_are_atomic_and_cannot_be_used_as_stable_references(packaging_tree):
    v = "9.99.0-rc.1"
    assert pkg.swap(f"9.99.0 {v}", "9.99.0", "2.0.0") == f"2.0.0 {v}"
    pkg.bump(packaging_tree, v, facts())
    assert pkg.verify(packaging_tree, v, facts()) == []
    aur = (packaging_tree / pkg.AUR).read_text()
    assert "pkgver=9.99.0rc1\n" in aur
    assert "_upstream_version=9.99.0-rc.1\n" in aur
    assert 'cd "$srcdir/romarr-$_upstream_version"' in aur
    assert "v9.99.0-rc.1.tar.gz" in (packaging_tree / pkg.AUR_INFO).read_text()
    assert any(v in p and "still points" in p for p in pkg.verify(packaging_tree, "9.99.0"))
    pkg.bump(packaging_tree, "9.99.0", facts())
    assert pkg.verify(packaging_tree, "9.99.0", facts()) == []


@pytest.mark.parametrize("channel, old, new", [
    (pkg.SCOOP, "ROMarr-1.30.0-rc.1-win-x64.zip", "WRONG-1.30.0-rc.1-win-x64.zip"),
    (pkg.CHOCO_INSTALL, "ROMarr-1.30.0-rc.1-win-x64.zip", "ROMarr-1.30.0-rc.2-win-x64.zip"),
    (pkg.COSMOS, "sha256:" + "d" * 64, "sha256:" + "c" * 64),
])
def test_rc_verification_refuses_wrong_asset_name_or_hash(packaging_tree, channel, old, new):
    v = "1.30.0-rc.1"
    pkg.bump(packaging_tree, v, facts())
    path = packaging_tree / channel
    original = path.read_text()
    assert old in original
    path.write_text(original.replace(old, new), encoding="utf-8")
    assert any(problem.startswith(channel + ":") for problem in pkg.verify(packaging_tree, v, facts()))


def test_prerelease_receipt_verifies_exact_signed_assets_offline(tmp_path, monkeypatch):
    import hashlib
    from release_cli import asset_names, verify_prerelease_receipt

    tag = "v1.30.0-rc.1"
    names = asset_names(tag[1:])
    zip_file = tmp_path / names["zip"]
    zip_file.write_bytes(b"synthetic Windows asset; this test never signs")
    pin = hashlib.sha256(zip_file.read_bytes()).hexdigest()
    sum_file = tmp_path / names["sums"]
    sum_file.write_text(f"{pin}  {zip_file.name}\n")
    record = {"tag": tag, "prerelease": True}
    sums = {zip_file.name: pin}
    for file in (sum_file, zip_file):
        file.with_name(file.name + ".sigstore.json").write_text("{}")
    calls = []

    def check(command, **kwargs):
        calls.append(command)
        assert command[:3] == ["cosign", "verify-blob", "--offline"]
        assert re.fullmatch(command[6], "https://github.com/BlizzHacker/romarr/.github/workflows/"
                            "sign-release-assets.yml@refs/tags/" + tag)
        assert not re.fullmatch(command[6], "https://github.com/BlizzHacker/romarr/.github/workflows/"
                                "sign-release-assets.yml@refs/tags/v1.30.0")
        assert kwargs["check"] is True

    monkeypatch.setattr("release_cli.subprocess.run", check)
    verify_prerelease_receipt(tag, tmp_path, record, sums)
    assert [cmd[-1] for cmd in calls] == list(map(str, (sum_file, zip_file)))
    original_sums = sum_file.read_text()
    sum_file.write_text(original_sums * 2)
    with pytest.raises(ReleaseError, match="name the exact pre-release ZIP once"):
        verify_prerelease_receipt(tag, tmp_path, record, sums)
    sum_file.write_text(original_sums)

    def bad_signature(command, **kwargs):
        raise subprocess.CalledProcessError(1, command)

    with monkeypatch.context() as mocked:
        mocked.setattr("release_cli.subprocess.run", bad_signature)
        with pytest.raises(ReleaseError, match="Offline signature verification"):
            verify_prerelease_receipt(tag, tmp_path, record, sums)
    with pytest.raises(ReleaseError, match="exact pre-release"):
        verify_prerelease_receipt(tag, tmp_path, {**record, "tag":"v1.30.0"}, sums)
    zip_file.write_bytes(b"changed bytes")
    with pytest.raises(ReleaseError, match="SHA-256"):
        verify_prerelease_receipt(tag, tmp_path, record, sums)
    zip_file.with_name(zip_file.name + ".sigstore.json").unlink()
    with pytest.raises(ReleaseError, match="Missing regular local signed"):
        verify_prerelease_receipt(tag, tmp_path, record, sums)


def test_pre_rendered_rc_still_requires_authenticated_receipt(packaging_tree, monkeypatch):
    from argparse import Namespace
    from release_cli import cmd_bump

    pkg.bump(packaging_tree, "1.30.0-rc.1", facts())

    def missing_receipt(*_):
        raise ReleaseError("offline RC receipt not verified")

    monkeypatch.setattr("release_cli.build_facts", missing_receipt)
    args = Namespace(tag="v1.30.0-rc.1", root=str(packaging_tree), release_dir=str(packaging_tree))
    with pytest.raises(ReleaseError, match="offline RC receipt"):
        cmd_bump(args)


@pytest.mark.parametrize(("version", "gradle_name", "prerelease"), [
    ("2.0.0", "2.0.0", "false"),
    ("2.0.0-beta.1", "2.0.0", "true"),
])
def test_candidate_source_tag_requires_matching_version_files(
    tmp_path, monkeypatch, capsys, version, gradle_name, prerelease,
):
    """The source tag preserves the full version even if Gradle names only its numeric core."""
    from release_cli import main

    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    source_tree(tmp_path, version, 100)
    (tmp_path / versions.GRADLE).write_text(GRADLE % (100, gradle_name), encoding="utf-8")
    assert main(["source-tag", "--root", str(tmp_path)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"output: tag=v{version}",
        f"output: version={version}",
        f"output: prerelease={prerelease}",
        "output: version_code=100",
    ]
    (tmp_path / versions.GRADLE).write_text(GRADLE % (100, "1.0.0"), encoding="utf-8")
    assert main(["source-tag", "--root", str(tmp_path)]) == 1
    assert "Version mismatch" in capsys.readouterr().err


@pytest.mark.parametrize(("version", "code", "ok"), [
    ("1.4.0", 14, True),
    ("1.4.0", 13, False),
    ("1.3.0", 13, True),
    ("1.3.0", 12, False),
    ("1.2.0", 14, False),
])
def test_official_resolve_uses_authoritative_release_history(tmp_path, monkeypatch, capsys, version, code, ok):
    """Resolve a release candidate without trusting the fork's local tags."""
    import release_cli

    source_tree(tmp_path, version, code)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    calls = []
    def tags(root, remote):
        assert root == tmp_path
        assert remote == "https://github.com/BlizzHacker/romarr.git"
        return ["v1.2.0", "v1.3.0"]
    def gradle(root, remote, tag):
        assert root == tmp_path
        assert remote == "https://github.com/BlizzHacker/romarr.git"
        calls.append(tag)
        return GRADLE % ({"v1.2.0": 12, "v1.3.0": 13}[tag], tag[1:])
    monkeypatch.setattr(release_cli, "remote_tags", tags)
    monkeypatch.setattr(release_cli, "fetch_tag_gradle", gradle)
    monkeypatch.setattr(versions, "git_tags", lambda *_: pytest.fail("consulted local tags"))
    result = release_cli.main(["resolve", "--root", str(tmp_path), "--tag", "v" + version, "--official-tags"])
    assert (result == 0) is ok
    assert calls[0] == "v1.3.0"
    captured = capsys.readouterr()
    if ok:
        assert f"output: version_code={code}" in captured.out
        assert calls == (["v1.3.0", "v1.2.0"] if version == "1.3.0" else ["v1.3.0"])
    else:
        assert "Version mismatch" in captured.err


@pytest.mark.parametrize(("tags", "metadata", "message"), [
    ([], None, "cannot verify the latest official stable release"),
    (["v1.3.0"], None, "cannot verify Android version metadata"),
    (["v1.3.0"], "invalid Gradle file", "cannot verify Android version metadata"),
    (["v1.3.0"], GRADLE % (13, "1.2.0"), "cannot verify Android version metadata"),
])
def test_official_resolve_fails_closed_on_unverified_history(tmp_path, monkeypatch, capsys, tags, metadata, message):
    """A missing or unusable upstream version record cannot be treated as absent."""
    import release_cli

    source_tree(tmp_path, "1.4.0", 14)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setattr(release_cli, "remote_tags", lambda *_: tags)
    monkeypatch.setattr(release_cli, "fetch_tag_gradle", lambda *_: metadata)
    assert release_cli.main(["resolve", "--root", str(tmp_path), "--tag", "v1.4.0", "--official-tags"]) == 1
    assert message in capsys.readouterr().err


def test_official_resolve_does_not_fall_back_when_tag_lookup_fails(tmp_path, monkeypatch, capsys):
    """An unavailable official tag listing must not make local fork tags authoritative."""
    import release_cli

    source_tree(tmp_path, "1.4.0", 14)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    def unavailable(*_):
        raise ReleaseError("cannot list release tags on selected remote")
    monkeypatch.setattr(release_cli, "remote_tags", unavailable)
    monkeypatch.setattr(versions, "git_tags", lambda *_: pytest.fail("consulted local tags"))
    assert release_cli.main(["resolve", "--root", str(tmp_path), "--tag", "v1.4.0", "--official-tags"]) == 1
    assert "cannot list release tags on selected remote" in capsys.readouterr().err


def test_official_tag_fetch_preserves_conflicting_local_tag(tmp_path, monkeypatch, capsys):
    """Exercise actual Git with a fork tag that points at different source."""
    import release_cli

    official = tmp_path / "official"
    fork = tmp_path / "fork"
    for root in (official, fork):
        root.mkdir()
        git_in(root, "init", "-q")
    def commit(root, version, code):
        source_tree(root, version, code)
        git_in(root, "add", ".")
        git_in(root, "commit", "-qm", version)
    commit(official, "1.3.0", 13)
    git_in(official, "tag", "v1.3.0")
    commit(fork, "1.3.0", 2)
    git_in(fork, "tag", "v1.3.0")
    original_tag = git_in(fork, "rev-parse", "v1.3.0")
    commit(fork, "1.4.0", 13)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setattr(release_cli, "OFFICIAL_TAG_REMOTE", str(official))
    args = ["resolve", "--root", str(fork), "--tag", "v1.4.0"]
    assert release_cli.main(args) == 0
    assert release_cli.main([*args, "--official-tags"]) == 1
    assert "versionCode" in capsys.readouterr().err
    commit(fork, "1.4.0", 14)
    assert release_cli.main([*args, "--official-tags"]) == 0
    assert git_in(fork, "rev-parse", "v1.3.0") == original_tag


def test_unpublished_candidate_rehearses_its_exact_packaging_version(packaging_tree):
    """Validate candidate packaging in scratch space without inventing release metadata."""
    version = versions.csproj_version(versions.read(ROOT, versions.CSPROJ))
    versions.check_versions(ROOT, version)
    current = pkg.detect_version(packaging_tree)
    if current == version:
        assert pkg.verify(packaging_tree, version) == []
    else:
        rehearsal = facts()
        assert pkg.bump(packaging_tree, version, rehearsal)
        assert pkg.verify(packaging_tree, version, rehearsal) == []
