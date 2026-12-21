"""The Docker install surface, pinned at the level a reader trusts.

None of this can start a container in CI, so each test asserts the property
whose absence produced a real failure, and names the failure. All four were
observed on a live Docker host before they were fixed:

  * `${VAR:-?ERROR}` was documented as fail-fast validation and is not. `:-`
    supplies a default, so the second compose file quietly set the Prowlarr
    API key to the literal string "?ERROR" and connected with it.
  * Placeholder bind-mount paths are not inert. Docker creates a missing
    source, so `/path/to/roms` produced a container that started, reported
    healthy, and filed ROMs into a directory nothing scanned.
  * A `docker run` with no restart policy does not survive a host reboot, and
    the README's command was the one people copy.
  * The entrypoint's writability check ran as root, which passes `test -w` on
    nearly everything, so it could not fail for the reason it printed.
"""

from __future__ import annotations

import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker-compose.yml"
ENTRYPOINT = ROOT / "docker" / "entrypoint.sh"
DOCKERFILE = ROOT / "Dockerfile"
README = ROOT / "README.md"
INSTALL = ROOT / "docs" / "INSTALL.md"


def _directives(path: pathlib.Path) -> str:
    """The compose file with its comments removed.

    The comments in that file deliberately quote both mistakes below in order
    to explain them, so a naive substring search finds the explanation and
    fails. What is being pinned is what compose executes.
    """
    return "\n".join(line for line in path.read_text(encoding="utf-8").splitlines()
                     if not line.lstrip().startswith("#"))


def test_there_is_exactly_one_compose_file():
    """Two files opening with the same sentence gave nobody a way to choose.

    docker-compose-alt.yml existed for env-var validation that did not work.
    The idea is kept in the one file; a second one coming back means the
    choice is unexplained again.
    """
    found = sorted(p.name for p in ROOT.glob("docker-compose*.y*ml"))
    assert found == ["docker-compose.yml"], (
        f"more than one compose file ships: {found}")


def test_the_compose_file_does_not_use_the_fail_fast_form_that_is_not_one():
    """`:-?` reads like `:?` and behaves like the opposite.

    Verified against docker compose on a real host: `${MISSING:-?ERROR}`
    resolves to the literal string "?ERROR" and the container starts with it.
    """
    offenders = re.findall(r"\$\{[A-Z_]+:-\?[^}]*\}", _directives(COMPOSE))
    assert not offenders, (
        f"{offenders} looks like validation and is a default. Use ${{VAR:?msg}}.")


def test_the_two_silently_wrong_paths_have_no_default():
    """Everything else that can be wrong is reported. These two are not.

    Docker creates a missing bind-mount source, so a placeholder produces a
    green install writing ROMs where nothing looks. Compose has to stop.
    """
    body = _directives(COMPOSE)
    for var in ("ROMARR_ROMS", "ROMARR_DOWNLOADS"):
        assert re.search(rf"\$\{{{var}:\?[^}}]+\}}", body), (
            f"{var} is not a required interpolation, so an unedited file "
            "starts and files ROMs into a directory nobody scans")
    assert "/path/to/roms" not in body, (
        "a placeholder path is not inert -- Docker creates it")


def test_the_compose_file_comes_back_after_a_reboot():
    assert re.search(r"^\s*restart:\s*unless-stopped\s*$", COMPOSE.read_text(
        encoding="utf-8"), re.M), "no restart policy"


def test_the_documented_docker_run_comes_back_after_a_reboot():
    """The README command is the one people copy, so it has to be complete."""
    for doc in (README, INSTALL):
        text = doc.read_text(encoding="utf-8")
        for block in re.findall(r"docker run[^`]+", text):
            assert "--restart" in block, (
                f"{doc.name} documents a `docker run` with no restart policy; "
                "it will not survive a host reboot")


def test_the_documented_docker_run_uses_an_absolute_config_path():
    """`-v ./config:/config` needs Docker Engine 23+.

    Older daemons reject a relative bind source as an invalid volume name, and
    the error names volumes rather than the path, so it reads as a bug in the
    image.
    """
    for doc in (README, INSTALL):
        text = doc.read_text(encoding="utf-8")
        for block in re.findall(r"docker run[^`]+", text):
            assert "-v ./" not in block, (
                f"{doc.name} documents a relative bind mount in `docker run`")


def test_the_entrypoint_tests_writability_as_the_user_it_will_run_as():
    """Root passes `test -w` on nearly everything.

    The check printed "/config is not writable by ${PUID}:${PGID}" while
    running as root, so it was incapable of failing for that reason.
    """
    body = ENTRYPOINT.read_text(encoding="utf-8")
    assert 'su-exec "${PUID}:${PGID}" test -w /config' in body, (
        "the writability check does not run as the target user")


def test_the_entrypoint_owns_the_whole_of_config_not_just_the_directory():
    """A root-owned romarr.json under a PUID container was unreadable.

    ROMarr answered that by starting from defaults and saving over it: the API
    key was regenerated, the history emptied, and the install came back
    unclaimed, so the next visitor to the port set the password. Measured on a
    live container before the fix.
    """
    body = ENTRYPOINT.read_text(encoding="utf-8")
    assert 'chown -R "${PUID}:${PGID}" /config' in body, (
        "only the directory is chowned, which leaves a root-owned state file "
        "unreadable inside a writable directory")


def test_media_permissions_are_configurable_without_rewriting_downloads():
    body = ENTRYPOINT.read_text(encoding="utf-8")
    assert 'UMASK="${UMASK:-002}"' in body
    assert 'umask "$UMASK"' in body
    assert 'chown -R "${PUID}:${PGID}" /config' in body
    assert not re.search(r"(?:chown|chmod)[^\n]*(?:/downloads|/roms|\$LIBRARY_PATH)", body), (
        "entrypoint must not rewrite ownership or modes on media bind mounts")

    compose = _directives(COMPOSE)
    assert re.search(r'^\s*UMASK:\s*["\']002["\']\s*$', compose, re.M)
    guide = INSTALL.read_text(encoding="utf-8")
    assert "files with\nmode `0664`" in guide
    assert "directories with mode `0775`" in guide


def test_the_live_image_proves_a_download_bind_mount_is_unchanged():
    workflow = (ROOT / ".github" / "workflows" / "docker.yml").read_text(
        encoding="utf-8"
    )
    assert "before=$(stat -c '%u:%g:%a'" in workflow
    assert "after=$(stat -c '%u:%g:%a'" in workflow
    assert 'test "$after" = "$before"' in workflow
    assert "server process did not inherit UMASK=002" in workflow


def test_the_entrypoint_refuses_rather_than_letting_state_be_overwritten():
    body = ENTRYPOINT.read_text(encoding="utf-8")
    assert "ROMARR_DATA" in body, (
        "ROMARR_DATA can point outside /config, where nothing above has "
        "touched it -- that case needs its own check")
    assert 'test -r "$STATE"' in body


def test_the_healthcheck_asks_the_port_romarr_was_told_to_use():
    """A hardcoded 6868 reports unhealthy forever on a moved port."""
    body = DOCKERFILE.read_text(encoding="utf-8")
    assert "HEALTHCHECK" in body
    assert "ROMARR_PORT" in body.split("HEALTHCHECK", 1)[1]


def test_the_runtime_image_opens_alpines_versioned_seccomp_library():
    """Alpine has libseccomp.so.2 but ctypes looks for libseccomp.so.

    The package was installed and the image still raised ``Unable to find
    libseccomp``. The loader fallback is the difference between ROM Hub being
    present and its plugins actually being confined.
    """
    body = DOCKERFILE.read_text(encoding="utf-8")
    assert r'or \"/usr/lib/libseccomp.so.2\"' in body
    assert "from rom_hub.sandbox import install; install()" in body, (
        "the image does not prove that its seccomp filter can actually load")
    assert '[ "$TARGETARCH" = "amd64" ]' in body, (
        "the filter-load proof must run on the native smoke leg, not QEMU")


def test_the_image_proves_rom_hubs_catalogue_is_not_empty():
    """Importable ROM Hub is not useful when its wheel omitted plugins.json."""
    workflow = (ROOT / ".github" / "workflows" / "docker.yml").read_text(
        encoding="utf-8"
    )
    assert "from rom_hub.catalog_sources import load_all" in workflow
    assert "assert c.entries" in workflow
    assert "ROM Hub installed without its plugin catalogue" in workflow


def test_the_runtime_image_can_clone_a_bundled_plugin():
    """The registry installer shells out to git; importing ROM Hub is not enough."""
    body = DOCKERFILE.read_text(encoding="utf-8")
    runtime = body.rsplit("\nFROM ", 1)[-1]
    assert re.search(r"apk add --no-cache[^\n]*\bgit\b", runtime), (
        "git is missing from the runtime image, so every registry install fails")

    workflow = (ROOT / ".github" / "workflows" / "docker.yml").read_text(
        encoding="utf-8"
    )
    assert "command -v git" in workflow
    assert "rom-hub plugin install archive-org" in workflow, (
        "the image proves the catalogue exists but never proves a pinned plugin installs")


def test_the_install_guide_exists_and_the_readme_sends_people_to_it():
    assert INSTALL.is_file()
    assert "docs/INSTALL.md" in README.read_text(encoding="utf-8"), (
        "the full install guide is unreachable from the README")


def test_both_images_build_igir_from_the_same_lockfile():
    """Both Docker builds use the same Igir version and dependency fixes."""
    import json

    from romarr.hub import IGIR_VERSION

    folder = ROOT / "docker" / "igir"
    package = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    locked = json.loads((folder / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    assert package["dependencies"]["igir"] == locked["node_modules/igir"]["version"] == IGIR_VERSION
    resolved_spawn = {item["version"] for name, item in locked.items() if name.endswith("/cross-spawn")}
    assert resolved_spawn == {package["overrides"]["cross-spawn"]}
    for filename in ("Dockerfile", "Dockerfile.browser"):
        dockerfile = (ROOT / filename).read_text(encoding="utf-8")
        assert "COPY docker/igir/package.json docker/igir/package-lock.json /opt/romarr/igir/" in dockerfile
        assert "npm ci --prefix /opt/romarr/igir --omit=dev" in dockerfile


def test_browser_image_preserves_a_client_only_venv_and_sqlite_fix():
    """The Ubuntu browser edition ships the driver, not its build tooling or Chromium."""
    browser = (ROOT / "Dockerfile.browser").read_text(encoding="utf-8")
    assert re.search(r"^FROM ubuntu:26\.04@sha256:[a-f0-9]{64} AS browser-base$", browser, re.M)
    assert "libsqlite3-0" in browser and 'ge 3.46.1-9ubuntu0.5' in browser
    deps, runtime = browser.split("\nFROM browser-base\n")
    assert "python3 -m venv" in deps and "python3-venv=" in deps
    assert "python3-venv" not in runtime
    assert "COPY --from=browser-dependencies /opt/romarr-browser-venv" in runtime
    assert 'rm -- "$driver"' in deps and '"driver" / "node"' in deps
    assert "ENV PLAYWRIGHT_NODEJS_PATH=/usr/local/bin/node" in runtime
    assert runtime.index("COPY --from=igir-builder /usr/local/bin/node") < runtime.index("RUN python -m playwright --version")
    assert "p.request.new_context()" in runtime
    assert not re.search(r"^(?!\s*#).*playwright\s+install(?:\s|$)", browser, re.M)


def test_browser_runtime_blocks_unpatched_shadow_packages():
    """The shared final-image base rejects old Ubuntu shadow packages."""
    browser = (ROOT / "Dockerfile.browser").read_text(encoding="utf-8")
    base = browser.split(" AS browser-base\n", 1)[1].split("\nFROM browser-base AS browser-dependencies", 1)[0]
    floor = "1:4.17.4-2ubuntu3.2"  # Ubuntu USN-9867-1 (26.04)
    for package in ("passwd", "login.defs"):
        guard = f"""dpkg --compare-versions "$(dpkg-query -W -f='${{Version}}' {package})" ge {floor}"""
        assert base.index("apt-get upgrade -y") < base.index(guard) < base.index("rm -rf /var/lib/apt/lists/*")


def test_pull_request_image_reports_unfixed_findings_without_changing_the_gate():
    """Every relevant image platform is scanned locally without publishing."""
    workflow = (ROOT / ".github" / "workflows" / "trivy.yml").read_text(encoding="utf-8")
    published, pr = workflow.split("\n  pull-request:")
    matrix, pr_steps = pr.split("\n    steps:", 1)
    expected = {
        ("standard", "Dockerfile", "linux/amd64", "x86_64"),
        ("standard arm64", "Dockerfile", "linux/arm64", "aarch64"),
        ("standard armv7", "Dockerfile", "linux/arm/v7", "armv7l"),
        ("browser", "Dockerfile.browser", "linux/amd64", "x86_64"),
        ("browser arm64", "Dockerfile.browser", "linux/arm64", "aarch64"),
    }
    rows = re.findall(
        r"^          - label: ([^\n]+)\n"
        r"            file: ([^\n]+)\n"
        r"            scope: [^\n]+\n"
        r"            platform: ([^\n]+)\n"
        r"            machine: ([^\n]+)$",
        matrix,
        re.M,
    )
    assert len(rows) == matrix.count("          - ") == len(expected)
    assert set(rows) == expected
    assert "if: github.event_name == 'pull_request'" in matrix
    assert "fail-fast: false" in matrix
    assert re.search(r"^permissions:\n  contents: read\n\n", published, re.M)
    assert not re.search(r"^    permissions:", pr, re.M)
    assert re.search(r"^  TRIVY_IMAGE: ghcr.io/aquasecurity/trivy@sha256:[a-f0-9]{64}$", published, re.M)

    build = pr_steps.split("      - name: Build and load the requested platform", 1)[1].split(
        "\n      - name:", 1
    )[0]
    assert "platforms: ${{ matrix.platform }}" in build
    assert "load: true" in build and "push: false" in build
    assert "tags: romarr:scan" in build
    assert not re.search(r"^\s*(cache-to|outputs):", build, re.M)
    assert not any(step in pr_steps for step in (
        "upload-sarif", "docker/login-action", "actions/upload-artifact", "continue-on-error", "cosign sign",
    ))
    assert "cosign verify" in pr_steps
    assert "node --version" in pr_steps and "sqlite3.sqlite_version" in pr_steps
    assert "dpkg-query -W libsqlite3-0" in pr_steps
    assert "docker image save" in pr_steps and "--input /input/image.tar" in pr_steps
    assert "--network none" in pr_steps and "/var/run/docker.sock" not in pr_steps
    report, gate = pr_steps.split('echo "--- gate:')
    assert "--severity HIGH,CRITICAL --format table --exit-code 0" in report
    assert "--ignore-unfixed" not in report and "GITHUB_STEP_SUMMARY" in report
    assert "--severity CRITICAL --ignore-unfixed" in gate and "--exit-code 1" in gate
    assert published.count("upload-sarif@") == 1
    assert "category: trivy-image-${{ matrix.name }}" in published
    assert set(re.findall(r"^          - name: (.+)$", published, re.M)) == {"standard", "browser"}
    assert "--severity HIGH,CRITICAL --ignore-unfixed" in published



def _workflow(name):
    """Return one workflow file's text."""
    return (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")


def _job(workflow, job):
    """Return the text of one top-level job of a workflow (up to the next job)."""
    body = workflow.split(f"\n  {job}:\n", 1)[1]
    return re.split(r"\n  [A-Za-z0-9_-]+:\n", body, maxsplit=1)[0]


def test_trivy_pull_request_scan_matches_the_published_build_inputs():
    """A lock-only change is scanned, with the package refresh stamp docker.yml uses."""
    trivy = _workflow("trivy.yml")
    paths = trivy.split("  pull_request:\n    paths:\n", 1)[1].split("\n  workflow_dispatch:", 1)[0]
    listed = re.findall(r'^      - "([^"]+)"$', paths, re.M)
    for pattern in ("Dockerfile*", "docker/**", "locks/**", "requirements*.txt"):
        assert pattern in listed
    stamp = 'run: echo "day=$(date -u +%Y-%m-%d)" >> "$GITHUB_OUTPUT"'
    docker_image = _job(_workflow("docker.yml"), "image")
    assert f"id: package_refresh\n        {stamp}" in docker_image
    pr = _job(trivy, "pull-request")
    assert f"id: package_refresh\n        {stamp}" in pr
    build = pr.split("      - name: Build and load the requested platform", 1)[1].split("\n      - name:", 1)[0]
    assert "ROMARR_PACKAGE_REFRESH=${{ steps.package_refresh.outputs.day }}" in build
    assert pr.index("id: package_refresh") < pr.index("Build and load the requested platform")


def test_trivy_post_publish_scan_is_decided_per_image():
    """Each image is scanned by the digest its own docker job published, or skipped."""
    trivy = _workflow("trivy.yml")
    job = _job(trivy, "published")
    head, steps = job.split("\n    steps:\n", 1)
    assert "conclusion == 'success'" not in head
    assert re.search(r"^    permissions:\n      actions: read", head, re.M)
    rows = re.findall(r'^          - name: (\S+)\n            suffix: "([^"]*)"\n            artifact: (\S+)\n            docker_job: (\S+)$',
                      head, re.M)
    assert rows == [("standard", "", "published-standard", "image"),
                    ("browser", "-browser", "published-browser", "image-browser")]
    docker = _workflow("docker.yml")
    for docker_job, image in (("image", "standard"), ("image-browser", "browser")):
        body = _job(docker, docker_job)
        assert not body.startswith("    name:")  # the jobs API reports the job id
        push = body.index("      - name: Build and push\n        id: push\n")
        record = body.index("      - name: Record the published digest for the Trivy scan\n")
        upload = body.index("      - name: Upload the published digest\n")
        # After signing and attestation, so an upload failure cannot skip them.
        assert push < body.index("      - name: Attest build provenance") < record < upload
        assert "DIGEST: ${{ steps.push.outputs.digest }}" in body[record:upload]
        assert f"name: published-{image}-${{{{ github.run_attempt }}}}" in body[upload:]
        gate = "if: always() && steps.push.outcome == 'success' && github.event_name == 'push' && github.ref == 'refs/heads/main'"
        assert body[record:upload].count(gate) == 1 and body[upload:].count(gate) >= 1
    items = steps.split("\n      - ")
    decide = items[0]
    assert "id: published" in decide
    assert "DOCKER_RUN_ATTEMPT: ${{ github.event.workflow_run.run_attempt }}" in decide
    assert 'name="$ARTIFACT-$DOCKER_RUN_ATTEMPT"' in decide
    assert "/actions/runs/$DOCKER_RUN_ID/artifacts?name=$name" in decide
    # A pushed image whose digest upload failed is still scanned (by tag).
    assert "/attempts/$DOCKER_RUN_ATTEMPT/jobs" in decide and '"Build and push"' in decide
    assert decide.index("/attempts/$DOCKER_RUN_ATTEMPT/jobs") > decide.index('if [[ -z "$id" ]]')
    assert 'image=ghcr.io/blizzhacker/romarr@%s' in decide and "^sha256:[0-9a-f]{64}$" in decide
    assert len(items) == 4  # decide, checkout, scan, upload
    for item in items[1:]:
        assert "\n        if: steps.published.outputs.scan == 'true'\n" in item
    assert "IMAGE: ${{ steps.published.outputs.image }}" in items[2]
    caller = _job(_workflow("release-supply-chain.yml"), "scan")
    assert re.search(r"^    permissions:\n      actions: read", caller, re.M)

def test_browser_dependency_locks_only_allow_verified_wheels():
    """Prevent accidental restoration of network resolution or source installs."""
    browser = (ROOT / "Dockerfile.browser").read_text(encoding="utf-8")
    installs = [line for line in browser.splitlines() if " -m pip install " in line]
    assert len(installs) == 3
    assert all("--only-binary :all:" in line and "--require-hashes" in line for line in installs)
    assert 'if [ "$ROMARR_WITH_DISCORD" = "1" ]; then set -- "$@" -r /tmp/browser-discord.txt; fi' in browser
    assert re.search(r"^ADD --checksum=sha256:[a-f0-9]{64} https://codeload\.github\.com/BlizzHacker/rom-hub/tar\.gz/[a-f0-9]{40} ", browser, re.M)
    isolated_build = browser.split("RUN --network=none", 1)[1].split("# The upstream wheel", 1)[0]
    assert "--no-index --no-deps --no-build-isolation" in isolated_build
    assert "--no-index --no-deps --only-binary" in isolated_build
    assert "python -m pip check" in isolated_build

    def read_lock(filename):
        rows = (ROOT / "locks" / filename).read_text(encoding="utf-8").splitlines()
        rows = [row for row in rows if row and not row.startswith("#")]
        pattern = r"([a-z0-9-]+)==([a-z0-9.]+)(?: --hash=sha256:[0-9a-f]{64}){1,2}"
        assert all(re.fullmatch(pattern, row) for row in rows)
        result = dict(row.split()[0].split("==") for row in rows)
        assert len(result) == len(rows)
        return result

    runtime = read_lock("browser-runtime.txt")
    discord = read_lock("browser-discord.txt")
    build = read_lock("browser-build.txt")
    assert runtime["playwright"] == "1.65.3"
    assert {"pyseccomp", "pydantic-core", "python-socketio", "websocket-client"} <= runtime.keys()
    assert "discord-py" in discord and not runtime.keys() & discord.keys()
    assert build.keys() == {"setuptools"} and "setuptools" not in runtime
