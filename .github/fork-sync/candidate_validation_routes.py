"""Select pre-publication checks for an exact ROMarr merge candidate."""

import argparse
from dataclasses import asdict, dataclass
import json
import re
import subprocess
import sys


LOCAL_REQUIREMENTS = "aa5e1443cc55bf6cfcebb59a7a93f31cd4d81012"
OBJECT_ID = re.compile(r"[0-9a-f]{40}\Z")
DOCKER_INPUTS = {
    ".dockerignore", "Dockerfile", "Dockerfile.browser",
    "Dockerfile.dockerignore", "Dockerfile.browser.dockerignore",
    ".github/workflows/docker.yml", ".github/workflows/docker-candidate.yml",
}
NAS_TARGETS = {
    "asustor", "openmediavault", "qnap", "synology", "terramaster", "ugreen",
}
NAS_WORKFLOWS = {
    ".github/workflows/fork-nas-smoke.yml",
    ".github/workflows/nas-candidate.yml",
    ".github/workflows/nas-packages.yml",
}
ANDROID_INPUTS = {
    ".github/workflows/android-ci.yml", ".github/workflows/fork-sync-quality-candidate.yml",
    "scripts/build-android.sh",
    "scripts/build-android-audit.py", "VERSION",
}
COMPOSE_INPUTS = {
    ".github/workflows/compose-smoke.yml", ".github/workflows/fork-sync-quality-candidate.yml",
    "docker-compose.yml",
    "scripts/compose-library-smoke.sh",
}


@dataclass(frozen=True)
class ValidationRoutes:
    linux: str
    docker: str
    android: bool
    compose: bool
    nas: bool
    packaging: tuple[str, ...]
    security: bool = True
    windows: bool = True


def requirements_path(path):
    return "/" not in path and path.startswith("requirements") and path.endswith(".txt")


def select_checks(paths, requirements_blob):
    """Choose the required checks without executing files from the candidate."""
    if requirements_blob is not None and not OBJECT_ID.fullmatch(requirements_blob):
        raise ValueError("Invalid candidate requirements blob")
    changed = set(paths)
    if any(not path or path.startswith("/") for path in changed):
        raise ValueError("Invalid changed path")
    dependencies_changed = any(requirements_path(path) for path in changed)
    dependencies_unpinned = requirements_blob != LOCAL_REQUIREMENTS
    docker_changed = bool(changed & DOCKER_INPUTS) or any(
        path.startswith("docker/") for path in changed
    )
    application_changed = any(path.startswith("romarr/") for path in changed)
    targets = {
        path.split("/", 2)[1] for path in changed
        if path.startswith("packaging/") and path.count("/") >= 2
    }
    return ValidationRoutes(
        linux="hosted" if dependencies_changed or dependencies_unpinned else "local",
        docker="hosted" if docker_changed or dependencies_changed or dependencies_unpinned else "local",
        android=dependencies_changed or application_changed or bool(changed & ANDROID_INPUTS)
        or any(path.startswith("desktop/android/") for path in changed),
        compose=dependencies_changed or application_changed or docker_changed
        or bool(changed & COMPOSE_INPUTS),
        nas=bool(targets & NAS_TARGETS or changed & NAS_WORKFLOWS),
        packaging=tuple(sorted(targets - NAS_TARGETS)),
    )


def checks_for_candidate(repo, fork, candidate):
    """Read paths and the dependency blob from Git; treat deletes as changes."""
    if not all(OBJECT_ID.fullmatch(ref) for ref in (fork, candidate)):
        raise ValueError("Fork and candidate must be exact commit IDs")
    command = ["git", "--no-replace-objects", "-C", repo]
    for ref in (fork, candidate):
        subprocess.run(
            [*command, "cat-file", "-e", ref + "^{commit}"],
            check=True, capture_output=True,
        )
    changes = subprocess.check_output(
        [*command, "diff", "--no-ext-diff", "--no-renames", "--name-only",
         "-z", fork, candidate, "--"]
    )
    if changes and not changes.endswith(b"\0"):
        raise ValueError("Incomplete Git path inventory")
    paths = [path.decode("utf-8", errors="strict") for path in changes.split(b"\0")[:-1]]
    entry = subprocess.check_output(
        [*command, "ls-tree", candidate, "--", "requirements.txt"], text=True,
    ).strip()
    blob = None
    if entry:
        meta, path = entry.split("\t", 1)
        mode, kind, blob = meta.split()
        if path != "requirements.txt" or kind != "blob" or mode not in {"100644", "100755"}:
            raise ValueError("Candidate requirements must be a regular Git file")
    return select_checks(paths, blob)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--fork", required=True)
    parser.add_argument("--candidate", required=True)
    args = parser.parse_args()
    try:
        routes = checks_for_candidate(args.repo, args.fork, args.candidate)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"Candidate validation routing failed: {error}", file=sys.stderr)
        return 2
    print(json.dumps(asdict(routes), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
