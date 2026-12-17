"""The checksum-pinned CI tools must never follow a non-HTTPS redirect."""
import shlex
from pathlib import Path

import pytest


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


@pytest.mark.parametrize(("workflow", "target"), [
    ("helm-chart.yml", "$RUNNER_TEMP/helm.tgz"),
    ("nas-packages.yml", "$RUNNER_TEMP/apkg-tools.py"),
])
def test_ci_artifact_download_requires_https(workflow, target):
    """Restrict the initial URL and redirects without forbidding HTTPS redirects."""
    commands = [
        shlex.split(line.strip().removesuffix("\\")) for line in
        (WORKFLOWS / workflow).read_text(encoding="utf-8").splitlines()
        if line.lstrip().startswith("curl ") and target in line
    ]
    assert len(commands) == 1
    command = commands[0]
    assert "--proto" in command and "--proto-redir" in command
    assert command[command.index("--proto") + 1] == "=https"
    assert command[command.index("--proto-redir") + 1] == "=https"


@pytest.mark.parametrize(("workflow", "lock"), [
    ("docker.yml", "ci.txt"),
    ("snyk.yml", "ci.txt"),
])
def test_ci_installs_hash_pinned_wheels_with_only_the_rom_hub_source_exception(workflow, lock):
    """Require wheels except the explicitly pinned ROM Hub source archive."""
    lines = [
        line for line in (WORKFLOWS / workflow).read_text(encoding="utf-8").splitlines()
        if "pip install " in line and f"-r locks/{lock}" in line
    ]
    assert len(lines) == 1
    assert "--only-binary=:all:" in lines[0]
    assert "--require-hashes" in lines[0]
    assert ("--no-binary=rom-hub" in lines[0]) == (lock == "ci.txt")
