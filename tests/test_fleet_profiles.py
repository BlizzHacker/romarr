"""Tests for multi-device fleet and standalone gaming launcher profiles."""

import os
import subprocess

import pytest

from romarr import hub


def test_fleet_profiles_contains_handhelds_and_retro_setups():
    res = hub.fleet_profiles()
    assert "profiles" in res
    profiles = {p["id"]: p for p in res["profiles"]}

    # Verify existing profiles remain intact
    assert "es-de" in profiles
    assert "retropie-arcadepunks" in profiles
    assert "argosy" in profiles
    assert "grout" in profiles
    assert "deckrommsync" in profiles

    # Verify newly added SteamOS, Retro Punks Arcade / Batocera, and Adreno profiles
    assert "steamos-deck" in profiles
    assert "rpi-batocera-arcadepunks" in profiles
    assert "adreno-android-handhelds" in profiles

    steamos = profiles["steamos-deck"]
    assert "SteamOS" in steamos["name"]
    assert steamos["gamelist_format"] == "esde"
    assert steamos["igir_token"] == "{es}"

    adreno = profiles["adreno-android-handhelds"]
    assert "Adreno" in adreno["name"] or "Snapdragon" in adreno["name"]
    assert adreno["igir_token"] == "{romm}"

    rpi_arcade = profiles["rpi-batocera-arcadepunks"]
    assert "Arcade Punks" in rpi_arcade["name"]
    assert rpi_arcade["igir_token"] == "{batocera}"


def test_build_fleet_sync_plan_for_steamos_and_adreno():
    plan_steamos = hub.build_fleet_sync_plan({
        "device_id": "steamos-deck",
        "source_path": "/home/deck/Emulation/roms",
    })
    assert plan_steamos["ok"] is True
    assert plan_steamos["device"]["id"] == "steamos-deck"
    assert "igir" in plan_steamos["igir_command"]

    plan_adreno = hub.build_fleet_sync_plan({
        "device_id": "adreno-android-handhelds",
        "prefer_regions": ["USA", "WORLD"],
    })
    assert plan_adreno["ok"] is True
    assert plan_adreno["device"]["id"] == "adreno-android-handhelds"


def test_fleet_profiles_split_files_vs_app_and_never_delete_by_default():
    res = hub.fleet_profiles()
    assert res["kinds"] == {
        "files": "Copy games onto the device's ROM folder",
        "app": "The device runs an app that connects to your library server",
    }
    by_id = {p["id"]: p for p in res["profiles"]}
    assert {p["kind"] for p in res["profiles"]} == {"files", "app"}
    for pid in ("es-de", "retropie-arcadepunks", "rpi-batocera-arcadepunks", "steamos-deck", "adreno-android-handhelds"):
        assert by_id[pid]["kind"] == "files"
        assert "{platform}" not in by_id[pid]["default_path"]
    for pid in ("argosy", "grout", "deckrommsync", "retroarch-webdav", "console-cfw-feeds"):
        assert by_id[pid]["kind"] == "app"
        assert by_id[pid]["default_path"] == ""

    # Default local plan is non-destructive and strips legacy {platform} suffix
    local_plan = hub.build_fleet_sync_plan({
        "device_id": "retropie-arcadepunks",
        "transport": "local",
        "target_path": "/home/pi/RetroPie/roms/{platform}",
    })
    assert local_plan["ok"] is True
    assert local_plan["kind"] == "files"
    assert local_plan["mirror"] is False
    assert local_plan["warnings"] == []
    assert local_plan["target_path"] == "/home/pi/RetroPie/roms"
    assert local_plan["output_path"] == "/home/pi/RetroPie/roms/{es}"
    assert "clean" not in local_plan["igir_command"].split()
    assert local_plan["preview_command"].startswith("igir test report ")
    assert "copy" not in local_plan["preview_command"].split()

    # Default SSH plan does not pass --delete-after
    ssh_plan = hub.build_fleet_sync_plan({
        "device_id": "rpi-batocera-arcadepunks",
        "transport": "ssh",
    })
    assert "--delete" not in ssh_plan["network_sync_command"]
    assert "root@batocera.local:/userdata/roms/" in ssh_plan["network_sync_command"]

    # Default rclone plan uses rclone copy, not rclone sync
    rclone_plan = hub.build_fleet_sync_plan({
        "device_id": "es-de",
        "transport": "rclone",
        "target_path": "remote:roms",
    })
    assert "&& rclone copy " in rclone_plan["network_sync_command"]

    # Explicit mirror=True enables clean / --delete-after / sync and warns
    mirror_local = hub.build_fleet_sync_plan({
        "device_id": "es-de",
        "transport": "local",
        "mirror": True,
    })
    assert mirror_local["mirror"] is True
    assert "clean" in mirror_local["igir_command"].split()
    assert mirror_local["warnings"]

    mirror_ssh = hub.build_fleet_sync_plan({
        "device_id": "retropie-arcadepunks",
        "transport": "ssh",
        "mirror": True,
    })
    assert "--delete-after" in mirror_ssh["network_sync_command"]
    assert mirror_ssh["warnings"]


def test_app_profiles_return_setup_steps_not_filesystem_commands():
    plan = hub.build_fleet_sync_plan({
        "device_id": "argosy",
        "library_url": "https://romm.example.lan/",
    })
    assert plan["ok"] is True
    assert plan["kind"] == "app"
    assert plan["igir_command"] == ""
    assert plan["network_sync_command"] == ""
    assert any(step == "Add a server and enter your RomM address: https://romm.example.lan."
               for step in plan["setup"])

    bad = hub.build_fleet_sync_plan({"device_id": "nonexistent-device"})
    assert bad["ok"] is False


def test_library_shell_ui_has_no_hardcoded_host_hacks():
    from romarr.ui import page
    html = page()
    assert "romm.moveweight.com" not in html
    assert "192.168.0.94" not in html


def test_library_and_devices_page_is_named_plainly_and_agents_have_their_own_page():
    """AI agents are not a device or a library app: they get their own page,
    and the page that remains says what it is."""
    from romarr.ui import JS, page
    html = page()
    assert "Library &amp; Devices" in html or "Library & Devices" in html
    assert 'data-page="agents"' in html
    assert "RENDER.agents=" in JS
    portal = JS[JS.index("RENDER.portal="):JS.index("RENDER.agents=")]
    assert "data-ptab=\"mcp\"" not in portal
    assert "/api/v1/mcp" not in portal
    assert "go('agents')" in portal          # old saved tab still lands somewhere
    for jargon in ("Library Shell", "Device Fleet", "Load in Shell", "npx igir@latest"):
        assert jargon not in JS, jargon


def test_device_plan_page_offers_copy_and_shows_errors():
    from romarr.ui import JS
    portal = JS[JS.index("RENDER.portal="):JS.index("RENDER.agents=")]
    assert "data-copycmd" in portal
    assert "Could not build the plan" in portal


@pytest.mark.skipif(os.name == "nt", reason="the command runs on the device's POSIX shell, which a Windows runner lacks")
def test_home_relative_device_folders_still_expand_in_the_shell():
    """`~/ROMs` inside single quotes is a folder named "~", not home."""
    import subprocess
    local = hub.build_fleet_sync_plan({"device_id": "es-de", "source_path": "/roms"})
    output_arg = local["igir_command"].split("--output ")[1].split(" ")[0]
    assert output_arg == "~/'ROMs/{es}'"
    expanded = subprocess.run(["bash", "-c", "printf %s " + output_arg],
                              capture_output=True, text=True, check=True).stdout
    assert expanded.startswith("/") and expanded.endswith("/ROMs/{es}")

    remote = hub.build_fleet_sync_plan({"device_id": "steamos-deck", "transport": "ssh"})
    assert "deck@steamdeck.local:Emulation/roms/" in remote["network_sync_command"]
    assert "deck@steamdeck.local:~/" not in remote["network_sync_command"]
    assert "~/.romarr-stage-" in remote["network_sync_command"]


def test_device_plan_clears_output_and_ignores_stale_reply_when_mirror_or_inputs_change():
    import shutil
    import subprocess
    import pytest
    from romarr.ui import JS

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")

    portal_src = JS[JS.index("RENDER.portal="):JS.index("RENDER.agents=")]
    script = r'''
const assert = require('node:assert/strict');
let pageVersion = 1;
let activePage = 'portal';
const window = { _portalTab: 'fleet' };
const location = { origin: 'http://127.0.0.1:7878' };
const RENDER = {};
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const toast = () => {};
const go = () => {};

function makeEl(id, tagName, attrs = {}) {
  return {
    id, tagName, type: attrs.type || '', value: attrs.value || '',
    checked: Boolean(attrs.checked), innerHTML: '', dataset: {},
    onchange: null, oninput: null, onclick: null,
  };
}
let els = {};
const pageEl = {
  _html: '',
  get innerHTML() { return this._html; },
  set innerHTML(v) {
    this._html = v;
    els = {
      '#page': pageEl,
      '#fl-dev': makeEl('fl-dev', 'SELECT', { value: 'es-de' }),
      '#fl-trans': makeEl('fl-trans', 'SELECT', { value: 'local' }),
      '#fl-path': makeEl('fl-path', 'INPUT', { value: '~/ROMs' }),
      '#fl-host': makeEl('fl-host', 'INPUT', { value: 'user@device.local' }),
      '#fl-src': makeEl('fl-src', 'INPUT', { value: '/roms' }),
      '#fl-reg': makeEl('fl-reg', 'INPUT', { value: 'USA,WORLD,EUR,JPN' }),
      '#fl-1g1r': makeEl('fl-1g1r', 'INPUT', { type: 'checkbox', checked: true }),
      '#fl-mirror': makeEl('fl-mirror', 'INPUT', { type: 'checkbox', checked: false }),
      '#fl-plan': makeEl('fl-plan', 'BUTTON'),
      '#fl-out': makeEl('fl-out', 'DIV'),
    };
  },
};
const $ = (sel) => sel === '#page' ? pageEl : (els[sel] || null);
const document = { querySelectorAll: () => [] };
const j = async (url) => {
  if (url === '/api/v1/library') return { items: [] };
  if (url === '/api/v1/hub/fleet') return {
    profiles: [{ id: 'es-de', name: 'ES-DE', kind: 'files', category: 'Frontend',
                 protocol: 'Igir', igir_token: '{es}', default_path: '~/ROMs',
                 default_ssh_host: 'user@device.local', description: 'ES-DE' }],
    kinds: {}, igir: { available: true },
  };
  return { library_path: '/roms' };
};

let pendingResolvers = [];
const fetch = (url, opts) => new Promise((resolve) => {
  pendingResolvers.push({ body: JSON.parse(opts.body), resolve });
});

''' + portal_src + r'''
(async () => {
  await RENDER.portal();
  // Flush initial automatic runPlan fetch.
  assert.equal(pendingResolvers.length, 1);
  pendingResolvers.shift().resolve({
    json: async () => ({
      ok: true, kind: 'files', output_path: '~/ROMs/{es}', warnings: [],
      steps: [{ title: 'Sync', command: 'igir copy --input /roms --output ~/\'ROMs/{es}\'' }],
    }),
  });
  await new Promise(r => setImmediate(r));
  assert(els['#fl-out'].innerHTML.includes('igir copy'));

  // Scenario 1: Unchecking Mirror while a mirror=True response is still in flight drops it.
  els['#fl-mirror'].checked = true;
  els['#fl-mirror'].onchange();
  assert.equal(els['#fl-out'].innerHTML, '');
  els['#fl-plan'].onclick();
  assert.equal(pendingResolvers.length, 1);
  assert.equal(pendingResolvers[0].body.mirror, true);

  els['#fl-mirror'].checked = false;
  els['#fl-mirror'].onchange();
  assert.equal(els['#fl-out'].innerHTML, '');

  pendingResolvers.shift().resolve({
    json: async () => ({
      ok: true, kind: 'files', output_path: '~/ROMs/{es}',
      warnings: ['Mirror mode deletes extra files'],
      steps: [{ title: 'Mirror', command: 'igir copy clean --input /roms' }],
    }),
  });
  await new Promise(r => setImmediate(r));
  assert.equal(els['#fl-out'].innerHTML, '');
  assert(!els['#fl-out'].innerHTML.includes('igir copy clean'));

  // Scenario 2: Rebuilding renders safe plan, then toggling Mirror or editing path clears it.
  els['#fl-plan'].onclick();
  assert.equal(pendingResolvers[0].body.mirror, false);
  pendingResolvers.shift().resolve({
    json: async () => ({
      ok: true, kind: 'files', output_path: '~/ROMs/{es}', warnings: [],
      steps: [{ title: 'Mirror', command: 'igir copy clean --input /roms' }],
    }),
  });
  await new Promise(r => setImmediate(r));
  assert(els['#fl-out'].innerHTML.includes('igir copy clean'));

  els['#fl-mirror'].onchange();
  assert.equal(els['#fl-out'].innerHTML, '');

  els['#fl-plan'].onclick();
  pendingResolvers.shift().resolve({
    json: async () => ({
      ok: true, kind: 'files', output_path: '~/Custom/{es}', warnings: [],
      steps: [{ title: 'Copy', command: 'igir copy --output ~/\'Custom/{es}\'' }],
    }),
  });
  await new Promise(r => setImmediate(r));
  assert(els['#fl-out'].innerHTML.includes('Custom'));

  els['#fl-path'].value = '~/Other';
  els['#fl-path'].oninput();
  assert.equal(els['#fl-out'].innerHTML, '');
})().catch((err) => { console.error(err); process.exit(1); });
'''
    result = subprocess.run([node, "-"], input=script, encoding="utf-8", capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr + result.stdout


@pytest.mark.parametrize(("transport", "send_command"), [("ssh", "rsync"), ("rclone", "rclone")])
def test_remote_staging_is_private_unique_and_shared_by_the_plan(transport, send_command):
    spec = {"device_id": "es-de", "transport": transport, "target_path": "remote:roms"}
    first = hub.build_fleet_sync_plan(spec)
    second = hub.build_fleet_sync_plan(spec)
    stage, complete, files, _token = first["output_path"].rsplit("/", 3)
    assert complete == ".complete"
    assert stage.startswith("~/.romarr-stage-es-de-")
    assert files == "files"
    assert first["output_path"] != second["output_path"]
    assert first["igir_command"].startswith(f"(mkdir -m 700 -- {stage}.claim || exit 1; ")
    assert f"mkdir -m 700 -- {stage} && " in first["igir_command"]
    assert first["igir_command"].endswith(f'&& mv -- "$report_dir" {stage}/.complete))')
    assert f"mktemp -d {stage}/.report-XXXXXX" in first["igir_command"]
    assert '--report-output "$report_dir/finished.csv"' in first["igir_command"]
    assert 'test -s "$report_dir/finished.csv"' in first["igir_command"]
    assert '--debug-log "$report_dir/copy.log"' in first["igir_command"]
    assert '--output "$report_dir/files"/' in first["igir_command"]
    assert 'test -s "$report_dir/copy.log"' in first["igir_command"]
    assert stage[2:] in first["preview_command"]
    assert "mkdir" not in first["preview_command"]

    resume = next(step["command"] for step in first["steps"] if step["title"].startswith("Resume"))
    assert f"test ! -e {stage}/.complete && test ! -L {stage}/.complete && (report_dir=" in resume
    assert f"mkdir -m 700 -- {stage} && " not in resume

    transfer = first["network_sync_command"]
    assert f"test -d {stage}/.complete" in transfer
    assert f"test ! -L {stage}/.complete/files" in transfer
    assert f"&& {send_command} " in transfer
    assert f"{stage}/.complete/files/" in transfer
    assert transfer.startswith(f"(mkdir -m 700 -- {stage}.claim || exit 1; ")
    assert "&& retired=1 && " in transfer
    assert transfer.endswith(f"&& rm -r -- {stage})")

    dry_run = hub.build_fleet_sync_plan({**spec, "dry_run": True})
    assert dry_run["network_sync_command"] == ""
    assert all("mkdir" not in step.get("command", "") for step in dry_run["steps"])


@pytest.mark.skipif(os.name != "posix", reason="Fleet transfer commands require a POSIX shell")
@pytest.mark.parametrize("transport", ["ssh", "rclone"])
def test_remote_staging_requires_fresh_copy_completion(tmp_path, monkeypatch, transport):
    """Interrupted or failed copies cannot authorize mirror transfer or discard staging."""
    # Execute the actual generated commands against fake tools. Igir can exit
    # zero on SIGINT without writing its report, or with a report and logged errors.
    home = tmp_path / "home"
    home.mkdir()
    tools = tmp_path / "bin"
    tools.mkdir()
    igir = tools / "igir"
    igir.write_text(
        '#!/bin/sh\n'
        'while [ "$#" -gt 0 ]; do\n'
        '  case "$1" in\n'
        '    --report-output) shift; report="$1";;\n'
        '    --debug-log) shift; log="$1";;\n'
        '    --output) shift; output="$1";;\n'
        '  esac\n'
        '  shift\n'
        'done\n'
        'test -n "$report" && test -n "$log" && test -n "$output" || exit 99\n'
        'mkdir -p "$output" || exit 1\n'
        'case "$COPY_MODE" in\n'
        '  interrupted) printf partial > "$output/game.rom.abandoned"; exit 0;;\n'
        '  failed) exit 1;;\n'
        'esac\n'
        'printf "FOUND\\n" > "$report"\n'
        'case "$COPY_MODE" in\n'
        '  write_error) printf "[12:00:00.000] ERROR: failed to copy file\\n" > "$log";;\n'
        '  check_error) printf "[12:00:00.000] ERROR: written file CRC mismatch\\n" > "$log";;\n'
        '  no_log) :;;\n'
        '  empty_log) : > "$log";;\n'
        '  wrong_log) printf "unknown format\\n" > "$log";;\n'
        '  complete) printf valid > "$output/game.rom"; printf "[12:00:00.000] TRACE: verified\\n" > "$log";;\n'
        'esac\n'
    )
    igir.chmod(0o700)
    for tool in ("rsync", "rclone"):
        sender = tools / tool
        sender.write_text(
            '#!/bin/sh\n'
            'for arg; do\n'
            '  case "$arg" in\n'
            '    */.complete/files/) source="$arg";;\n'
            '  esac\n'
            'done\n'
            'test -n "$source" && test -d "$source" || exit 98\n'
            'test -n "$(find "$source" -name game.rom -print)" || exit 98\n'
            'test -z "$(find "$source" -name "*.abandoned" -print)" || exit 98\n'
            'test "$COPY_MODE" != send_failed || exit 1\n'
            ': > "$HOME/sent"\n'
        )
        sender.chmod(0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ["PATH"])
    plan = hub.build_fleet_sync_plan(
        {"device_id": "es-de", "transport": transport, "mirror": True}
    )
    stage = home / plan["output_path"].rsplit("/", 3)[0][2:]
    resume = next(step["command"] for step in plan["steps"] if step["title"].startswith("Resume"))
    claim = stage.with_name(stage.name + ".claim")

    def run(command, mode):
        monkeypatch.setenv("COPY_MODE", mode)
        return subprocess.run(["sh", "-c", command], cwd=home, timeout=15).returncode

    assert run(plan["igir_command"], "interrupted") != 0
    assert stage.is_dir()
    assert not (stage / ".complete").exists()
    assert run(plan["network_sync_command"], "interrupted") != 0
    assert not (home / "sent").exists()

    # An abandoned report from an earlier attempt must never authorize Resume.
    old_report = next(stage.glob(".report-*")) / "finished.csv"
    old_report.write_text("stale")
    old_report.with_name("copy.log").write_text("[12:00:00.000] TRACE: stale\n")
    assert run(resume, "interrupted") != 0
    assert run(resume, "failed") != 0
    for mode in ("write_error", "check_error", "no_log", "empty_log", "wrong_log"):
        assert run(resume, mode) != 0
        assert stage.is_dir()
        assert not (stage / ".complete").exists()
        assert run(plan["network_sync_command"], mode) != 0
        assert not (home / "sent").exists()

    other = hub.build_fleet_sync_plan(
        {"device_id": "es-de", "transport": transport, "mirror": True}
    )
    other_stage = home / other["output_path"].rsplit("/", 3)[0][2:]
    assert run(other["igir_command"], "write_error") != 0
    assert other_stage.is_dir()
    assert not (other_stage / ".complete").exists()
    assert run(other["network_sync_command"], "write_error") != 0
    assert not (home / "sent").exists()
    discard = next(step["command"] for step in other["steps"] if "discard" in step["title"])
    other_claim = other_stage.with_name(other_stage.name + ".claim")
    other_claim.mkdir(mode=0o700)
    assert run(discard, "complete") != 0
    assert other_stage.is_dir()
    other_claim.rmdir()
    assert run(discard, "complete") == 0
    assert not other_stage.exists()
    assert other_claim.is_dir()
    assert run(other["igir_command"], "complete") != 0

    assert run(resume, "complete") == 0
    assert (stage / ".complete").is_dir()
    assert list((stage / ".complete/files").rglob("game.rom"))
    assert not list((stage / ".complete/files").rglob("*.abandoned"))
    assert list(stage.glob(".report-*/files/*/game.rom.abandoned"))
    # An occupied claim rejects every overlapping command without sending.
    claim.mkdir(mode=0o700)
    assert run(plan["network_sync_command"], "complete") != 0
    assert run(resume, "complete") != 0
    assert run(plan["igir_command"], "complete") != 0
    assert not (home / "sent").exists()
    claim.rmdir()
    assert run(plan["network_sync_command"], "send_failed") != 0
    assert not claim.exists()
    assert (stage / ".complete").is_dir()
    assert run(plan["network_sync_command"], "complete") == 0
    assert (home / "sent").exists()
    assert not stage.exists()
    assert claim.is_dir()
    # Old commands cannot recreate or send the retired plan.
    (home / "sent").unlink()
    assert run(plan["igir_command"], "complete") != 0
    assert run(plan["network_sync_command"], "complete") != 0
    assert not (home / "sent").exists()

    # Simulate cleanup that deletes a game and then fails. The claim is
    # retained before cleanup begins, so no depleted mirror can be retried.
    partial = hub.build_fleet_sync_plan(
        {"device_id": "es-de", "transport": transport, "mirror": True}
    )
    partial_stage = home / partial["output_path"].rsplit("/", 3)[0][2:]
    partial_claim = partial_stage.with_name(partial_stage.name + ".claim")
    assert run(partial["igir_command"], "complete") == 0
    cleaner = tools / "rm"
    cleaner.write_text(
        '#!/bin/sh\n'
        'shift; shift\n'
        'find "$1/.complete/files" -name game.rom -type f -delete\n'
        'exit 1\n'
    )
    cleaner.chmod(0o700)
    assert run(partial["network_sync_command"], "complete") != 0
    assert partial_claim.is_dir()
    assert (partial_stage / ".complete/files").is_dir()
    assert not list((partial_stage / ".complete/files").rglob("game.rom"))
    (home / "sent").unlink()
    assert run(partial["network_sync_command"], "complete") != 0
    assert run(partial["igir_command"], "complete") != 0
    assert not (home / "sent").exists()

    # End the injected cleanup failure before testing normal transfers.
    cleaner.unlink()

    # A replacement snapshot for the same endpoint (even another profile or
    # non-mirror copy) must invalidate the old completed mirror, not just its own claim.
    older = hub.build_fleet_sync_plan(
        {"device_id": "es-de", "transport": transport, "target_path": "remote:shared",
         "ssh_host": "user@device.local", "mirror": True}
    )
    newer = hub.build_fleet_sync_plan(
        {"device_id": "steamos-deck", "transport": transport, "target_path": "remote:shared",
         "ssh_host": "user@device.local"}
    )
    independent = hub.build_fleet_sync_plan(
        {"device_id": "es-de", "transport": transport, "target_path": "remote:other"}
    )
    assert run(older["igir_command"], "complete") == 0
    assert run(older["network_sync_command"], "send_failed") != 0
    existing = set(home.glob(".romarr-destination-*"))
    active = next(p for p in existing if (p / "current").read_text().strip()
                  == older["output_path"].rsplit("/", 3)[0].rsplit("-", 1)[1])
    prior_authority = (active / "current").read_bytes()
    assert run(newer["igir_command"], "write_error") != 0
    assert set(home.glob(".romarr-destination-*")) == existing
    assert (active / "current").read_bytes() == prior_authority
    assert run(older["network_sync_command"], "send_failed") != 0
    # Occupied destination lock rejects another plan without running the sender.
    (active / "lock").mkdir(mode=0o700)
    new_resume = next(step["command"] for step in newer["steps"] if step["title"].startswith("Resume"))
    assert run(new_resume, "complete") != 0
    assert run(older["network_sync_command"], "complete") != 0
    assert not (home / "sent").exists()
    (active / "lock").rmdir()
    assert run(independent["igir_command"], "complete") == 0
    assert run(new_resume, "complete") == 0
    assert run(older["network_sync_command"], "complete") != 0
    assert not (home / "sent").exists()
    assert run(newer["network_sync_command"], "complete") == 0
    (home / "sent").unlink()
    assert run(older["network_sync_command"], "complete") != 0
    assert not (home / "sent").exists()
    assert run(independent["network_sync_command"], "complete") == 0
