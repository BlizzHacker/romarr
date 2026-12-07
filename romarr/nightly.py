"""Read-only Nightly comparison against the verified official ROMarr main branch.

This module never fetches Git objects into an installation and never starts
the updater. An image's immutable build provenance works without a .git tree.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

OFFICIAL_REPOSITORY = "BlizzHacker/romarr"
MAIN_REF = "refs/heads/main"
MAIN_URL = "https://api.github.com/repos/BlizzHacker/romarr/commits/main"
COMPARE_URL = "https://api.github.com/repos/BlizzHacker/romarr/compare/"
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_SSH_DENY_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
                 "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR")
_OFFICIAL_REMOTES = frozenset({
    "https://github.com/BlizzHacker/romarr",
    "https://github.com/BlizzHacker/romarr.git",
    "git@github.com:BlizzHacker/romarr.git",
    "ssh://git@github.com/BlizzHacker/romarr.git",
})


def _local_git(repo: Path, *args: str) -> str | None:
    """Use a bounded, unredirected Git read without inherited path overrides."""
    git = shutil.which("git")
    if not git:
        return None
    environment = os.environ.copy()
    for name in _SSH_DENY_ENV:
        environment.pop(name, None)
    try:
        result = subprocess.run([git, "-C", str(repo), *args],
                                capture_output=True, text=True, timeout=10,
                                check=False, env=environment)
        return result.stdout.strip() if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _is_checkout_root(root: Path) -> bool:
    """Compare paths using native separators, including Git for Windows output."""
    top = _local_git(root, "rev-parse", "--show-toplevel")
    return bool(top) and Path(top) == root


def git_checkout_release_tag(root: Path) -> str:
    """Identify a release only at the exact clean HEAD of the official source."""
    if not (root / ".git").exists():
        return ""
    if (not _is_checkout_root(root)
            or _local_git(root, "remote", "get-url", "origin") not in _OFFICIAL_REMOTES
            or _local_git(root, "status", "--porcelain", "--untracked-files=all") != ""):
        return ""
    tags = _local_git(root, "tag", "--points-at", "HEAD")
    if not tags:
        return ""
    release = re.compile(r"v(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-(?:alpha|beta|rc)\.(?:0|[1-9]\d*))?\Z")
    matches = [tag for tag in tags.splitlines() if release.fullmatch(tag)]
    return matches[0] if len(matches) == 1 else ""


def git_checkout_revision(env) -> str:
    """Read and validate the exact clean official Git HEAD; failures are not clean."""
    if (env is None or env.kind != "git" or env.branch != "main"
            or not env.repo):
        return ""
    try:
        root = Path(env.repo).resolve(strict=True)
    except (OSError, RuntimeError):
        return ""
    if (not _is_checkout_root(root)
            or _local_git(root, "symbolic-ref", "--quiet", "--short", "HEAD") != "main"
            or _local_git(root, "remote", "get-url", "origin") not in _OFFICIAL_REMOTES):
        return ""
    status = _local_git(root, "status", "--porcelain", "--untracked-files=all")
    if status is None or status:
        return ""
    full = _local_git(root, "rev-parse", "--verify", "HEAD")
    if (not full or not _SHA.fullmatch(full.lower()) or not env.commit
            or not full.lower().startswith(env.commit.lower())):
        return ""
    return full.lower()


def running_main_revision(build: dict, env=None, *, startup_git_revision: str = "") -> str:
    """Trust image provenance or a Git HEAD still equal to the service startup HEAD."""
    revision = str(build.get("source_revision") or "").lower()
    if (build.get("type") == "development"
            and build.get("source_repository") == OFFICIAL_REPOSITORY
            and build.get("source_ref") == MAIN_REF
            and _SHA.fullmatch(revision)):
        return revision
    if not _SHA.fullmatch(startup_git_revision):
        return ""
    live = git_checkout_revision(env)
    return live if live == startup_git_revision else ""


class NightlyCheckError(Exception):
    """A categorized API or response failure that carries no private credentials."""

    def __init__(self, reason: str, message: str, *, retry_after: int | None = None):
        super().__init__(message)
        self.reason = reason
        self.retry_after = retry_after


def _github_json(request_get, url: str, headers: dict) -> dict:
    """Fetch one bounded GitHub API response, retaining rate-limit distinctions."""
    from .github_metadata import GitHubMetadataBusy, GitHubMetadataError, GitHubMetadataRateLimited

    try:
        response = request_get(url, timeout=10, headers=headers)
        code = getattr(response, "status_code", None)
        if code in (403, 429):
            raise NightlyCheckError(
                "rate_limited" if code == 429
                or response.headers.get("X-RateLimit-Remaining") == "0"
                else "request_denied",
                "github.com limited or denied the Nightly revision check")
        response.raise_for_status()
        answer = response.json()
    except GitHubMetadataRateLimited as err:
        raise NightlyCheckError("rate_limited", str(err), retry_after=err.retry_after) from err
    except (GitHubMetadataBusy, NightlyCheckError):
        raise
    except GitHubMetadataError as err:
        if err.reason == "request_denied":
            raise NightlyCheckError("request_denied", str(err)) from err
        raise NightlyCheckError(
            "request_failed", f"could not verify Nightly revision: {err.reason}") from err
    except Exception as err:
        raise NightlyCheckError(
            "request_failed", f"could not verify Nightly revision: {err.__class__.__name__}") from err
    if not isinstance(answer, dict):
        raise NightlyCheckError("invalid_response", "invalid GitHub revision response")
    return answer


def _commit_date(revision: dict) -> str:
    """Read the committer date attached to an exact GitHub revision."""
    commit = revision.get("commit")
    committer = commit.get("committer") if isinstance(commit, dict) else None
    value = committer.get("date") if isinstance(committer, dict) else None
    return value if isinstance(value, str) else ""


def exact_commit_date(revision: str, request_get, headers: dict) -> str:
    """Recover missing date metadata from the exact official commit."""
    from .github_metadata import GitHubMetadataBusy

    if not _SHA.fullmatch(revision):
        return ""
    try:
        row = _github_json(request_get, MAIN_URL.removesuffix("main") + revision, headers)
    except (GitHubMetadataBusy, NightlyCheckError):
        return ""
    return _commit_date(row) if row.get("sha") == revision else ""


def compare_main_revision(running: str, request_get, headers: dict) -> dict:
    """Return current/available/unknown only after verifying commit ancestry.

    A different commit alone does not mean the checked-out revision is older.
    Both the main pointer and the ancestry comparison must be valid.
    """
    if not _SHA.fullmatch(str(running)):
        return {"state": "unknown", "reason": "nightly_build_unverified",
                "latest_revision": ""}
    try:
        main = _github_json(request_get, MAIN_URL, headers)
        latest = str(main.get("sha") or "").lower()
        build_date = _commit_date(main)
        date_fields = {"build_date": build_date} if build_date else {}
        if not _SHA.fullmatch(latest):
            raise NightlyCheckError("invalid_revision", "invalid official main revision")
        if latest == running:
            if build_date:
                date_fields["installed_build_date"] = build_date
            return {"state": "current", "reason": "nightly_revision_equal",
                    "latest_revision": latest, **date_fields}
        # GitHub returns ancestry on every page and changed files only on page one.
        comparison_url = f"{COMPARE_URL}{running}...{latest}?per_page=1&page=2"
        compared = _github_json(request_get, comparison_url, headers)
        base = compared.get("base_commit") or {}
        ancestor = compared.get("merge_base_commit") or {}
        ahead = compared.get("ahead_by")
        behind = compared.get("behind_by")
        if (not isinstance(base, dict) or not isinstance(ancestor, dict)
                or base.get("sha") != running
                or not isinstance(ahead, int) or isinstance(ahead, bool)
                or not isinstance(behind, int) or isinstance(behind, bool)
                or ahead < 0 or behind < 0):
            raise NightlyCheckError("invalid_comparison", "invalid commit comparison response")
        if (compared.get("status") == "ahead" and ahead > 0
                and behind == 0 and ancestor.get("sha") == running):
            installed_date = _commit_date(base)
            if installed_date:
                date_fields["installed_build_date"] = installed_date
            return {"state": "available", "reason": "nightly_newer_main",
                    "latest_revision": latest, **date_fields}
        return {"state": "unknown", "reason": "nightly_history_inconclusive",
                "latest_revision": latest}
    except NightlyCheckError as err:
        state = "error" if err.reason in ("request_failed", "request_denied",
                                         "rate_limited") else "unknown"
        verdict = {"state": state, "reason": err.reason, "latest_revision": "",
                   "error": str(err)}
        if err.retry_after is not None:
            verdict["retry_after"] = err.retry_after
        return verdict
