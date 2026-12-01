"""CI evidence must fail closed on stale source, missing cases and leaked data."""
from __future__ import annotations

from email.message import Message
import importlib.util
from io import BytesIO
from pathlib import Path
import subprocess
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

SPEC = importlib.util.spec_from_file_location("ci_evidence", Path(__file__).resolve().parents[1] / "scripts/ci_evidence.py")
ci = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ci)
HEAD, BASE = "a" * 40, "b" * 40


@pytest.fixture
def args(tmp_path, monkeypatch):
    """Give every test independent raw and public evidence destinations."""
    monkeypatch.setenv("GITHUB_REPOSITORY", ci.REPOSITORY)
    private = tmp_path / "private"
    private.mkdir()
    return SimpleNamespace(private=private, public=tmp_path / "public", root=tmp_path / "source",
                           scope="full", pr="188", ref="refs/pull/188/merge", expected=HEAD)


def junit(args, body='<testcase name="private-token-example"/>', **totals):
    """Write raw JUnit with deliberately private names and arbitrary totals."""
    counts = dict(tests=1, failures=0, errors=0, skipped=0) | totals
    attrs = " ".join(f'{key}="{value}"' for key, value in counts.items())
    path = args.private / "junit.xml"
    path.write_text(f'<testsuites><testsuite {attrs}>{body}</testsuite></testsuites>')
    return path


def prepared(args, monkeypatch):
    """Provide successful raw facts while retaining real collector and gate."""
    ci.write(args.private / "pin.json", dict(head=HEAD, base=BASE, pr="188", ref=args.ref))
    ci.write(args.private / "run.json", dict(environment="PASS", test="PASS", exit=0))
    monkeypatch.setattr(ci, "live", lambda *a: dict(head=HEAD, base=BASE))
    monkeypatch.setattr(ci, "clean", lambda *a: True)
    monkeypatch.setenv("ARTIFACT_STATUS", "success")
    junit(args)


def test_sanitized_success_contains_no_case_names_or_raw_output(args, monkeypatch):
    prepared(args, monkeypatch)
    ci.finalize(args)
    assert ci.gate(args)
    public = "".join(path.read_text() for path in args.public.iterdir())
    assert "private-token-example" not in public
    assert {p.name for p in args.public.iterdir()} == {"summary.json", "cases.json", "manifest.json"}
    assert ci.read(args.public / "summary.json")["tested_base"] == BASE


@pytest.mark.parametrize("changed", ["head", "base"])
def test_moving_head_or_base_cannot_claim_current_pass(args, monkeypatch, changed):
    prepared(args, monkeypatch)
    monkeypatch.setattr(ci, "live", lambda *a: dict(head=HEAD, base=BASE) | {changed: "c" * 40})
    ci.finalize(args)
    assert ci.read(args.public / "summary.json")["source"] == "STALE_OR_UNVERIFIED"
    assert not ci.gate(args)


def test_metadata_unavailable_is_unverified(args, monkeypatch):
    prepared(args, monkeypatch)
    def unavailable(*a):
        """Represent denied or unavailable postcheck metadata."""
        raise OSError("secret detail")
    monkeypatch.setattr(ci, "live", unavailable)
    ci.finalize(args)
    assert not ci.gate(args)
    assert "secret detail" not in (args.public / "summary.json").read_text()


@pytest.mark.parametrize("totals,body", [
    ({"tests": 2}, '<testcase/>'),
    ({"failures": 1}, '<testcase/>'),
    ({"errors": 1}, '<testcase/>'),
    ({"skipped": 1}, '<testcase/>'),
    ({"tests": -1}, '<testcase/>'),
    ({"tests": 0}, ''),
    ({}, '<testcase><failure/><skipped/></testcase>'),
])
def test_inconsistent_junit_never_passes(args, monkeypatch, totals, body):
    prepared(args, monkeypatch)
    junit(args, body, **totals)
    ci.finalize(args)
    assert ci.read(args.public / "summary.json")["collection"] == "FAIL"
    assert not ci.gate(args)


def test_zero_exit_with_failed_case_is_failure(args, monkeypatch):
    prepared(args, monkeypatch)
    junit(args, '<testcase><failure>private traceback</failure></testcase>', failures=1)
    ci.finalize(args)
    assert ci.read(args.public / "summary.json")["test"] == "FAIL"
    assert not ci.gate(args)


@pytest.mark.parametrize("path", ["summary.json", "cases.json", "manifest.json"])
def test_modified_or_missing_artifact_is_rejected(args, monkeypatch, path):
    prepared(args, monkeypatch)
    ci.finalize(args)
    if path == "manifest.json":
        ci.write(args.public / path, {})
    else:
        (args.public / path).write_text("{}")
    assert not ci.gate(args)


def test_upload_failure_cannot_pass(args, monkeypatch):
    prepared(args, monkeypatch)
    ci.finalize(args)
    monkeypatch.setenv("ARTIFACT_STATUS", "failure")
    assert not ci.gate(args)


def test_missing_runtime_is_environment_failure(args, monkeypatch):
    ci.write(args.private / "pin.json", dict(head=HEAD))
    monkeypatch.setattr(ci, "test_environment", lambda: False)
    ci.run(args)
    assert ci.read(args.private / "run.json") == dict(environment="FAIL", test="NOT_RUN", exit=None)


def test_official_base_identity_and_full_sha_are_required(monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", ci.REPOSITORY)
    data = dict(number=188, state="open", head=dict(sha=HEAD),
                base=dict(sha=BASE, repo=dict(full_name="fork/romarr")))
    with pytest.raises(ValueError, match="source identity"):
        ci.live("188", "", fetch=lambda _: data)
    data["base"]["repo"]["full_name"] = ci.REPOSITORY
    data["head"]["sha"] = "abc123"
    with pytest.raises(ValueError, match="commit identifier"):
        ci.live("188", "", fetch=lambda _: data)
    with pytest.raises(ValueError, match="invalid PR"):
        ci.live("../../188", "", fetch=lambda _: data)


@pytest.mark.parametrize("repository", sorted(ci.TRUSTED_REPOSITORIES))
def test_metadata_api_retries_server_errors_only(monkeypatch, repository):
    """A successful retry still returns live metadata for source verification."""
    monkeypatch.setenv("GITHUB_REPOSITORY", repository)
    responses = iter((503, 502, 200))
    waits = []

    def fetch(request, *, timeout):
        result = next(responses)
        if result != 200:
            raise HTTPError(request.full_url, result, "private detail", Message(), None)
        return BytesIO(b'{"state":"open"}')

    monkeypatch.setattr(ci, "urlopen", fetch)
    monkeypatch.setattr(ci, "sleep", waits.append)
    assert ci.api("pulls/188") == {"state": "open"}
    assert waits == [2, 4]


@pytest.mark.parametrize(("code", "retry_after", "waits"), [
    (403, None, []), (404, None, []), (429, "60", []),
    (503, "60", []), (503, None, [2, 4]),
])
@pytest.mark.parametrize("repository", sorted(ci.TRUSTED_REPOSITORIES))
def test_metadata_api_fails_closed_outside_retry_budget(monkeypatch, code, retry_after, waits, repository):
    """Respect rate limits and longer delays without hiding a persistent error."""
    monkeypatch.setenv("GITHUB_REPOSITORY", repository)
    delays = []

    def fetch(request, *, timeout):
        headers = Message()
        if retry_after is not None:
            headers["Retry-After"] = retry_after
        raise HTTPError(request.full_url, code, "private detail", headers, None)

    monkeypatch.setattr(ci, "urlopen", fetch)
    monkeypatch.setattr(ci, "sleep", delays.append)
    with pytest.raises(HTTPError) as caught:
        ci.api("pulls/188")
    assert caught.value.code == code
    assert delays == waits


@pytest.mark.parametrize(("repository", "head", "clean", "message"), [
    ("fork/romarr", HEAD, True, "workflow repository"),
    ("BlizzHacker/romarr", BASE, True, "live revision"),
    ("BlizzHacker/romarr", HEAD, False, "checkout is unclean"),
])
def test_source_pin_reports_why_it_rejected_a_checkout(args, monkeypatch, repository, head, clean, message):
    """Keep the repository, live head and checkout gates independently enforced."""
    monkeypatch.setenv("GITHUB_REPOSITORY", repository)
    monkeypatch.setattr(ci, "live", lambda *a: {"head": head, "base": BASE})
    monkeypatch.setattr(ci, "clean", lambda *a: clean)
    with pytest.raises(ci.SourcePinError, match=message):
        ci.pin(args)
    assert not (args.private / "pin.json").exists()


def test_git_status_checks_real_head_and_untracked_files(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=Fixture", "-c", "user.email=x@example.invalid",
                    "commit", "--allow-empty", "-qm", "fixture"], check=True)
    head = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "wrong-repo"))
    assert ci.clean(root, head)
    assert not ci.clean(root, HEAD)
    (root / "operator-file").write_text("private")
    assert not ci.clean(root, head)


def test_tokens_are_absent_from_actual_pytest_process(args, monkeypatch):
    args.root.mkdir()
    (args.root / "tests").mkdir()
    (args.root / "tests/test_private_probe.py").write_text(
        "import os\ndef test_probe():\n"
        "    assert 'GITHUB_TOKEN' not in os.environ\n"
        "    assert 'GH_TOKEN' not in os.environ\n"
        "    assert 'ACTIONS_RUNTIME_TOKEN' not in os.environ\n"
        "    assert 'PRIVATE_PASSWORD' not in os.environ\n")
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "ACTIONS_RUNTIME_TOKEN", "PRIVATE_PASSWORD"):
        monkeypatch.setenv(name, "private-sentinel")
    ci.write(args.private / "pin.json", dict(head=HEAD))
    monkeypatch.setattr(ci, "test_environment", lambda: True)
    monkeypatch.setattr(ci, "clean", lambda *a: True)
    ci.run(args)
    assert ci.read(args.private / "run.json")["test"] == "PASS"
    counts, cases = ci.collect(args.private / "junit.xml")
    assert counts["passed"] == 1 and cases == [{"id": 1, "outcome": "passed"}]


def test_windows_desktop_workflow_sanitizes_native_proof_artifact():
    """Verify .github/workflows/windows.yml uploads only explicit proof artifacts and never browser-profile data (GHSA-8x4v-r6j4-f3j6)."""
    workflow_path = Path(__file__).resolve().parents[1] / ".github/workflows/windows.yml"
    text = workflow_path.read_text(encoding="utf-8")
    assert "romarr-desktop-proof/**" not in text, "Recursive wildcard uploads browser-data profile"
    assert "${{ runner.temp }}/romarr-desktop-proof/smoke-proof.json" in text
    assert "${{ runner.temp }}/romarr-desktop-proof/smoke-ui.png" in text
    assert "${{ runner.temp }}/romarr-desktop-proof/smoke-error.txt" in text
    assert "${{ runner.temp }}/romarr-desktop-proof/config/desktop.log" in text
    upload = text.split("- name: Upload native proof and logs", 1)[1].split("\n      - name:", 1)[0]
    paths = upload.split("path: |", 1)[1].split("if-no-files-found:", 1)[0]
    actual = {line.strip() for line in paths.splitlines() if line.strip()}
    assert actual == {
        "${{ runner.temp }}/romarr-desktop-proof/smoke-proof.json",
        "${{ runner.temp }}/romarr-desktop-proof/smoke-ui.png",
        "${{ runner.temp }}/romarr-desktop-proof/smoke-error.txt",
        "${{ runner.temp }}/romarr-desktop-proof/config/desktop.log",
        "${{ runner.temp }}/romarr-desktop-package/ROMarr-*/BUILD-INFO.json",
    }, "Native evidence uploads must match the complete approved file list"
    assert "Get-Content -LiteralPath $evidence\n" not in text, "Raw smoke-proof JSON should not be dumped to workflow logs"
    assert "Get-ChildItem -LiteralPath $proof -Filter '*error*'" not in text, "Raw error/traceback dumps should not be spewed to workflow logs"



@pytest.mark.parametrize("repository", ["BlizzHacker/romarr", "TenchiMisaki/romarr"])
def test_trusted_repository_metadata_uses_actual_owner(monkeypatch, repository):
    """Fork workflows must resolve their own PR and branch, not upstream refs."""
    monkeypatch.setenv("GITHUB_REPOSITORY", repository)
    assert ci.source_repository() == repository
    observed = []
    def fetch(path):
        observed.append(path)
        if path.startswith("pulls/"):
            return {"number": 188, "state": "open", "head": {"sha": HEAD},
                    "base": {"sha": BASE, "repo": {"full_name": repository}}}
        return {"sha": HEAD}
    assert ci.live("188", "", fetch=fetch) == {"head": HEAD, "base": BASE}
    assert ci.live("", "refs/heads/main", fetch=fetch) == {"head": HEAD, "base": HEAD}
    assert observed == ["pulls/188", "commits/refs/heads/main"]
    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_):
            return False
        def read(self, *_):
            return b'{}'
    def urlopen(request, timeout):
        assert request.full_url == "https://api.github.com/repos/" + repository + "/commits/main"
        return Response()
    monkeypatch.setattr(ci, "urlopen", urlopen)
    assert ci.api("commits/main") == {}


@pytest.mark.parametrize("repository", ["", "unknown/romarr", "BlizzHacker/romarr-other"])
def test_untrusted_repository_rejected_before_metadata(monkeypatch, repository):
    """Never silently fall back to upstream when workflow identity is absent or wrong."""
    monkeypatch.setenv("GITHUB_REPOSITORY", repository)
    with pytest.raises(ValueError, match="unexpected workflow repository"):
        ci.source_repository()
    with pytest.raises(ValueError, match="unexpected workflow repository"):
        ci.live("", "refs/heads/main", fetch=lambda _: {"sha": HEAD})


def test_fork_pr_cannot_use_official_base_metadata(monkeypatch):
    """A valid SHA from another repository must not pass provenance checks."""
    monkeypatch.setenv("GITHUB_REPOSITORY", "TenchiMisaki/romarr")
    data = {"number": 188, "state": "open", "head": {"sha": HEAD},
            "base": {"sha": BASE, "repo": {"full_name": ci.REPOSITORY}}}
    with pytest.raises(ValueError, match="source identity"):
        ci.live("188", "", fetch=lambda _: data)
