#!/usr/bin/env python3
"""Record exact-source pytest evidence without publishing test inputs or logs.

Independent implementation inspired by TenchiMisaki/romarr-ci-controller.
Raw output stays in the private directory. Public evidence includes aggregate facts,
anonymous case outcomes, and failure names verified against the public base. This is an evidence
quality guard, not a sandbox against malicious code on the same runner.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
import xml.etree.ElementTree as ET

REPOSITORY = "BlizzHacker/romarr"
REPOSITORY_ID = 1314859463
STATES = ("passed", "failed", "error", "skipped")
FILES = {"summary.json", "cases.json"}
STRUCTURAL = [f"tests/test_{name}.py" for name in (
    "wired", "ui_pages", "openapi", "security_claims", "brand", "docker_install", "repo_hygiene")]


class SourcePinError(ValueError):
    """A fixed, safe explanation for a rejected source pin."""


def sha(value):
    """Accept complete immutable SHA-1 commit IDs only."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
        raise ValueError("invalid commit identifier")
    return value


def write(path, value):
    """Atomically replace one JSON document."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(".partial")
    pending.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    pending.replace(path)


def read(path):
    """Read a bounded evidence document."""
    if path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("oversized evidence")
    return json.loads(path.read_text(encoding="utf-8"))


class NoMetadataRedirect(HTTPRedirectHandler):
    """Reject redirects: live source metadata must come from the exact route."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


urlopen = build_opener(NoMetadataRedirect()).open


def repository_name(value):
    """Accept a GitHub owner/name, never a URL or an arbitrary API path."""
    if (not isinstance(value, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}", value)
            or value.split("/")[1] in (".", "..")):
        raise SourcePinError("invalid workflow repository")
    return value


def repository_identity(fetch=None):
    """Check the Actions repository ID and, for forks, the live network root."""
    name = repository_name(os.environ.get("GITHUB_REPOSITORY"))
    raw_id = os.environ.get("GITHUB_REPOSITORY_ID", "")
    if not re.fullmatch(r"[1-9][0-9]{0,19}", raw_id):
        raise SourcePinError("invalid workflow repository ID")
    repo_id = int(raw_id)
    if name == REPOSITORY and repo_id == REPOSITORY_ID:
        return name, repo_id
    if name.casefold() == REPOSITORY.casefold() or repo_id == REPOSITORY_ID:
        raise SourcePinError("workflow repository identity does not match")
    data = (fetch or api)("", repository=name)
    if not isinstance(data, dict) or not isinstance(data.get("source"), dict):
        raise SourcePinError("workflow repository is not a verified public ROMarr fork")
    source = data["source"]
    if (data.get("full_name") != name or data.get("id") != repo_id
            or data.get("fork") is not True or data.get("private") is not False
            or source.get("full_name") != REPOSITORY or source.get("id") != REPOSITORY_ID):
        raise SourcePinError("workflow repository is not a verified public ROMarr fork")
    return name, repo_id


def api(path, *, repository=REPOSITORY):
    """Read exact GitHub repository metadata, with one quota-only fallback."""
    repository = repository_name(repository)
    pr_route = re.fullmatch(r"pulls/[1-9][0-9]{0,6}", path)
    ref_route = re.fullmatch(r"commits/refs/(heads|tags)/[A-Za-z0-9._/-]+", path)
    if not (path == "" or pr_route or ref_route) or ".." in path:
        raise ValueError("invalid source metadata route")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "ROMarr-CI-evidence"}
    token = os.environ.get("GH_TOKEN")
    public_pr = pr_route and os.environ.get("CI_EVIDENCE_PUBLIC_PR") == "true"
    authorized = bool(token and not public_pr)
    url = "https://api.github.com/repos/" + repository + ("/" + path if path else "")
    delays = (2, 4, 0)
    attempt = 0
    alternate = False
    while attempt < len(delays):
        delay = delays[attempt]
        request = Request(url, headers=headers)
        if authorized:
            request.add_unredirected_header("Authorization", "Bearer " + token)
        try:
            with urlopen(request, timeout=15) as response:
                return json.load(response)
        except HTTPError as error:
            if rate_limited(error):
                reset = error.headers.get("X-RateLimit-Reset", "")
                if reset.isascii() and reset.isdecimal() and len(reset) <= 12:
                    print(f"CI metadata rate limit resets at Unix time {reset}", file=sys.stderr)
                if token and not alternate:
                    # Retain the same verified route and an independent live
                    # lookup; switch quota pools only on explicit exhaustion.
                    error.close()
                    authorized = not authorized
                    alternate = True
                    print("CI metadata quota spent; trying the same read with the alternate quota",
                          file=sys.stderr)
                    continue
            if alternate or not delay or error.code not in (500, 502, 503, 504):
                raise
            retry_after = error.headers.get("Retry-After")
            if retry_after is not None and (not retry_after.isascii()
                    or not retry_after.isdecimal() or len(retry_after) > 2
                    or int(retry_after) > delay):
                raise
            error.close()
        attempt += 1
        print(f"CI metadata API unavailable (attempt {attempt}/3); retrying in {delay}s",
              file=sys.stderr)
        sleep(delay)
    raise URLError("CI metadata API unavailable")


def rate_limited(error):
    """Whether an API refusal is only the hourly quota being spent."""
    return (isinstance(error, HTTPError) and error.code in (403, 429)
            and error.headers is not None
            and error.headers.get("X-RateLimit-Remaining") == "0")


def ls_remote(ref, *, repository=REPOSITORY):
    """Resolve one branch or tag of the verified repository over Git.

    `git ls-remote` reads the same refs as the REST API but is not counted
    against the workflow token's hourly API quota. When busy CI spends that
    quota, a push to main still verifies its source instead of failing.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    output = subprocess.check_output(
        ["git", "-c", "http.followRedirects=false", "ls-remote", "--", "https://github.com/" + repository_name(repository), ref, ref + "^{}"],
        env=env, stderr=subprocess.DEVNULL, text=True, timeout=30)
    found = {}
    for line in output.splitlines():
        value, _, name = line.partition("\t")
        found[name] = value
    # An annotated tag points at a tag object; its peeled line is the commit.
    return sha(found.get(ref + "^{}") or found[ref])


def live(pr, ref, fetch=None, remote=None, *, repository=REPOSITORY, repo_id=REPOSITORY_ID):
    """Resolve verified base identity and immutable PR head/base, or one ref."""
    if fetch is None:
        fetch = lambda path: api(path, repository=repository)
    if remote is None:
        remote = lambda branch: ls_remote(branch, repository=repository)
    if pr:
        if not re.fullmatch(r"[1-9][0-9]{0,6}", pr):
            raise ValueError("invalid PR")
        data = fetch("pulls/" + pr)
        if (data["base"]["repo"]["full_name"] != repository
                or data["base"]["repo"]["id"] != repo_id
                or data["number"] != int(pr) or data["state"] != "open"):
            raise ValueError("unexpected source identity")
        return {"head": sha(data["head"]["sha"]), "base": sha(data["base"]["sha"])}
    if not re.fullmatch(r"refs/(heads|tags)/[A-Za-z0-9._/-]+", ref) or ".." in ref:
        raise ValueError("invalid source ref")
    try:
        commit = sha(fetch("commits/" + ref)["sha"])
    except HTTPError as error:
        # Only a spent quota falls back, and only for a branch or tag: a pull
        # request's open state and base identity still need the API.
        if not rate_limited(error):
            raise
        print("CI metadata API quota spent; reading the ref over Git", file=sys.stderr)
        commit = remote(ref)
    return {"head": commit, "base": commit}


def clean(root, expected):
    """Check Git identity and tracked/untracked cleanliness; failures are dirty."""
    try:
        values = []
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        for args in (("rev-parse", "HEAD"), ("status", "--porcelain", "--untracked-files=all")):
            values.append(subprocess.check_output(["git", "-C", str(root), *args],
                env=env, stderr=subprocess.DEVNULL, text=True, timeout=15).strip())
        return values == [expected, ""]
    except (OSError, subprocess.SubprocessError):
        return False


def test_environment():
    """Keep missing test prerequisites distinct from test failures."""
    return (sys.version_info >= (3, 12) and shutil.which("node") is not None
            and all(importlib.util.find_spec(name) is not None
                    for name in ("pytest", "requests", "rom_hub")))


def test_env():
    """Remove CI credentials and inherited Git overrides before executing tests."""
    denied = ("TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")
    return {k: v for k, v in os.environ.items()
            if not any(part in k.upper() for part in denied)
            and not k.startswith(("GIT_", "ACTIONS_"))}


def public_test_name(case, root, base):
    """Resolve a JUnit case to a test definition already present on the public base."""
    parts = case.get("classname", "").split(".")
    name = case.get("name", "").split("[", 1)[0]
    if (root is None or len(parts) < 2 or parts[0] != "tests"
            or not all(re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,127}", part) for part in parts)
            or not re.fullmatch(r"test_[A-Za-z_0-9]{1,123}", name)):
        return None

    class_name = parts[-1] if not parts[-1].startswith("test_") else None
    module = parts[:-1] if class_name else parts
    if len(module) < 2 or not module[-1].startswith("test_"):
        return None
    path = "/".join(module) + ".py"
    try:
        data = subprocess.check_output(
            ["git", "-C", str(root), "show", f"{sha(base)}:{path}"],
            stderr=subprocess.DEVNULL, timeout=5)
        declarations = ast.parse(data).body
    except (OSError, SyntaxError, ValueError, subprocess.SubprocessError):
        return None
    if class_name:
        declarations = [item for item in declarations
                        if isinstance(item, ast.ClassDef) and item.name == class_name]
        if len(declarations) != 1:
            return None
        declarations = declarations[0].body
    if not any(isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == name
               for item in declarations):
        return None
    return "::".join(part for part in (path, class_name, name) if part)


def collect(path, checkout=None, base=None):
    """Reconcile declared JUnit totals with every serialized anonymous case."""
    if path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("oversized JUnit")
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root)
    if root.tag not in ("testsuite", "testsuites") or not suites:
        raise ValueError("invalid JUnit structure")
    counts = dict.fromkeys(STATES, 0)
    cases = []
    failures = []
    for suite in suites:
        if suite.tag != "testsuite" or suite.find("testsuite") is not None:
            raise ValueError("invalid nested suite")
        actual = dict.fromkeys(STATES, 0)
        for case in suite.findall("testcase"):
            outcomes = [state for tag, state in (("failure", "failed"), ("error", "error"),
                        ("skipped", "skipped")) if case.find(tag) is not None]
            if len(outcomes) > 1:
                raise ValueError("conflicting outcomes")
            state = outcomes[0] if outcomes else "passed"
            actual[state] += 1
            cases.append({"id": len(cases) + 1, "outcome": state})
            if state in ("failed", "error") and len(failures) < 25:
                name = public_test_name(case, checkout, base)
                failures.append({"id": len(cases), "test": name})
        expected = {key: int(suite.attrib[key]) for key in ("tests", "failures", "errors", "skipped")}
        if (min(expected.values()) < 0 or expected["tests"] != sum(actual.values())
                or expected["failures"] != actual["failed"] or expected["errors"] != actual["error"]
                or expected["skipped"] != actual["skipped"]):
            raise ValueError("JUnit count mismatch")
        for state in STATES:
            counts[state] += actual[state]
    if not cases:
        raise ValueError("no test cases")
    return counts, cases, failures


def pin(args):
    """Save the pre-test source snapshot after checking exact checkout and event."""
    repository, repo_id = repository_identity()
    target = live(args.pr, args.ref, repository=repository, repo_id=repo_id)
    if args.pr and target["base"] != sha(os.environ.get("CI_EVIDENCE_BASE")):
        raise SourcePinError("live base does not match the event base")
    if target["head"] != sha(args.expected):
        raise SourcePinError("live revision does not match the expected revision")
    if not clean(args.root, target["head"]):
        raise SourcePinError("checkout is unclean, inaccessible, or at the wrong revision")
    write(args.private / "pin.json", {**target, "pr": args.pr, "ref": args.ref,
                                     "repository": repository, "repo_id": repo_id})


def run(args):
    """Run pytest with bounded time and private output, without metadata tokens."""
    target = read(args.private / "pin.json")
    result = {"environment": "FAIL", "test": "NOT_RUN", "exit": None}
    if test_environment() and clean(args.root, sha(target["head"])):
        result["environment"] = "PASS"
        command = [sys.executable, "-m", "pytest", *(["tests/"] if args.scope == "full" else STRUCTURAL),
                   "-q", "--junitxml=" + str(args.private / "junit.xml")]
        with (args.private / "pytest.log").open("wb") as output:
            worker = subprocess.Popen(command, cwd=args.root, env=test_env(), stdout=output,
                                      stderr=subprocess.STDOUT, start_new_session=True)
            try:
                result["exit"] = worker.wait(timeout=2400)
                result["test"] = "PASS" if result["exit"] == 0 else "FAIL"
            except subprocess.TimeoutExpired:
                os.killpg(worker.pid, signal.SIGKILL)
                worker.wait()
                result["test"] = "TIMEOUT"
    write(args.private / "run.json", result)


def finalize(args):
    """Publish sanitized accounting and independently verify the live source."""
    target = read(args.private / "pin.json")
    args.public.mkdir(parents=True, exist_ok=False)
    summary = {"schema": 1, "repository": repository_name(target["repository"]), "tested_head": sha(target["head"]),
               "tested_base": sha(target["base"]), "scope": args.scope,
               "environment": "FAIL", "test": "NOT_RUN", "collection": "FAIL",
               "source": "STALE_OR_UNVERIFIED", "exit": None, "counts": None}
    failures = []
    try:
        result = read(args.private / "run.json")
        if (result["environment"] not in ("PASS", "FAIL")
                or result["test"] not in ("PASS", "FAIL", "NOT_RUN", "TIMEOUT")
                or (result["exit"] is not None and type(result["exit"]) is not int)):
            raise ValueError("invalid run status")
        summary.update({key: result[key] for key in ("environment", "test", "exit")})
        counts, cases, failures = collect(args.private / "junit.xml", args.root, target["base"])
        summary.update(counts=counts, collection="PASS")
        if summary["exit"] == 0 and (counts["failed"] or counts["error"]):
            summary["test"] = "FAIL"
        write(args.public / "cases.json", cases)
    except (OSError, ValueError, KeyError, ET.ParseError):
        pass
    try:
        repository, repo_id = repository_identity()
        if (repository, repo_id) != (target["repository"], target["repo_id"]):
            raise SourcePinError("workflow repository changed")
        observed = live(target["pr"], target["ref"], repository=repository, repo_id=repo_id)
        if observed == {key: target[key] for key in ("head", "base")} and clean(args.root, target["head"]):
            summary["source"] = "UNCHANGED"
            if failures:
                summary["failed_cases"] = failures
    except HTTPError as error:
        if rate_limited(error):
            print(
                f"Test outcome: {summary['test']}. GitHub rate-limited source verification.",
                file=sys.stderr,
            )
    except subprocess.SubprocessError:
        print(
            f"Test outcome: {summary['test']}. Git source verification failed.",
            file=sys.stderr,
        )
    except (OSError, ValueError, KeyError, TypeError):
        pass
    write(args.public / "summary.json", summary)
    members = sorted(p.name for p in args.public.iterdir() if p.name in FILES)
    write(args.public / "manifest.json", {name: hashlib.sha256((args.public / name).read_bytes()).hexdigest()
                                        for name in members})


def gate(args):
    """Reject missing uploads, modified evidence, stale source, or partial gates."""
    manifest = read(args.public / "manifest.json")
    if set(manifest) != FILES or {p.name for p in args.public.iterdir()} != FILES | {"manifest.json"}:
        return False
    if any(hashlib.sha256((args.public / name).read_bytes()).hexdigest() != digest
           for name, digest in manifest.items()):
        return False
    summary = read(args.public / "summary.json")
    cases = read(args.public / "cases.json")
    counts = dict.fromkeys(STATES, 0)
    for index, case in enumerate(cases, 1):
        if set(case) != {"id", "outcome"} or case["id"] != index or case["outcome"] not in STATES:
            return False
        counts[case["outcome"]] += 1
    return (bool(cases) and counts == summary["counts"] and not counts["failed"] and not counts["error"]
            and all(summary[key] == "PASS" for key in ("test", "environment", "collection"))
            and summary["source"] == "UNCHANGED" and summary["exit"] == 0
            and os.environ.get("ARTIFACT_STATUS") == "success")


def main():
    """Dispatch one isolated CI evidence step; never expose exception contents."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("pin", "run", "finalize", "gate"))
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--private", type=Path, required=True)
    parser.add_argument("--public", type=Path, required=True)
    parser.add_argument("--scope", choices=("full", "structural"), default="full")
    parser.add_argument("--pr", default=os.environ.get("CI_EVIDENCE_PR", ""))
    parser.add_argument("--ref", default=os.environ.get("GITHUB_REF", ""))
    parser.add_argument("--expected", default=os.environ.get("CI_EVIDENCE_HEAD", ""))
    args = parser.parse_args()
    args.private = args.private.resolve()
    args.public = args.public.resolve()
    if args.private == args.public or args.private.is_relative_to(args.public):
        raise ValueError("raw output must remain outside public artifacts")
    if args.mode == "gate":
        raise SystemExit(0 if gate(args) else 1)
    globals()[args.mode](args)


if __name__ == "__main__":
    try:
        main()
    except SourcePinError as error:
        print(f"CI source pin rejected: {error}", file=sys.stderr)
        raise SystemExit(2)
    except HTTPError as error:
        print(f"CI metadata lookup failed: HTTP {error.code}", file=sys.stderr)
        raise SystemExit(2)
    except (URLError, TimeoutError):
        print("CI metadata lookup failed: connection or timeout error", file=sys.stderr)
        raise SystemExit(2)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, ET.ParseError):
        print("CI evidence could not be verified", file=sys.stderr)
        raise SystemExit(2)
