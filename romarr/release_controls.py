"""Official release channels and explicitly approved, pinned source PR previews."""
from __future__ import annotations
import hashlib
import json
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
import requests
from . import github_metadata, selfupdate, update_safety

REPO = "BlizzHacker/romarr"
API = "https://api.github.com/repos/" + REPO
CHANNELS = ("stable", "rc", "beta", "alpha", "nightly")
RANK = {"alpha": 0, "beta": 1, "rc": 2, "stable": 3}
VERSION = re.compile(r"v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-(alpha|beta|rc)\.(0|[1-9]\d*))?\Z")
SHA = re.compile(r"[0-9a-f]{40}\Z")
IDENT = re.compile(r"[0-9a-f]{32}\Z")
GitHubMetadataError = github_metadata.GitHubMetadataError
GitHubMetadataBusy = github_metadata.GitHubMetadataBusy
_CATALOGUE_LOCK = threading.Lock()
_CATALOGUE_FRESH_SECONDS = 300
_CATALOGUE_STALE_SECONDS = 86400
_catalogue = None
_catalogue_retry_at = 0.0
_catalogue_retry_seconds = 60
_catalogue_rate_limited = False


def _github_failure(path, repository, reason, response=None):
    """Sanitize diagnostics through the shared GitHub client."""
    return github_metadata._github_failure("https://api.github.com/repos/" + repository + path, reason, response)


def version_key(value):
    """Parse only supported SemVer release stages; stable sorts after its RCs."""
    match = VERSION.fullmatch(str(value or ""))
    if not match:
        return None
    major, minor, patch, stage, number = match.groups()
    return (int(major), int(minor), int(patch), RANK[stage or "stable"], int(number or 0))


def stage(value):
    """Identify a recognized tag's stability stage."""
    match = VERSION.fullmatch(str(value or ""))
    return (match.group(4) or "stable") if match else None


def installed_release_version(value):
    """Normalize packaged prerelease versions to the release tag spelling."""
    value = str(value or "")
    for compact, full in (("a", "alpha"), ("b", "beta"), ("rc", "rc")):
        match = re.fullmatch(r"(\d+\.\d+\.\d+)" + compact + r"(\d+)", value)
        if match:
            return f"{match[1]}-{full}.{match[2]}"
    return value


def _read(path, *, repository=REPO, token=None, deadline=None):
    """Route bounded metadata reads through the shared GitHub transport."""
    if token is None:
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    timeout = 10 if deadline is None else min(10, deadline - time.monotonic())
    if timeout <= 0:
        raise GitHubMetadataError("deadline_exceeded")
    headers = {"Authorization": "Bearer " + token} if token else None
    return github_metadata.read_json("https://api.github.com/repos/" + repository + path,
                                     timeout=timeout, headers=headers)


def _get(path, *, repository=REPO, token=None, deadline=None):
    """Fetch GitHub metadata without disclosing raw transport errors."""
    try:
        return _read(path, repository=repository, token=token, deadline=deadline)
    except (requests.RequestException, UnicodeError) as error:
        raise _github_failure(path, repository, type(error).__name__) from None


def preview_revision(repository, number, ref_kind, *, deadline=None):
    """Return the PR state and its comparable head or test merge revision."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*", repository):
        raise ValueError("Invalid preview repository")
    pull = _get(f"/pulls/{number}", repository=repository, deadline=deadline)
    if not isinstance(pull, dict) or pull.get("number") != number:
        raise ValueError("Invalid preview pull request")
    state = pull.get("state")
    if state == "closed":
        return state, None
    if state != "open":
        raise ValueError("Invalid preview pull request state")
    if ref_kind == "merge":
        if pull.get("mergeable") is None:
            return "pending", None
        if pull.get("mergeable") is not True:
            return state, None
        latest = pull.get("merge_commit_sha")
    else:
        head = pull.get("head")
        latest = head.get("sha") if isinstance(head, dict) else None
    if not isinstance(latest, str) or not SHA.fullmatch(latest):
        raise ValueError("Invalid preview revision")
    return state, latest


def preview_commit_time(repository, revision, *, deadline):
    """Look up the exact commit date within the remaining PR check budget."""
    now = time.monotonic()
    if not SHA.fullmatch(revision) or now >= deadline:
        return ""
    try:
        row = _get(f"/commits/{revision}", repository=repository, deadline=min(deadline, now + 3))
    except (GitHubMetadataError, GitHubMetadataBusy):
        return ""
    if not isinstance(row, dict) or row.get("sha") != revision:
        return ""
    commit = row.get("commit")
    committer = commit.get("committer") if isinstance(commit, dict) else None
    stamp = committer.get("date") if isinstance(committer, dict) else None
    return stamp if isinstance(stamp, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", stamp) else ""


def _release_highlights(body):
    """Keep a small plain-text excerpt from published release notes."""
    if not isinstance(body, str):
        return []
    lines = re.sub(r"<!--.*?(?:-->|\Z)", "", body[:16000], flags=re.DOTALL).splitlines()
    heading = re.compile(r"^\s*#{1,6}\s+")
    for index, line in enumerate(lines):
        title = heading.sub("", line).strip().lower().replace("’", "'")
        if heading.match(line) and title in {"highlights", "what's changed", "what's new"}:
            section = lines[index + 1:]
            end = next((i for i, item in enumerate(section) if heading.match(item)), len(section))
            if any(item.strip() for item in section[:end]):
                lines = section[:end]
                break
    highlights = []
    for line in lines:
        line = line.strip()
        if not line or heading.match(line) or line.startswith(("<!--", "![", "**Full Changelog**")):
            continue
        line = re.sub(r"^(?:[-*+] |\d+\. )", "", line)
        line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)
        if line:
            highlights.append(line if len(line) <= 240 else line[:239].rstrip() + "…")
        if len(highlights) == 5:
            break
    return highlights


def releases(channel="stable"):
    """Inspect at most three pages (180 releases) for the selected stability stage."""
    if channel not in RANK:
        raise ValueError("Choose stable, rc, beta or alpha for release tags")
    rows = []
    for page in range(1, 4):
        batch = _get("/releases?per_page=60&page=" + str(page))
        if not isinstance(batch, list) or any(not isinstance(row, dict) for row in batch):
            raise _github_failure("/releases", REPO, "invalid_catalogue")
        rows.extend(batch[:60])
        if len(batch) < 60:
            break
    result = []
    for row in rows:
        tag = row.get("tag_name", "")
        kind = stage(tag)
        if row.get("draft") or kind is None or RANK[kind] < RANK[channel]:
            continue
        if kind == "stable" and row.get("prerelease"):
            continue
        result.append({"tag": tag, "stage": kind, "name": str(row.get("name") or tag)[:200],
                       "url": "https://github.com/" + REPO + "/releases/tag/" + tag,
                       "published": str(row.get("published_at") or "")[:40],
                       "highlights": _release_highlights(row.get("body"))})
    return sorted(result, key=lambda row: version_key(row["tag"]), reverse=True)


def browse_releases(channel="stable"):
    """Share one catalogue for browsing. Install and check paths use live releases."""
    global _catalogue, _catalogue_retry_at, _catalogue_retry_seconds, _catalogue_rate_limited
    if channel not in RANK:
        raise ValueError("Choose stable, rc, beta or alpha for release tags")

    def for_channel(snapshot, *, stale=False):
        return {
            "items": [dict(row) for row in snapshot[1] if RANK[row["stage"]] >= RANK[channel]],
            "stale": stale,
        }

    def usable(snapshot, age):
        return snapshot is not None and time.monotonic() - snapshot[0] < age

    snapshot = _catalogue
    if usable(snapshot, _CATALOGUE_FRESH_SECONDS):
        return for_channel(snapshot)
    if not _CATALOGUE_LOCK.acquire(blocking=False):
        if usable(snapshot, _CATALOGUE_STALE_SECONDS):
            return for_channel(snapshot, stale=True)
        if not _CATALOGUE_LOCK.acquire(timeout=10):
            raise GitHubMetadataError()
    try:
        snapshot = _catalogue
        if usable(snapshot, _CATALOGUE_FRESH_SECONDS):
            return for_channel(snapshot)
        retry_after = _catalogue_retry_at - time.monotonic()
        if retry_after > 0:
            if usable(snapshot, _CATALOGUE_STALE_SECONDS):
                return for_channel(snapshot, stale=True)
            if _catalogue_rate_limited:
                raise github_metadata.GitHubMetadataRateLimited(retry_after)
            raise GitHubMetadataError()
        try:
            rows = releases("alpha")
        except GitHubMetadataBusy:
            if usable(snapshot, _CATALOGUE_STALE_SECONDS):
                return for_channel(snapshot, stale=True)
            raise
        except GitHubMetadataError as error:
            delay = max(_catalogue_retry_seconds, getattr(error, "retry_after", 0))
            _catalogue_retry_at = time.monotonic() + delay
            _catalogue_rate_limited = isinstance(error, github_metadata.GitHubMetadataRateLimited)
            _catalogue_retry_seconds = min(900, 2 * _catalogue_retry_seconds)
            if usable(snapshot, _CATALOGUE_STALE_SECONDS):
                return for_channel(snapshot, stale=True)
            raise
        _catalogue = (time.monotonic(), rows)
        _catalogue_retry_at = 0.0
        _catalogue_retry_seconds = 60
        _catalogue_rate_limited = False
        return for_channel(_catalogue)
    finally:
        _CATALOGUE_LOCK.release()


def check_channel(service, channel, running, *, request_id=""):
    """Check preview release tags; applying them remains an explicit action."""
    from .build_info import get_build_info
    try:
        rows = releases(channel)
    except github_metadata.GitHubMetadataBusy:
        raise
    except github_metadata.GitHubMetadataRateLimited as exc:
        service._record_update_check("error", "rate_limited", checked_channel=channel, error=str(exc))
        return {"ok": False, "state": "error", "reason": "rate_limited",
                "retry_after": exc.retry_after, "update_available": False, "message": str(exc)}
    except (ValueError, OSError, requests.RequestException) as exc:
        service._record_update_check("error", "release_catalogue_unavailable", checked_channel=channel,
                                     error=str(exc))
        return {"ok": False, "state": "error", "message": str(exc)}
    if service._effective_update_channel(service.store.settings) != channel:
        return {"ok": False, "state": "unknown", "message": "Channel changed during the check; check again"}
    current = version_key(installed_release_version(running))
    if not rows or current is None or get_build_info(running)["type"] == "development":
        service._record_update_check("unknown", "no_comparable_release", checked_channel=channel)
        return {"ok": True, "state": "unknown", "update_available": False,
                "message": "No comparable release is available for this channel"}
    latest = rows[0]["tag"].lstrip("v")
    newer = version_key(latest) > current
    state = "available" if newer else "current"
    installed_date = next((row.get("published", "") for row in rows
                           if version_key(row["tag"]) == current), "")
    service._record_update_check(
        state, "newer_release" if newer else "current_release",
        checked_channel=channel, latest=latest, request_id=request_id,
        build_date=rows[0].get("published", ""), installed_build_date=installed_date)
    return {"ok": True, "state": state, "latest": latest, "update_available": newer,
            "message": (latest + " is available. Preview releases require manual application." if newer else "Up to date for " + channel)}


def _pr_target_error(row):
    """Check the source metadata required for discovery and inspection."""
    head, base = row.get("head"), row.get("base")
    if row.get("state") == "closed":
        number = row.get("number")
        return f"PR #{number} is closed."
    if row.get("state") != "open":
        return "GitHub did not confirm this PR is open."
    if (not isinstance(head, dict) or not isinstance(base, dict)
            or not isinstance(base.get("repo"), dict)):
        return "Invalid PR source identities."
    if base["repo"].get("full_name") != REPO or base.get("ref") != "main":
        return "Choose a pull request targeting official ROMarr’s main branch."
    head_sha, base_sha = head.get("sha"), base.get("sha")
    if not (isinstance(head_sha, str) and SHA.fullmatch(head_sha)
            and isinstance(base_sha, str) and SHA.fullmatch(base_sha)):
        return "GitHub did not return exact source identities."
    return None


def list_prs(page=1):
    """Read one page of inspectable official-main PRs without fetching code."""
    if type(page) is not int or page < 1:
        raise ValueError("Choose a valid pull request page.")
    page_size = 30
    path = f"/pulls?state=open&base=main&per_page={page_size}"
    if page > 1:
        path += f"&page={page}"
    rows = _get(path)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise _github_failure("/pulls", REPO, "invalid_catalogue")
    items = [{"number": r["number"], "title": str(r.get("title") or "")[:200],
              "author": str((r.get("user") or {}).get("login") or "")[:100],
              "url": "https://github.com/" + REPO + "/pull/" + str(r["number"])}
             for r in rows[:page_size] if type(r.get("number")) is int and 1 <= r["number"] <= 999999
             and isinstance(r.get("user") or {}, dict) and _pr_target_error(r) is None]
    # Filtered rows do not tell us whether the remote catalogue has ended.
    return {"items": items, "next_page": page + 1 if len(rows) == page_size else None}


def inspect_pr(number):
    """Resolve one official PR's exact head/base and checks for owner review."""
    if type(number) is not int or not 1 <= number <= 999999:
        raise ValueError("Enter a valid PR number")
    try:
        row = _get("/pulls/" + str(number))
    except GitHubMetadataError as error:
        if error.status_code == 404:
            raise ValueError(f"Couldn’t find PR #{number} in official ROMarr.") from None
        raise
    if not isinstance(row, dict) or type(row.get("number")) is not int or row["number"] != number:
        raise ValueError("GitHub returned a different or invalid PR identity")
    error = _pr_target_error(row)
    if error:
        raise ValueError(error)
    head, base = row["head"], row["base"]
    response = _get("/commits/" + head["sha"] + "/check-runs?per_page=100")
    if not isinstance(response, dict):
        raise ValueError("Couldn’t verify all checks for this PR.")
    checks = response.get("check_runs", [])
    count = response.get("total_count", 0)
    if (not isinstance(checks, list) or any(not isinstance(check, dict) for check in checks)
            or type(count) is not int or not 0 <= count <= 100 or count != len(checks)):
        raise ValueError("Couldn’t verify all checks for this PR.")
    if any(check.get("conclusion") is not None and not isinstance(check["conclusion"], str) for check in checks):
        raise ValueError("Couldn’t verify all checks for this PR.")
    passed = any(c.get("name") == "test" and c.get("conclusion") == "success" for c in checks)
    passed = passed and all(c.get("status") == "completed" and c.get("conclusion") in ("success", "neutral", "skipped") for c in checks)
    status = _get("/commits/" + head["sha"] + "/status?per_page=100")
    if not isinstance(status, dict):
        raise ValueError("Couldn’t verify all checks for this PR.")
    contexts = status.get("statuses")
    count = status.get("total_count", 0)
    if (not isinstance(contexts, list) or any(not isinstance(context, dict) for context in contexts)
            or type(count) is not int or not 0 <= count <= 100 or count != len(contexts)):
        raise ValueError("Couldn’t verify all checks for this PR.")
    passed = passed and (not contexts or status.get("state") == "success")
    passed = passed and all(c.get("state") == "success" for c in contexts)
    failures = {"failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale"}
    failed_checks = any(c.get("conclusion") in failures for c in checks) or any(
        c.get("state") in ("error", "failure") for c in contexts)
    running_checks = any(c.get("status") != "completed" for c in checks) or any(
        c.get("state") == "pending" for c in contexts)
    checks_state = ("passed" if passed else "failed" if failed_checks else
                    "running" if running_checks else "unverified")
    if not isinstance(row.get("user") or {}, dict):
        raise ValueError("Invalid PR author metadata")
    return {"number": number, "title": str(row.get("title") or "")[:200],
            "author": str((row.get("user") or {}).get("login") or "")[:100],
            "highlights": _release_highlights(row.get("body")),
            "head": head["sha"], "base": base["sha"], "draft": bool(row.get("draft")),
            "url": "https://github.com/" + REPO + "/pull/" + str(number),
            "checks_passed": bool(passed), "checks_state": checks_state, "checks": [{"name": str(c.get("name") or "")[:150],
                "status": c.get("status"), "conclusion": c.get("conclusion")} for c in checks],
            "source_ref": "refs/pull/" + str(number) + "/head",
            "build_guidance": "Review the author and code. Source installs can apply only a clean fast-forward PR. Docker/native apps need a separately built and verified preview package; see docs/UPDATE-CHANNELS.md."}


def active_preview(env=None):
    """Read preview identity only when the current Git commit matches the record."""
    try:
        root = (Path(env.repo) if getattr(env, "repo", "") else Path(__file__).resolve().parent.parent).resolve(strict=True)
        entry = root / ".git"
        # Normal non-preview installs need no subprocess on every build-info read.
        if entry.is_dir() and not (entry / "romarr-preview.json").is_file():
            return None
        if not entry.is_dir() and not entry.is_file():
            return None
        if Path(update_safety._cmd("git", "rev-parse", "--show-toplevel", cwd=root)).resolve(strict=True) != root:
            return None
        gitdir = Path(update_safety._cmd("git", "rev-parse", "--absolute-git-dir", cwd=root)).resolve(strict=True)
        if not gitdir.is_dir() or not gitdir.is_relative_to(root):
            return None
        marker = gitdir / "romarr-preview.json"
        if not marker.is_file() or marker.is_symlink() or marker.stat().st_size > 65536:
            return None
        value = json.loads(marker.read_text())
        if (not isinstance(value, dict) or type(value.get("number")) is not int
                or not 1 <= value["number"] <= 999999
                or not isinstance(value.get("head"), str) or not SHA.fullmatch(value["head"])
                or not isinstance(value.get("backup_id"), str) or not IDENT.fullmatch(value["backup_id"])
                or not isinstance(value.get("previous_commit"), str) or not SHA.fullmatch(value["previous_commit"])):
            return None
        actual = update_safety._cmd("git", "rev-parse", "HEAD", cwd=root)
        if actual != value["head"]:
            return None
        return {"number": value["number"], "head": value["head"], "backup_id": value["backup_id"],
                "previous_commit": value["previous_commit"], "automatic_updates_disabled": True}
    except (ValueError, OSError, KeyError, subprocess.SubprocessError):
        return None


def preview_provenance():
    """Make a preview distinguishable from the baked stable version it started from."""
    preview = active_preview()
    if not preview:
        return None
    return {"romarr_build_kind": "development", "romarr_source_ref": "refs/pull/%s/head" % preview["number"],
            "romarr_source_revision": preview["head"], "romarr_source_repository": REPO}


def apply_pr(service, body):
    """Revalidate a manually approved PR, back up configuration and launch a pinned update."""
    if not isinstance(body, dict) or body.get("confirm") is not True:
        raise ValueError("Explicit confirmation is required")
    info = inspect_pr(body.get("number"))
    if body.get("head") != info["head"] or body.get("base") != info["base"]:
        raise ValueError("PR head or base changed. Inspect the PR again before applying it")
    if info["draft"] or not info["checks_passed"]:
        raise ValueError("The PR is draft, has pending/failed checks, or has no passing test job")
    if body.get("acknowledgement") != "APPLY PR #" + str(info["number"]):
        raise ValueError("Type APPLY PR # followed by the PR number to confirm running its code")
    env = selfupdate.detect()
    if not env.can_apply:
        return {"ok": False, "error": env.detail or "This installation cannot change its bundled code",
                "guidance": info["build_guidance"]}
    with service._lock:
        if selfupdate.queue_busy(service.queue):
            return {"ok": False, "deferred": True, "error": "Wait for all downloads and imports to finish"}
        ident = uuid.uuid4().hex
        prepared = {}
        def prepare(state):
            """Only the atomically reserved updater may create provenance or backups."""
            if active_preview(env):
                raise ValueError("Restore the active preview before applying a different PR")
            marker = state["gitdir"] / "romarr-preview.json"
            if marker.is_symlink():
                raise ValueError("Preview marker must not be a link")
            update_safety._cmd("git", "fetch", "--no-tags", "origin", info["source_ref"], cwd=state["repo"])
            if update_safety._cmd("git", "rev-parse", "FETCH_HEAD", cwd=state["repo"]) != info["head"]:
                raise ValueError("PR changed while fetching. Inspect it again")
            try:
                update_safety._cmd("git", "merge-base", "--is-ancestor", state["commit"], info["head"], cwd=state["repo"])
            except subprocess.CalledProcessError as exc:
                raise ValueError("This PR diverges from your build. Use a separate preview build; local commits were preserved") from exc
            if service.store.database is not None:
                if getattr(service.store, "state_crypto", None) is not None:
                    raise ValueError("Encrypted database state cannot be backed up automatically for a preview; export it first")
                # The file is only what was there before the move.
                raw = service.store.document_text().encode()
            else:
                with service.store.path.open("rb") as source:
                    raw = source.read(16 * 1024 * 1024 + 1)
            if len(raw) > 16 * 1024 * 1024:
                raise ValueError("Configuration is too large for an automatic preview backup; export it first")
            if not isinstance(json.loads(raw), dict):
                raise ValueError("Configuration backup is not a valid state object")
            folder = state["gitdir"] / "romarr-preview-backups"
            folder.mkdir(mode=0o700, exist_ok=True)
            if folder.is_symlink():
                raise ValueError("Preview backup directory must not be a link")
            folder.chmod(0o700)
            config = folder / (ident + ".config.json")
            with config.open("xb") as output:
                os.chmod(config, 0o600)
                output.write(raw); output.flush(); os.fsync(output.fileno())
            if hashlib.sha256(config.read_bytes()).digest() != hashlib.sha256(raw).digest():
                raise ValueError("Preview configuration backup verification failed")
            record = {"number": info["number"], "head": info["head"], "base": info["base"], "backup_id": ident,
                      "previous_commit": state["commit"], "branch": state["branch"],
                      "config_sha256": hashlib.sha256(raw).hexdigest(), "created": int(time.time())}
            marker.write_text(json.dumps(record)); marker.chmod(0o600)
            record_path = folder / (ident + ".json")
            record_path.write_text(json.dumps(record)); record_path.chmod(0o600)
            update_safety._cmd("git", "update-ref", "refs/romarr/rollback/" + ident, state["commit"], cwd=state["repo"])
            prepared.update(marker=marker, lock=state["gitdir"] / update_safety.LOCK_NAME,
                            auto=service.store.settings.get("auto_update", False))
            service.store.update_settings({"auto_update": False})
        result = update_safety.launch(env, info["source_ref"], expected_revision=info["head"], expected_base=info["base"], prepare=prepare)
        if not result.get("ok") and prepared:
            # A retained claim means systemd may have started the worker even if
            # its acknowledgement failed. Preserve provenance and disable auto-apply.
            if prepared["lock"].exists():
                result["recovery_required"] = True
                result["backup_id"] = ident
            else:
                prepared["marker"].unlink(missing_ok=True)
                service.store.update_settings({"auto_update": prepared["auto"]})
        elif result.get("ok"):
            result["backup_id"] = ident
        return result



def restore_preview(service, body):
    """Restore only the recorded previous code, never overwrite newer owner changes."""
    if not isinstance(body, dict) or body.get("confirm") is not True:
        raise ValueError("Confirm restoring the previous code")
    env = selfupdate.detect()
    with service._lock:
        info = active_preview(env)
        if not info or body.get("backup_id") != info["backup_id"]:
            raise ValueError("No matching active preview exists, or the checkout changed")
        if selfupdate.queue_busy(service.queue):
            raise ValueError("Wait for downloads and imports to finish")
        return update_safety.launch(env, "refs/romarr/rollback/" + info["backup_id"])
