"""The release workflow and its shell helpers: pinned, gated, and clean when a secret is absent."""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/release-pipeline.yml"
SCRIPTS = ROOT / "scripts/release"
BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="bash is required")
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


def test_the_workflow_is_read_only_by_default():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert re.search(r"^permissions:\n  contents: read\n", text, flags=re.M)
    assert "pull_request_target" not in text


@pytest.mark.parametrize("name", PUBLISHING)
def test_publishing_jobs_wait_for_the_release_environment_and_never_run_for_pull_requests(name):
    job = jobs()[name]
    assert re.search(r"^    environment: release$", job, flags=re.M)
    assert "github.event_name != 'pull_request'" in job
    assert "require_secrets.sh" in job and "steps.cfg.outputs.configured == 'true'" in job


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
    if script != "lib.sh":
        assert b"set -euo pipefail" in data
        assert path.stat().st_mode & stat.S_IXUSR, f"{script} must be executable"


def env_for(tmp_path, **extra):
    base = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "RUNNER_TEMP": str(tmp_path),
            "GITHUB_OUTPUT": str(tmp_path / "out"), "GITHUB_STEP_SUMMARY": str(tmp_path / "summary")}
    return base | extra


def run(script, *args, tmp_path, check=True, **env):
    return subprocess.run([BASH, str(SCRIPTS / script), *args], cwd=tmp_path, env=env_for(tmp_path, **env),
                          capture_output=True, text=True, check=check)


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
    block = next(block for block in run_blocks(jobs()["validate"]) if 'case "$EVENT_NAME"' in block)
    script = textwrap.dedent(block.split("\n", 1)[1])
    done = subprocess.run(
        [BASH, "-c", script], capture_output=True, text=True,
        env=env_for(tmp_path, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                    EVENT_NAME="pull_request", GITHUB_REPOSITORY="example/romarr", LATEST=latest, LISTING=listing),
    )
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
    block = next(block for block in run_blocks(jobs()["validate"]) if 'case "$EVENT_NAME"' in block)
    script = textwrap.dedent(block.split("\n", 1)[1])
    done = subprocess.run(
        [BASH, "-c", script], capture_output=True, text=True,
        env=env_for(tmp_path, PATH="", EVENT_NAME=event, RELEASE_TAG=release_tag,
                    INPUT_TAG=input_tag, INPUT_DRY_RUN=input_dry_run),
    )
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
def test_homebrew_dry_run_shows_the_change_and_pushes_nothing(tmp_path, tap):
    run("homebrew_publish.sh", str(formula_file(tmp_path, "1.1.0")), tmp_path=tmp_path, TAP_TOKEN="t", TAP_URL=str(tap),
        VERSION="1.1.0", DRY_RUN="true")
    assert "dry run" in (tmp_path / "summary").read_text()
    assert "v1.0.0" in git(tap, "show", "main:Formula/romarr.rb").stdout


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
    script = (SCRIPTS / "msstore_publish.sh").read_text(encoding="utf-8")
    assert "MSStoreCLI-win-x64.zip" in script and "MSSTORE_WIN_SHA256" in script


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
