"""The release workflow and its shell helpers: pinned, gated, and clean when a secret is absent."""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/release-pipeline.yml"
SCRIPTS = ROOT / "scripts/release"
BASH = shutil.which("bash")
# The scripts run on Linux runners (and msstore on Git Bash); these tests stand
# in GNU tools on PATH, which neither macOS's BSD userland nor Git Bash match.
def needs_bash(test):
    """Mark release-script proofs that depend on Linux command-line tools."""
    requires_tools = pytest.mark.skipif(
        BASH is None or not sys.platform.startswith("linux"),
        reason="exercises the release scripts with Linux stand-in tools",
    )
    return pytest.mark.linux_release_tools(requires_tools(test))


PUBLISHING = ("play", "msstore", "winget", "homebrew")
# Anything a person can type into a run, or a release can carry, must reach a script by environment only.
UNTRUSTED = ("inputs.", "github.event.release", "steps.which.outputs", "needs.validate.outputs.tag", "github.head_ref")


def jobs() -> dict[str, str]:
    """Each job's text, split on the two-space-indented job names."""
    text = WORKFLOW.read_text(encoding="utf-8")
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([a-z][a-z0-9-]*):\n", body, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def run_blocks(text: str):
    """Every `run:` script body in a workflow fragment."""
    lines = text.splitlines()
    for number, line in enumerate(lines):
        match = re.match(r"^(\s*)(?:- )?run:\s*(.*)$", line)
        if not match:
            continue
        indent = len(match.group(1)) + (2 if line.lstrip().startswith("- ") else 0)
        block = [match.group(2)]
        for follow in lines[number + 1:]:
            if follow.strip() and len(follow) - len(follow.lstrip()) <= indent:
                break
            block.append(follow)
        yield "\n".join(block)


def test_every_action_is_pinned_to_a_commit():
    uses = re.findall(r"^\s*(?:- )?uses:\s*(\S+)", WORKFLOW.read_text(encoding="utf-8"), flags=re.M)
    assert uses
    assert not [u for u in uses if not re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", u)]


@pytest.mark.parametrize("name", ["android-build", "play"])
def test_bundletool_downloads_allow_only_https(name):
    """Keep bundletool downloads and their redirects HTTPS-only in both jobs."""
    commands = re.findall(r"^\s*curl .*bundletool\.jar.*$", jobs()[name], flags=re.M)
    assert len(commands) == 1
    assert "--proto '=https' --proto-redir '=https'" in commands[0]


def test_android_bundle_uses_the_validated_version_for_build_and_manifest():
    """The validated version includes prerelease suffixes that Gradle defaults may omit."""
    steps = re.split(r"^      - ", jobs()["android-build"], flags=re.M)
    build = next(step for step in steps if "./scripts/build-android.sh bundleRelease" in step)
    verify = next(step for step in steps if "bundle versionName is not" in step)
    version = "${{ needs.validate.outputs.version }}"
    assert f"env:\n          ROMARR_ANDROID_VERSION: {version}" in build
    assert f"VERSION: {version}" in verify
    assert '[ "$(dump /manifest/@android:versionName)" = "$VERSION" ]' in verify
    assert "ROMARR_ANDROID_SIGNING" not in build


def test_the_workflow_is_read_only_by_default():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert re.search(r"^permissions:\n  contents: read\n", text, flags=re.M)
    assert "pull_request_target" not in text


@pytest.mark.parametrize("name", PUBLISHING)
def test_publishing_jobs_wait_for_the_release_environment_and_never_run_for_pull_requests(name):
    job = jobs()[name]
    assert re.search(r"^    environment: release$", job, flags=re.M)
    assert "github.repository == 'BlizzHacker/romarr' && github.repository_id == '1314859463'" in job
    assert "github.event_name != 'pull_request'" in job
    assert "require_secrets.sh" in job and "steps.cfg.outputs.configured == 'true'" in job


@pytest.mark.parametrize("name", ["packaging-pr", "render-packaging"])
def test_rehearsal_uses_matching_packaging_checkout(name):
    job = jobs()[name]
    match = ("ref: ${{ needs.validate.outputs.source_rehearsal == 'true' && github.event.pull_request.head.sha || "
             "needs.validate.outputs.dry_run == 'true' && github.sha || "
             "github.event.repository.default_branch }}\n          path: main")
    assert match in job
    if name == "packaging-pr":
        assert ("needs.validate.outputs.dry_run == 'false' && github.event_name != "
                "'pull_request' && secrets.RELEASE_PAT" in job)
    else:
        assert "RELEASE_PAT" not in job
        render_branch, publish_branch = job.split('if [ "$DRY_RUN" = true ]; then', 1)[1].split("else", 1)
        assert "--branch" not in render_branch
        assert "--render --check-zip" in render_branch
        assert '--branch "$DEFAULT_BRANCH" --wait-minutes 60 --check-zip' in publish_branch


def test_packaging_patch_survives_pr_creation_failure():
    job = jobs()["packaging-pr"]
    _, after_open = job.split("pipeline/scripts/release/open_packaging_pr.sh main packaging.patch", 1)
    assert "if: ${{ !cancelled() && steps.bump.outputs.changed != '0' && hashFiles('packaging.patch') != '' }}" in after_open
    assert "name: packaging-patch\n          path: packaging.patch" in after_open


def test_only_publishing_jobs_see_publishing_secrets():
    for name, job in jobs().items():
        secrets = set(re.findall(r"secrets\.([A-Z0-9_]+)", job)) - {"GITHUB_TOKEN"}
        if name in PUBLISHING:
            assert secrets, name
        else:
            assert secrets <= {"RELEASE_PAT"}, (name, secrets)


def test_untrusted_values_never_reach_a_shell_as_text():
    for name, job in jobs().items():
        for block in run_blocks(job):
            for fragment in UNTRUSTED:
                assert f"${{{{ {fragment}" not in block and fragment not in re.findall(r"\$\{\{\s*([^}]+?)\s*\}\}", block), \
                    f"{name}: {fragment} is interpolated into a script"


def test_multi_line_commands_use_block_scalars():
    """YAML folds a multi-line plain `run:` into one line, so a trailing backslash escapes the next space."""
    for name, job in jobs().items():
        for block in run_blocks(job):
            first, *rest = block.split("\n")
            if first.strip() and not first.lstrip().startswith(("|", ">")):
                assert not [line for line in rest if line.strip()], f"{name}: write `run: |` for a command on several lines"


def test_the_workflow_never_touches_release_assets_or_the_signing_keystore():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "gh release upload" not in text and "gh release delete" not in text
    assert "signing.properties" not in text and "ROMARR_ANDROID_SIGNING" not in text


@pytest.mark.parametrize("script", sorted(p.name for p in SCRIPTS.glob("*.sh")))
def test_shell_helpers_are_strict_executable_and_lf(script):
    path = SCRIPTS / script
    data = path.read_bytes()
    assert b"\r" not in data
    if script not in ("lib.sh", "msstore_lib.sh"):  # sourced libraries, not entry points
        assert b"set -euo pipefail" in data
        if os.name == "nt":  # a Windows checkout has no mode bits; git keeps them
            staged = subprocess.run(["git", "ls-files", "-s", "--", f"scripts/release/{script}"], cwd=ROOT,
                                    capture_output=True, text=True, check=True).stdout
            assert staged.startswith("100755"), f"{script} must be executable"
        else:
            assert path.stat().st_mode & stat.S_IXUSR, f"{script} must be executable"


def env_for(tmp_path, **extra):
    base = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "RUNNER_TEMP": str(tmp_path),
            "GITHUB_OUTPUT": str(tmp_path / "out"), "GITHUB_STEP_SUMMARY": str(tmp_path / "summary")}
    return base | extra


def run(script, *args, tmp_path, check=True, **env):
    return subprocess.run([BASH, str(SCRIPTS / script), *args], cwd=tmp_path, env=env_for(tmp_path, **env),
                          capture_output=True, text=True, check=check)


def run_workflow_block(tmp_path, workflow, marker, **env):
    """Execute a checked-in workflow block with isolated fixture inputs."""
    block = next(block for block in run_blocks(workflow) if marker in block)
    script = textwrap.dedent(block.split("\n", 1)[1])
    return subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=15,
                          env=env_for(tmp_path, **env))


def run_validate_block(tmp_path, marker, **env):
    return run_workflow_block(tmp_path, jobs()["validate"], marker, **env)


def run_release_selection(tmp_path, **env):
    return run_validate_block(tmp_path, 'case "$EVENT_NAME"', **env)


@pytest.mark.parametrize(
    ("latest", "listing", "outputs", "message"),
    [
        ("found", "unused", "tag=v1.2.3\ndry_run=true\n", ""),
        ("missing", "empty", "dry_run=true\nno_release=true\n", "Skipping release rehearsal"),
        ("missing", "prerelease_only", "dry_run=true\nno_release=true\n", "Skipping release rehearsal"),
        ("missing", "draft_only", "dry_run=true\nno_release=true\n", "Skipping release rehearsal"),
        ("missing", "stable", None, "HTTP 404"),
        ("missing", "denied", None, "HTTP 403"),
        ("denied", "unused", None, "HTTP 403"),
        ("unavailable", "unused", None, "HTTP 500"),
    ],
)
@needs_bash
def test_pr_release_lookup_skips_only_when_no_stable_release_is_confirmed(tmp_path, latest, listing, outputs, message):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        """#!/usr/bin/env bash
        case "$2" in
          */releases/latest)
            case "$LATEST" in
              found) echo v1.2.3 ;;
              missing) echo 'gh: Not Found (HTTP 404)' >&2; exit 1 ;;
              denied) echo 'gh: Forbidden (HTTP 403)' >&2; exit 1 ;;
              unavailable) echo 'gh: Internal Server Error (HTTP 500)' >&2; exit 1 ;;
            esac ;;
          */releases\\?*)
            case "$LISTING" in
              empty) echo '[[]]' ;;
              draft_only) echo '[[{"draft":true,"prerelease":false}]]' ;;
              prerelease_only) echo '[[{"draft":false,"prerelease":true}]]' ;;
              stable) echo '[[],[{"draft":false,"prerelease":false}]]' ;;
              denied) echo 'gh: Forbidden (HTTP 403)' >&2; exit 1 ;;
              *) exit 70 ;;
            esac ;;
          *) exit 71 ;;
        esac
        """,
        encoding="utf-8",
    )
    gh.chmod(0o755)
    done = run_release_selection(tmp_path, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                    EVENT_NAME="pull_request", GITHUB_REPOSITORY="example/romarr", LATEST=latest, LISTING=listing)
    out = tmp_path / "out"
    if outputs is None:
        assert done.returncode != 0
        assert not out.exists()
    else:
        assert done.returncode == 0, done.stderr
        assert out.read_text() == outputs
    assert message in done.stdout + done.stderr


@pytest.mark.parametrize(
    ("event", "release_tag", "input_tag", "input_dry_run", "expected"),
    [
        ("release", "v1.2.3", "", "", "tag=v1.2.3\ndry_run=false\n"),
        ("workflow_dispatch", "", "v1.2.3", "true", "tag=v1.2.3\ndry_run=true\n"),
        ("release", "", "", "", None),
    ],
)
@needs_bash
def test_explicit_release_runs_do_not_use_the_pr_skip(tmp_path, event, release_tag, input_tag, input_dry_run, expected):
    done = run_release_selection(tmp_path, PATH="", EVENT_NAME=event, RELEASE_TAG=release_tag,
                    INPUT_TAG=input_tag, INPUT_DRY_RUN=input_dry_run)
    if expected is None:
        assert done.returncode != 0
        assert not (tmp_path / "out").exists()
    else:
        assert done.returncode == 0, done.stderr
        assert (tmp_path / "out").read_text() == expected


@needs_bash
def test_a_missing_secret_skips_cleanly_and_says_what_to_add(tmp_path):
    done = run("require_secrets.sh", "Google Play", "ONE", "TWO", "THREE", tmp_path=tmp_path, ONE="x", TWO="")
    assert done.returncode == 0
    assert "Google Play was NOT published" in done.stdout and "TWO THREE" in done.stdout
    assert (tmp_path / "out").read_text() == "configured=false\n"
    assert "skipped, nothing published" in (tmp_path / "summary").read_text()


@needs_bash
def test_all_secrets_present_means_configured(tmp_path):
    run("require_secrets.sh", "winget", "ONE", tmp_path=tmp_path, ONE="x")
    assert (tmp_path / "out").read_text() == "configured=true\n"


FAKE_FASTLANE = """#!/usr/bin/env bash
echo "fastlane $*" >> "$FASTLANE_LOG"
echo "validate=${SUPPLY_VALIDATE_ONLY:-}" >> "$FASTLANE_LOG"
if [ -n "${FASTLANE_FAIL:-}" ]; then echo "$FASTLANE_FAIL"; exit 1; fi
"""


@pytest.fixture
def fake_fastlane(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    tool = bin_dir / "fastlane"
    tool.write_text(FAKE_FASTLANE)
    tool.chmod(0o755)
    return {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FASTLANE_LOG": str(tmp_path / "fastlane.log")}


@needs_bash
def test_play_dry_run_validates_without_publishing(tmp_path, fake_fastlane):
    run("play_publish.sh", "signed.aab", "meta", tmp_path=tmp_path, DRY_RUN="true", VERSION="1.2.3", VERSION_CODE="9",
        **fake_fastlane)
    log = (tmp_path / "fastlane.log").read_text()
    assert "--track alpha" in log and "--release_status completed" in log and "validate=true" in log
    assert "--aab signed.aab" in log and "--metadata_path meta" in log and "--rollout" not in log
    assert "dry run" in (tmp_path / "summary").read_text()


@needs_bash
def test_play_real_run_targets_the_chosen_track(tmp_path, fake_fastlane):
    run("play_publish.sh", "signed.aab", "meta", tmp_path=tmp_path, DRY_RUN="false", PLAY_TRACK="beta",
        PLAY_RELEASE_STATUS="draft", VERSION="1.2.3", VERSION_CODE="9", **fake_fastlane)
    log = (tmp_path / "fastlane.log").read_text()
    assert "--track beta" in log and "--release_status draft" in log and "validate=\n" in log


@needs_bash
def test_a_staged_rollout_is_production_only(tmp_path, fake_fastlane):
    refused = run("play_publish.sh", "signed.aab", "meta", tmp_path=tmp_path, check=False, DRY_RUN="false",
                  PLAY_ROLLOUT="0.1", **fake_fastlane)
    assert refused.returncode != 0 and "production-only" in refused.stderr
    assert not (tmp_path / "fastlane.log").exists()
    run("play_publish.sh", "signed.aab", "meta", tmp_path=tmp_path, DRY_RUN="false", PLAY_TRACK="production",
        PLAY_ROLLOUT="0.1", **fake_fastlane)
    assert "--rollout 0.1" in (tmp_path / "fastlane.log").read_text()


@needs_bash
@pytest.mark.parametrize("bad", [{"PLAY_TRACK": "al pha;rm"}, {"PLAY_RELEASE_STATUS": "done"},
                                 {"PLAY_TRACK": "production", "PLAY_ROLLOUT": "10%"}])
def test_play_settings_are_validated_before_anything_runs(tmp_path, fake_fastlane, bad):
    done = run("play_publish.sh", "signed.aab", "meta", tmp_path=tmp_path, check=False, DRY_RUN="false",
               **fake_fastlane, **bad)
    assert done.returncode != 0 and not (tmp_path / "fastlane.log").exists()


@needs_bash
def test_a_bundle_already_on_play_is_left_alone(tmp_path, fake_fastlane):
    done = run("play_publish.sh", "signed.aab", "meta", tmp_path=tmp_path, DRY_RUN="false", VERSION="1.2.3",
               VERSION_CODE="9", FASTLANE_FAIL="Google Api Error: Version code 9 has already been used.", **fake_fastlane)
    assert done.returncode == 0 and "already on Play" in done.stdout


@needs_bash
def test_any_other_play_error_fails_the_job(tmp_path, fake_fastlane):
    done = run("play_publish.sh", "signed.aab", "meta", tmp_path=tmp_path, check=False, DRY_RUN="false",
               FASTLANE_FAIL="Google Api Error: forbidden", **fake_fastlane)
    assert done.returncode == 1


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), "-c", "user.email=a@b.c", "-c", "user.name=t", *args],
                          check=True, capture_output=True, text=True)


FORMULA = 'class Romarr < Formula\n  url "https://github.com/BlizzHacker/romarr/archive/refs/tags/v%s.tar.gz"\n  sha256 "%s"\nend\n'


@pytest.fixture
def tap(tmp_path):
    """A local bare repository standing in for BlizzHacker/homebrew-romarr, holding 1.0.0."""
    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "-q", "-b", "main")
    (seed / "Formula").mkdir()
    (seed / "Formula/romarr.rb").write_text(FORMULA % ("1.0.0", "a" * 64))
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "1.0.0")
    bare = tmp_path / "tap.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(bare)], check=True)
    return bare


def formula_file(tmp_path, version):
    path = tmp_path / f"romarr-{version}.rb"
    path.write_text(FORMULA % (version, "b" * 64))
    return path


@needs_bash
def test_homebrew_dry_run_shows_the_change_without_a_token(tmp_path, tap, monkeypatch):
    monkeypatch.delenv("TAP_TOKEN", raising=False)
    done = run("homebrew_publish.sh", str(formula_file(tmp_path, "1.1.0")), tmp_path=tmp_path,
               TAP_URL=str(tap), VERSION="1.1.0", DRY_RUN="true")
    assert "::add-mask::" not in done.stdout
    assert "dry run" in (tmp_path / "summary").read_text()
    assert "v1.0.0" in git(tap, "show", "main:Formula/romarr.rb").stdout


def test_homebrew_workflow_rehearses_without_publishing_credentials():
    homebrew = jobs()["homebrew"]
    assert "if: needs.validate.outputs.dry_run != 'true'" in homebrew
    assert homebrew.count("if: needs.validate.outputs.dry_run == 'true' || steps.cfg.outputs.configured == 'true'") == 2
    assert "TAP_TOKEN: ${{ needs.validate.outputs.dry_run != 'true' && secrets.HOMEBREW_TAP_TOKEN || '' }}" in homebrew


def test_release_rehearsals_do_not_open_or_close_publishing_incidents():
    alert = jobs()["alert"]
    assert "(github.event_name != 'workflow_dispatch' || !inputs.dry_run)" in alert.split("steps:", 1)[0]


@needs_bash
def test_homebrew_publishes_a_newer_version_once(tmp_path, tap):
    new = formula_file(tmp_path, "1.1.0")
    run("homebrew_publish.sh", str(new), tmp_path=tmp_path, TAP_TOKEN="t", TAP_URL=str(tap), VERSION="1.1.0", DRY_RUN="false")
    assert "v1.1.0" in git(tap, "show", "main:Formula/romarr.rb").stdout
    shutil.rmtree(tmp_path / "tap")
    again = run("homebrew_publish.sh", str(new), tmp_path=tmp_path, TAP_TOKEN="t", TAP_URL=str(tap), VERSION="1.1.0",
                DRY_RUN="false")
    assert "already at 1.1.0" in again.stdout and git(tap, "rev-list", "--count", "main").stdout.strip() == "2"


@needs_bash
def test_homebrew_never_downgrades_the_tap(tmp_path, tap):
    older = formula_file(tmp_path, "0.9.0")
    done = run("homebrew_publish.sh", str(older), tmp_path=tmp_path, TAP_TOKEN="t", TAP_URL=str(tap), VERSION="0.9.0",
               DRY_RUN="false")
    assert "refusing to downgrade" in done.stdout
    assert "v1.0.0" in git(tap, "show", "main:Formula/romarr.rb").stdout


@needs_bash
def test_homebrew_refuses_a_formula_for_another_version(tmp_path, tap):
    done = run("homebrew_publish.sh", str(formula_file(tmp_path, "1.1.0")), tmp_path=tmp_path, check=False, TAP_TOKEN="t",
               TAP_URL=str(tap), VERSION="1.2.0", DRY_RUN="false")
    assert done.returncode != 0


@needs_bash
def test_the_packaging_pr_step_saves_a_patch_and_stops_when_it_must(tmp_path):
    work = tmp_path / "main"
    work.mkdir()
    git(work, "init", "-q", "-b", "main")
    (work / "a.txt").write_text("one\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "base")
    (work / "a.txt").write_text("two\n")
    common = dict(VERSION="1.2.3", DEFAULT_BRANCH="main", GITHUB_REPOSITORY="o/r", GH_TOKEN="")
    dry = run("open_packaging_pr.sh", str(work), str(tmp_path / "dry.patch"), tmp_path=tmp_path, DRY_RUN="true", **common)
    assert "+two" in (tmp_path / "dry.patch").read_text() and "dry run" in dry.stdout
    nopat = run("open_packaging_pr.sh", str(work), str(tmp_path / "nopat.patch"), tmp_path=tmp_path, DRY_RUN="false",
                RELEASE_PAT_SET="false", **common)
    assert "RELEASE_PAT is not set" in nopat.stdout and "+two" in (tmp_path / "nopat.patch").read_text()
    fake_gh = tmp_path / "gh"
    fake_gh.write_text("#!/usr/bin/env bash\nprintf 'HTTP 401: Bad credentials\\n' >&2\nexit 1\n")
    fake_gh.chmod(0o755)
    bad_pat = run(
        "open_packaging_pr.sh", str(work), str(tmp_path / "badpat.patch"),
        tmp_path=tmp_path, check=False, DRY_RUN="false", RELEASE_PAT_SET="true",
        PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}", **common,
    )
    assert bad_pat.returncode != 0 and "HTTP 401" in bad_pat.stderr
    assert "+two" in (tmp_path / "badpat.patch").read_text()
    assert git(work, "branch", "--list", "release/*").stdout.strip() == ""


KEYTOOL = shutil.which("keytool") and shutil.which("jarsigner")


@needs_bash
@pytest.mark.skipif(not KEYTOOL, reason="a JDK (keytool, jarsigner) is required")
def test_the_bundle_is_signed_and_the_wrong_upload_key_is_refused(tmp_path):
    keystore = tmp_path / "ks.p12"
    subprocess.run(["keytool", "-genkeypair", "-keystore", str(keystore), "-storetype", "PKCS12", "-storepass", "testpass",
                    "-keypass", "testpass", "-alias", "upload", "-keyalg", "RSA", "-keysize", "2048", "-validity", "30",
                    "-dname", "CN=test"], check=True, capture_output=True)
    listing = subprocess.run(["keytool", "-list", "-v", "-keystore", str(keystore), "-storepass", "testpass"], check=True,
                             capture_output=True, text=True).stdout
    fingerprint = re.search(r"SHA256: ([0-9A-F:]+)", listing).group(1)
    unsigned = tmp_path / "app.aab"
    import zipfile
    with zipfile.ZipFile(unsigned, "w") as archive:
        archive.writestr("base/manifest/AndroidManifest.xml", "x")
    env = dict(KEYSTORE_B64=subprocess.run(["base64", "-w0", str(keystore)], capture_output=True, text=True).stdout,
               KEYSTORE_PASSWORD="testpass", KEY_ALIAS="upload", KEY_PASSWORD="testpass")
    refused = run("sign_aab.sh", str(unsigned), "signed.aab", tmp_path=tmp_path, check=False,
                  EXPECTED_UPLOAD_KEY_SHA256="00:11", **env)
    assert refused.returncode != 0 and not (tmp_path / "signed.aab").exists()
    run("sign_aab.sh", str(unsigned), "signed.aab", tmp_path=tmp_path, EXPECTED_UPLOAD_KEY_SHA256=fingerprint, **env)
    assert subprocess.run(["jarsigner", "-verify", str(tmp_path / "signed.aab")], capture_output=True, text=True
                          ).stdout.count("jar verified") == 1
    assert fingerprint.replace(":", "").lower() in (tmp_path / "summary").read_text()


def test_the_store_job_runs_where_the_cli_can_keep_its_credential():
    """On Linux `msstore reconfigure` validated the key and then died writing it:
    "The name org.freedesktop.secrets was not provided by any .service files"."""
    job = jobs()["msstore"]
    assert "runs-on: windows-latest" in job
    assert re.search(r"defaults:\n\s+run:\n\s+shell: bash", job)
    text = WORKFLOW.read_text(encoding="utf-8")
    assert re.search(r"^  MSSTORE_WIN_SHA256: [0-9a-f]{64}$", text, flags=re.M)
    script = (SCRIPTS / "msstore_lib.sh").read_text(encoding="utf-8")
    assert "MSStoreCLI-win-x64.zip" in script and "MSSTORE_WIN_SHA256" in script
    assert "msstore_lib.sh" in (SCRIPTS / "msstore_publish.sh").read_text(encoding="utf-8")


def test_fastlane_is_on_path_after_it_is_installed():
    """`gem install` succeeded and the upload step still failed with
    "fastlane: command not found"."""
    job = jobs()["play"]
    install = next(block for block in run_blocks(job) if "gem install fastlane" in block)
    assert "--user-install" in install
    assert "GITHUB_PATH" in install and "Gem.user_dir" in install


FAKE_MSSTORE = """#!/usr/bin/env bash
echo "msstore $*" >> "$MSSTORE_LOG"
case "$1 $2" in
  "submission get") printf '%s' "$MSSTORE_SUBMISSION" ;;
esac
exit 0
"""


@pytest.fixture
def fake_msstore(tmp_path):
    """msstore plus the download tools msstore_publish.sh runs first, all offline."""
    bin_dir = tmp_path / "msstore-bin"
    bin_dir.mkdir()
    tools = {
        "msstore": FAKE_MSSTORE,
        "curl": "#!/usr/bin/env bash\nwhile [ $# -gt 1 ]; do [ \"$1\" = -o ] && : > \"$2\"; shift; done\n",
        "sha256sum": "#!/usr/bin/env bash\ncat > /dev/null\n",
        "tar": "#!/usr/bin/env bash\nexit 0\n",
    }
    for name, body in tools.items():
        tool = bin_dir / name
        tool.write_text(body)
        tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
    (tmp_path / "ROMarr.msix").write_text("msix")
    (tmp_path / "runner-temp").mkdir()
    return {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "MSSTORE_LOG": str(tmp_path / "msstore.log"),
            "RUNNER_TEMP": str(tmp_path / "runner-temp"), "PRODUCT_ID": "9PN1VX549NSW", "VERSION": "1.2.3",
            "MSSTORE_VERSION": "0.4.4", "MSSTORE_SHA256": "0" * 64, "AZURE_AD_TENANT_ID": "t",
            "AZURE_AD_APPLICATION_CLIENT_ID": "c", "AZURE_AD_APPLICATION_SECRET": "s", "SELLER_ID": "1"}


DRAFT = '{"id": "1", "status": "PendingCommit", "applicationPackages": [{"fileName": "ROMarr-1.2.3-win-x64-unsigned.msix"}]}'
COMMITTED = DRAFT.replace("PendingCommit", "CommitStarted")


@needs_bash
def test_an_uncommitted_draft_with_this_version_is_committed(tmp_path, fake_msstore):
    """The 1.24.2 draft sat at PendingCommit; the old check called it done and skipped it."""
    run("msstore_publish.sh", "ROMarr.msix", tmp_path=tmp_path, DRY_RUN="false", MSSTORE_SUBMISSION=DRAFT,
        **fake_msstore)
    log = (tmp_path / "msstore.log").read_text()
    assert "msstore submission publish 9PN1VX549NSW" in log
    assert "msstore publish" not in log.replace("msstore submission publish", "")


@needs_bash
def test_a_dry_run_only_reports_the_uncommitted_draft(tmp_path, fake_msstore):
    run("msstore_publish.sh", "ROMarr.msix", tmp_path=tmp_path, DRY_RUN="true", MSSTORE_SUBMISSION=DRAFT,
        **fake_msstore)
    assert "submission publish" not in (tmp_path / "msstore.log").read_text()
    assert "uncommitted draft" in (tmp_path / "summary").read_text()


@needs_bash
def test_a_committed_submission_for_this_version_is_left_alone(tmp_path, fake_msstore):
    run("msstore_publish.sh", "ROMarr.msix", tmp_path=tmp_path, DRY_RUN="false", MSSTORE_SUBMISSION=COMMITTED,
        **fake_msstore)
    log = (tmp_path / "msstore.log").read_text()
    assert "submission publish" not in log and "msstore publish" not in log
    assert "left alone" in (tmp_path / "summary").read_text()


@needs_bash
def test_a_new_version_is_published(tmp_path, fake_msstore):
    run("msstore_publish.sh", "ROMarr.msix", tmp_path=tmp_path, DRY_RUN="false",
        MSSTORE_SUBMISSION=DRAFT.replace("1.2.3", "1.2.2"), **fake_msstore)
    assert "msstore publish ROMarr.msix --appId 9PN1VX549NSW" in (tmp_path / "msstore.log").read_text()


# --- guards that keep the stores publishing every release ------------------

import sys as _sys

_sys.path.insert(0, str(SCRIPTS))
import rel_versions as _versions  # noqa: E402

CSPROJ_T = "<Project><PropertyGroup><Version>{}</Version></PropertyGroup></Project>"
GRADLE_T = ("versionCode Integer.parseInt(System.getenv('ROMARR_ANDROID_VERSION_CODE') ?: '{code}')\n"
            "versionName (System.getenv('ROMARR_ANDROID_VERSION') ?: '{name}')\n")


def _forward(name, code, project=None, latest="v1.24.2", latest_code=34):
    return _versions.check_forward(CSPROJ_T.format(project or name), GRADLE_T.format(name=name, code=code),
                                   latest, GRADLE_T.format(name=latest[1:], code=latest_code))


def test_a_version_bump_needs_a_versioncode_bump():
    problems = _forward("1.24.3", 34)
    assert problems and "set it to 35 or higher" in problems[0]
    assert _forward("1.24.3", 35) == []


def test_the_version_cannot_go_backwards_or_disagree():
    assert any("older than the latest release" in p for p in _forward("1.24.1", 35))
    assert any("<Version> is 1.24.4" in p for p in _forward("1.24.3", 35, project="1.24.4"))


def test_an_unchanged_version_passes():
    assert _forward("1.24.2", 34) == []


def test_the_latest_stable_tag_ignores_prereleases():
    assert _versions.latest_stable_tag(["v1.24.2", "v1.25.0-rc.1", "v1.9.9", "nightly"]) == "v1.24.2"


def test_ci_refuses_a_forgotten_versioncode_bump():
    text = (ROOT / ".github/workflows/docker.yml").read_text(encoding="utf-8")
    assert "release_cli.py check-bump" in text.split("\n  image:", 1)[0]


@needs_bash
def test_a_required_channel_with_a_missing_secret_fails(tmp_path):
    done = run("require_secrets.sh", "Google Play", "PLAY_SERVICE_ACCOUNT_JSON", tmp_path=tmp_path, check=False,
               STORE_SECRETS_REQUIRED="true")
    assert done.returncode != 0 and "PLAY_SERVICE_ACCOUNT_JSON" in done.stderr
    skipped = run("require_secrets.sh", "Google Play", "PLAY_SERVICE_ACCOUNT_JSON", tmp_path=tmp_path)
    assert skipped.returncode == 0 and "configured=false" in (tmp_path / "out").read_text()


def test_the_store_jobs_read_the_required_switch():
    for name in ("play", "msstore"):
        assert "STORE_SECRETS_REQUIRED: ${{ vars.STORE_SECRETS_REQUIRED }}" in jobs()[name]


WEBSITE_DRAFT = ("Ingestion API can only update, delete, and commit submissions that are created through "
                 "the API. Please delete the current in-progress submission")


@needs_bash
def test_a_website_made_draft_fails_with_what_to_click(tmp_path, fake_msstore):
    bin_dir = Path(fake_msstore["PATH"].split(os.pathsep)[0])
    (bin_dir / "msstore").write_text(FAKE_MSSTORE.replace(
        "exit 0", '[ "$1 $2" = "submission publish" ] && { echo "$MSSTORE_FAIL"; exit 1; }\nexit 0'))
    done = run("msstore_publish.sh", "ROMarr.msix", tmp_path=tmp_path, check=False, DRY_RUN="false",
               MSSTORE_SUBMISSION=DRAFT, MSSTORE_FAIL=WEBSITE_DRAFT, **fake_msstore)
    assert done.returncode != 0
    assert "Partner Center website" in done.stderr and "Submit for certification" in done.stderr


@needs_bash
def test_the_weekly_check_flags_a_waiting_draft(tmp_path, fake_msstore):
    done = run("store_health.sh", tmp_path=tmp_path, check=False, MSSTORE_SUBMISSION=DRAFT, **fake_msstore)
    assert done.returncode != 0 and "uncommitted Store submission" in done.stderr


@needs_bash
def test_the_weekly_check_warns_before_the_key_expires(tmp_path, fake_msstore):
    import datetime

    soon = (datetime.date.today() + datetime.timedelta(days=10)).isoformat()
    done = run("store_health.sh", tmp_path=tmp_path, check=False, MSSTORE_SUBMISSION=COMMITTED,
               MS_STORE_KEY_EXPIRES=soon, **fake_msstore)
    assert done.returncode != 0 and "expires in" in done.stderr
    later = (datetime.date.today() + datetime.timedelta(days=400)).isoformat()
    ok = run("store_health.sh", tmp_path=tmp_path, MSSTORE_SUBMISSION=COMMITTED, MS_STORE_KEY_EXPIRES=later,
             **fake_msstore)
    assert "no stray draft" in ok.stdout


def _workflow_jobs(path):
    text = (ROOT / path).read_text(encoding="utf-8")
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([a-z][a-z0-9-]*):\n", body, flags=re.M)
    return text, dict(zip(parts[1::2], parts[2::2]))


@pytest.mark.parametrize(("path", "watched"), [
    (".github/workflows/release-pipeline.yml", ("play", "msstore", "winget", "homebrew")),
    (".github/workflows/store-health.yml", ("msstore", "play")),
])
def test_a_failure_opens_an_issue_and_a_fix_closes_it(path, watched):
    _, found = _workflow_jobs(path)
    alert = found["alert"]
    assert "issues: write" in alert and "if: always() && github.event_name != 'pull_request'" in alert
    for name in watched:
        assert name in alert.split("needs:", 1)[1].split("\n", 1)[0]
    assert "gh issue create" in alert and "gh issue close" in alert


def test_the_health_check_runs_weekly_with_the_release_secrets():
    text, found = _workflow_jobs(".github/workflows/store-health.yml")
    assert re.search(r"schedule:\n\s+- cron:", text)
    assert "runs-on: windows-latest" in found["msstore"]
    for name in ("msstore", "play"):
        assert "environment: release" in found[name]
    uses = re.findall(r"^\s*(?:- )?uses:\s*(\S+)", text, flags=re.M)
    assert uses and all(re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", u) for u in uses)


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl is required")
def test_the_play_health_check_signs_a_valid_jwt(tmp_path):
    import base64
    import importlib.util
    import json

    key = tmp_path / "k.pem"
    subprocess.run(["openssl", "genrsa", "-out", str(key), "2048"], check=True, capture_output=True)
    spec = importlib.util.spec_from_file_location("play_health", SCRIPTS / "play_health.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    token = module.assertion({"private_key_id": "kid1", "client_email": "a@b.iam.gserviceaccount.com",
                              "private_key": key.read_text()}, 1_700_000_000)
    header, claims, signature = token.split(".")
    pad = lambda s: s + "=" * (-len(s) % 4)  # noqa: E731
    assert json.loads(base64.urlsafe_b64decode(pad(header)))["kid"] == "kid1"
    assert json.loads(base64.urlsafe_b64decode(pad(claims)))["scope"].endswith("/androidpublisher")
    assert len(base64.urlsafe_b64decode(pad(signature))) == 256



def test_a_prerelease_of_a_released_version_is_backwards():
    assert any("older than the latest release" in p for p in _forward("1.24.2-rc.1", 35))
    assert _forward("1.24.3-rc.1", 35) == []


def test_alerts_close_only_on_proof():
    _, release = _workflow_jobs(".github/workflows/release-pipeline.yml")
    assert '"$DRY_RUN" != true' in release["alert"] and '"$SKIP" != true' in release["alert"]
    assert 'all(.result == "success")' in release["alert"]
    _, health = _workflow_jobs(".github/workflows/store-health.yml")
    assert '.outputs.configured == "true"' in health["alert"]
    for name in ("msstore", "play"):
        assert "require_secrets.sh" in health[name] and "configured: ${{ steps.cfg.outputs.configured }}" in health[name]


def test_play_edits_never_overlap():
    _, release = _workflow_jobs(".github/workflows/release-pipeline.yml")
    _, health = _workflow_jobs(".github/workflows/store-health.yml")
    for job in (release["play"], health["play"]):
        assert "group: google-play-edit-org.romarr.android" in job and "cancel-in-progress: false" in job


@needs_bash
def test_a_failed_draft_lookup_is_not_healthy(tmp_path, fake_msstore):
    bin_dir = Path(fake_msstore["PATH"].split(os.pathsep)[0])
    (bin_dir / "msstore").write_text(FAKE_MSSTORE.replace(
        "exit 0", '[ "$1 $2" = "submission get" ] && { echo "Error while retrieving submission."; exit 1; }\nexit 0'))
    done = run("store_health.sh", tmp_path=tmp_path, check=False, MSSTORE_SUBMISSION=COMMITTED, **fake_msstore)
    assert done.returncode != 0 and "open drafts were not checked" in done.stderr
    assert "Error while retrieving submission." in done.stderr


def test_fork_source_path_cannot_publish():
    """Fork source rehearsals use candidate source, official release facts and no secrets."""
    workflow = WORKFLOW.read_text(encoding="utf-8")
    validate = jobs()["validate"]
    assert "CI_EVIDENCE_BASE:" in validate
    assert "CI_EVIDENCE_HEAD:" in validate
    assert "release_cli.py source-tag --root pipeline" in validate
    assert 'repos/BlizzHacker/romarr/releases/tags/$tag' in validate
    assert "repository: ${{ steps.source.outcome == 'success' && 'BlizzHacker/romarr' || github.repository }}" in validate
    assert "needs.validate.outputs.source_rehearsal == 'true' && github.event.pull_request.head.sha" in jobs()["android-build"]
    assert "Rehearse unpublished source packaging" in validate
    assert "github.repository_id == '1314859463'" in jobs()["alert"]
    assert "github.repository_id == '1314859463'" in jobs()["packaging-pr"]
    assert "pull_request_target" not in workflow


def test_docker_production_steps_are_official_only():
    """Both builds remain unconditional after the test job; every publish step is gated."""
    workflow = (ROOT / ".github/workflows/docker.yml").read_text(encoding="utf-8")
    guard = "github.repository == 'BlizzHacker/romarr' && github.repository_id == '1314859463'"
    publish_guard = guard + " && github.event_name != 'pull_request'"
    digest_guard = ("always() && steps.push.outcome == 'success' && github.event_name == 'push' && "
                    "github.ref == 'refs/heads/main' && " + guard)
    for name, condition in (
        ("Log in to GHCR", publish_guard),
        ("Install cosign", publish_guard),
        ("Sign the image and check the signature", publish_guard),
        ("Attest build provenance", publish_guard),
        ("Record the published digest for the Trivy scan", digest_guard),
        ("Upload the published digest", digest_guard),
    ):
        steps = workflow.split("- name: " + name)[1:]
        assert len(steps) == 2
        assert all(step.splitlines()[1].strip() == "if: " + condition for step in steps)
    assert workflow.count("push: ${{ " + guard + " && github.event_name != 'pull_request' }}") == 2
    assert "pull_request_target" not in workflow


@pytest.mark.parametrize(("response", "ok", "message"), [
    ("denied", False, "Could not read docker.yml runs"),
    ("empty", True, "No docker.yml run found"),
    ("other_tag", True, "No docker.yml run found"),
    ("passed", True, "docker.yml passed on v2.0.0"),
    ("failed", False, "docker.yml ended 'failure'"),
    ("malformed", False, "parse error"),
    ("missing_array", False, "Expected one workflow_runs array"),
    ("wrong_type", False, "Expected one workflow_runs array"),
    ("multiple", False, "Expected one workflow_runs array"),
    ("blank", False, "Expected one workflow_runs array"),
    ("whitespace", False, "Expected one workflow_runs array"),
])
@needs_bash
def test_docker_lookup_dry_run_only_skips_confirmed_absence(tmp_path, response, ok, message):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    git = bin_dir / "git"
    git.write_text("""#!/usr/bin/env bash
[[ "$*" == "-C tagged rev-parse HEAD" ]] || exit 71
echo test-sha
""", encoding="utf-8")
    git.chmod(0o755)
    gh = bin_dir / "gh"
    gh.write_text("""#!/usr/bin/env bash
[[ "$1" == api && "$2" == 'repos/BlizzHacker/romarr/actions/workflows/docker.yml/runs?head_sha=test-sha&event=push&per_page=30' ]] || exit 71
case "$RESPONSE" in
  denied) echo 'gh: Forbidden (HTTP 403)' >&2; exit 1 ;;
  empty) echo '{"workflow_runs":[]}' ;;
  other_tag) echo '{"workflow_runs":[{"head_branch":"v1.0.0"}]}' ;;
  passed) echo '{"workflow_runs":[{"head_branch":"v2.0.0","status":"completed","conclusion":"success"}]}' ;;
  failed) echo '{"workflow_runs":[{"head_branch":"v2.0.0","status":"completed","conclusion":"failure"}]}' ;;
  malformed) echo 'invalid JSON' ;;
  missing_array) echo '{}' ;;
  wrong_type) echo '{"workflow_runs":{}}' ;;
  multiple) echo '{"workflow_runs":[]} {"workflow_runs":[]}' ;;
  blank) exit 0 ;;
  whitespace) echo '   ' ;;
  *) exit 70 ;;
esac
""", encoding="utf-8")
    gh.chmod(0o755)
    done = run_validate_block(tmp_path, "actions/workflows/docker.yml/runs?",
                              PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                              RELEASE_REPO="BlizzHacker/romarr", TAG="v2.0.0", DRY_RUN="true", RESPONSE=response)
    assert (done.returncode == 0) == ok, done.stdout + done.stderr
    if message:
        assert message in done.stdout + done.stderr
    if not ok:
        assert "No docker.yml run found" not in done.stdout


def test_android_preflight_keeps_release_scope_and_unsigned_permissions():
    """Only a same-repository release rehearsal can reach the read-only build."""
    workflow = (ROOT / ".github/workflows/android-release-preflight.yml").read_text(encoding="utf-8")
    preflight = workflow.split("    if: >-\n", 1)[1].split("\n    runs-on:", 1)[0]
    condition = " ".join(preflight.split())
    expected = ("github.event.pull_request.head.repo.full_name == github.repository && "
                "github.event.pull_request.base.repo.full_name == github.repository && "
                "github.event.pull_request.head.repo.id == github.event.pull_request.base.repo.id && "
                "startsWith(github.head_ref, 'chore/prepare-romarr-') && "
                "((github.repository == 'BlizzHacker/romarr' && github.repository_id == '1314859463' && "
                "github.event.pull_request.base.ref == 'main') || "
                "(github.event.repository.fork && "
                "(github.event.pull_request.base.ref == github.event.repository.default_branch || "
                "startsWith(github.event.pull_request.base.ref, 'validation/'))))")
    assert condition == expected
    assert re.search(r"(?m)^on:\n  pull_request:\n", workflow)
    assert re.search(r"(?m)^permissions:\n  contents: read\njobs:", workflow)
    assert "pull_request_target" not in workflow
    assert "secrets." not in workflow and "id-token: write" not in workflow
    assert "ref: ${{ github.event.pull_request.head.sha }}" in workflow
    assert "persist-credentials: false" in workflow
    assert "unset ROMARR_ANDROID_SIGNING" in workflow
    assert "bundleRelease assembleRelease" in workflow
    assert '{"arm64-v8a", "x86_64"}' in workflow
    assert "apksigner\" verify \"$apk\"" in workflow
    assert "android-release-preflight' || format('android-fork-rehearsal-{0}', github.repository_id)" in workflow
    assert "retention-days: 3" in workflow


def test_android_preflight_pins_base_and_head_before_version_resolution():
    """Repository identity must be verified before candidate code and release metadata run."""
    workflow = (ROOT / ".github/workflows/android-release-preflight.yml").read_text(encoding="utf-8")
    verify, resolve = workflow.split("- name: Verify repository and exact candidate source", 1)[1].split(
        "- name: Validate release metadata from the exact PR head", 1)
    assert "CI_EVIDENCE_PR: ${{ github.event.pull_request.number }}" in verify
    assert "CI_EVIDENCE_HEAD: ${{ github.event.pull_request.head.sha }}" in verify
    assert "CI_EVIDENCE_BASE: ${{ github.event.pull_request.base.sha }}" in verify
    assert '[[ "$CI_EVIDENCE_BASE" =~ ^[0-9a-f]{40}$ ]]' in verify
    assert 'git show "$CI_EVIDENCE_BASE:scripts/ci_evidence.py"' in verify
    assert 'python -I "$RUNNER_TEMP/preflight-source-check.py" pin --root .' in verify
    assert 'resolve --tag "v${CANDIDATE_BRANCH#chore/prepare-romarr-}" --root . --official-tags' in resolve
    assert "github.token" not in resolve and "GH_TOKEN:" not in resolve


@pytest.mark.parametrize(("branch", "ok"), [
    ("chore/prepare-romarr-1.32.5", True),
    ("feature/prepare-romarr-1.32.5", False),
    ("chore/prepare-romarr-01.32.5", False),
    ("chore/prepare-romarr-1.32.5-rc.1", False),
    ("chore/prepare-romarr-1.32.5;echo unexpected", False),
])
@needs_bash
def test_android_preflight_release_branch_and_official_version_lookup(tmp_path, branch, ok):
    """The exact release branch must be checked before invoking the version resolver."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    python = bin_dir / "python"
    python.write_text("""#!/usr/bin/env bash
[[ "$*" == 'scripts/release/release_cli.py resolve --tag v1.32.5 --root . --official-tags' ]] || exit 71
echo 'official release version checked'
""", encoding="utf-8")
    python.chmod(0o755)
    workflow = (ROOT / ".github/workflows/android-release-preflight.yml").read_text(encoding="utf-8")
    done = run_workflow_block(tmp_path, workflow, "release_cli.py resolve",
                              PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}", CANDIDATE_BRANCH=branch)
    assert (done.returncode == 0) is ok, done.stderr
    assert ("official release version checked" in done.stdout) is ok


@pytest.mark.parametrize(("response", "listing", "ok", "no_release"), [
    ("found", "unused", True, False),
    ("wrong", "unused", False, False),
    ("missing", "empty", True, True),
    ("missing", "exists", False, False),
    ("missing", "denied", False, False),
    ("denied", "unused", False, False),
    ("unavailable", "unused", False, False),
])
@needs_bash
def test_fork_source_release_uses_only_the_matching_official_release(tmp_path, response, listing, ok, no_release):
    """A fork's stale or fabricated release cannot supply packaging inputs."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(r"""#!/usr/bin/env bash
case "$2" in
  repos/BlizzHacker/romarr/releases/tags/v2.0.0)
    case "$RESPONSE" in
      found) echo v2.0.0 ;;
      wrong) echo v1.0.0 ;;
      missing) echo 'gh: Not Found (HTTP 404)' >&2; exit 1 ;;
      denied) echo 'gh: Forbidden (HTTP 403)' >&2; exit 1 ;;
      unavailable) echo 'gh: Server error (HTTP 500)' >&2; exit 1 ;;
    esac ;;
  repos/BlizzHacker/romarr/releases\?*)
    case "$LISTING" in
      empty) echo '[[{"tag_name":"v1.0.0","draft":false}]]' ;;
      exists) echo '[[{"tag_name":"v2.0.0","draft":false}]]' ;;
      denied) exit 1 ;;
      *) exit 70 ;;
    esac ;;
  *) exit 71 ;;
esac
""", encoding="utf-8")
    gh.chmod(0o755)
    done = run_release_selection(tmp_path, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                    EVENT_NAME="pull_request", GITHUB_REPOSITORY="example/renamed-romarr",
                    SOURCE_TAG="v2.0.0", RESPONSE=response, LISTING=listing)
    assert (done.returncode == 0) is ok, done.stderr
    if ok:
        outputs = (tmp_path / "out").read_text()
        assert outputs == "tag=v2.0.0\ndry_run=true\n" + ("no_release=true\n" if no_release else "")
    else:
        assert not (tmp_path / "out").exists()
