"""Handheld Sync: the built-in plugin that ties the handheld modules together.

It owns the plugin's state under ``<data dir>/handheld``:

* ``mappings/`` and ``protected-dirs.txt`` -- the editable OS folder tables
  (``handheld_profiles.MappingStore``);
* ``presets/<kind>/<name>.json`` -- saved projection and deploy presets, in
  four kinds: ``project-rom``, ``project-bios``, ``deploy-rom``,
  ``deploy-bios``;
* ``secrets.json`` (0600) -- obscured SFTP passwords and an optional RomM API
  token, never returned by any route.

Every operation that talks to RomM, reads the library at length or runs
rclone is a *job*. One job runs at a time, so two applies can never race on
the same folder; a second request gets 409 with the running job's name. A
job can be cancelled (checked between files) or, if something hung, reset.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
import threading
import time
from pathlib import Path

from . import builtin_plugins, romm_curation
from .handheld_deploy import (EXCLUDE_TEMPLATES, DeployError, SecretStore, obscure,
                              rclone_binary, rclone_version)
from .handheld_deploy import run as deploy_run
from .handheld_deploy import test as deploy_test
from .handheld_profiles import ALWAYS_PROTECTED, PROFILES, MappingStore, is_protected, safe_folder
from .handheld_projection import (BIOS_MANIFEST, ROM_MANIFEST, Cancelled, ManifestError,
                                  apply_bios, apply_roms, arcade_sources, protected_path,
                                  homonyms, owned_temp_files, plan_bios, plan_roms,
                                  read_manifest, select_roms, target_folder)
from .handheld_romm import MIN_VERSION, RommApi, RommError, from_service, version_tuple

SLUG = "handheld-sync"
SETTINGS_KEY = "handheld_sync"
KINDS = ("project-rom", "project-bios", "deploy-rom", "deploy-bios")
_PRESET = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._()\-]{0,63}$")
CATALOGUE_SECONDS = 180
HISTORY = 20


def _failure_message(result: dict) -> str:
    """One line on why a push or SFTP test did not work."""
    for step in result.get("steps") or []:
        if not step.get("ok"):
            return f"SFTP {step.get('step')} failed: {step.get('detail') or 'no detail'}"
    if result.get("warning"):
        return str(result["warning"])
    errors = result.get("errors") or []
    if errors:
        return str(errors[0])
    return f"rclone exited with code {result.get('exit_code')}"


def hardlinks_work(folder: Path) -> bool:
    """Whether ``folder``'s file system can hardlink, tried with a throwaway file.

    Same-device alone is not enough: an exFAT or FAT32 drive is one device and
    still has no hardlinks. Anything unexpected counts as "no", which only
    turns the health line into a warning; the projection itself copies.
    """
    probe = folder / f".romarr-hardlink-probe-{os.getpid()}"
    twin = probe.with_name(probe.name + "-twin")
    try:
        probe.write_bytes(b"")
        os.link(probe, twin)
        return True
    except OSError:
        return False
    finally:
        for path in (twin, probe):
            try:
                path.unlink()
            except OSError:
                pass

class Busy(Exception):
    """Another Handheld Sync job is running."""


class SyncError(ValueError):
    """An operator-fixable problem (bad preset, missing setting)."""


class HandheldSync:
    """State and jobs for one ROMarr."""

    def __init__(self, service):
        self.service = service
        store = getattr(service, "store", None)
        data = Path(getattr(store, "path", "/opt/romarr/romarr.json")).parent
        self.root = data / "handheld"
        self.mappings = MappingStore(self.root)
        self.secrets = SecretStore(self.root / "secrets.json")
        self._job_lock = threading.Lock()
        self._settings_lock = threading.Lock()
        self._workers: set[threading.Thread] = set()
        self._job: dict | None = None
        #: One cancel event per job, so a job that was reset can never pick up
        #: a later job's event and run on after it was told to stop.
        self._events: dict[str, threading.Event] = {}
        self._history: list[dict] = []
        self._catalogue: tuple[float, dict] | None = None
        #: Bumped whenever the RomM catalogue may have changed; a read that
        #: started before a bump is not cached.
        self._catalogue_gen = 0

    # -- settings --------------------------------------------------------------

    @property
    def settings(self) -> dict:
        store = getattr(self.service, "store", None)
        raw = (store.settings.get(SETTINGS_KEY) if store is not None else None) or {}
        return dict(raw) if isinstance(raw, dict) else {}

    def enabled(self) -> bool:
        store = getattr(self.service, "store", None)
        return builtin_plugins.enabled(store.settings if store is not None else {}, SLUG)

    def library_root(self) -> Path:
        return Path(getattr(self.service, "library", "/mnt/roms"))

    def projections_root(self) -> Path | None:
        value = str(self.settings.get("projections_root") or "").strip()
        return Path(value) if value else None

    def suggested_root(self) -> str:
        return str(self.library_root().parent / "Projections")

    def public_settings(self) -> dict:
        s = self.settings
        return {"projections_root": s.get("projections_root") or "",
                "suggested_projections_root": self.suggested_root(),
                "romm_url": s.get("romm_url") or "",
                "romm_token_set": self.secrets.has("romm:api_token"),
                "secrets_problem": self.secrets.problem(),
                "library_root": str(self.library_root())}

    def save_settings(self, body: dict) -> dict:
        """Validate, then save; a failed write is reported and nothing changes.

        The RomM token lives in the secret store and the rest in ROMarr's
        state file. The token is written first; if the state file then cannot
        be written, the token goes back to what it was, so the two never
        disagree and the page never says Saved for something that was not.
        """
        current = self.settings
        if "projections_root" in body:
            value = str(body.get("projections_root") or "").strip()
            if value and not Path(value).is_absolute():
                raise SyncError("The projections folder must be an absolute path")
            current["projections_root"] = value
        if "romm_url" in body:
            value = str(body.get("romm_url") or "").strip().rstrip("/")
            if value and not re.match(r"^https?://[^\s/]+", value):
                raise SyncError("The RomM address must start with http:// or https://")
            current["romm_url"] = value
        token = None
        if "romm_api_token" in body:
            token = str(body.get("romm_api_token") or "").strip()
            if "\n" in token or "\r" in token:
                raise SyncError("The RomM API token must be one line")
        store = self.service.store
        with self._settings_lock:
            old_token = self.secrets.get("romm:api_token") if token is not None else None
            if token is not None:
                self.secrets.set("romm:api_token", token or None)
            with store._lock:
                before = store.settings.get(SETTINGS_KEY)
                store.settings[SETTINGS_KEY] = current
            try:
                store.save(raise_on_error=True)
            except OSError as err:
                with store._lock:
                    if before is None:
                        store.settings.pop(SETTINGS_KEY, None)
                    else:
                        store.settings[SETTINGS_KEY] = before
                if token is not None:
                    self.secrets.set("romm:api_token", old_token or None)
                raise OSError(err.errno, f"The settings could not be saved: "
                                         f"{err.strerror or err}") from None
        if "romm_url" in body or token is not None:
            self._forget_catalogue()
        return self.public_settings()

    def romm(self) -> RommApi:
        settings = dict(self.settings)
        if settings.get("romm_url"):
            settings["romm_api_token"] = self.secrets.get("romm:api_token")
        return from_service(self.service, settings)

    # -- presets ---------------------------------------------------------------

    def _preset_dir(self, kind: str) -> Path:
        if kind not in KINDS:
            raise SyncError(f"kind must be one of {', '.join(KINDS)}")
        return self.root / "presets" / kind

    @staticmethod
    def _check_name(name: str) -> str:
        name = str(name or "").strip()
        if not _PRESET.match(name):
            raise SyncError("Name a preset with letters, digits, spaces, dots, dashes or brackets")
        return name

    @property
    def _preset_files(self):
        """The presets in the database (a `FolderShelf`), or None when they are files."""
        return getattr(self.service, "preset_files", None)

    def _read_presets(self, kind: str) -> list:
        """Every preset of a kind that can be read, by file name."""
        folder = self._preset_dir(kind)
        if self._preset_files is not None:
            found = {f"{name}.json": data for name, data in self._preset_files.all().items()
                     if name.startswith(f"{kind}/")}
            return [found[name] for name in sorted(found)]
        items = []
        for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
            try:
                items.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return items

    def _has_preset(self, kind: str, name: str) -> bool:
        path = self._preset_dir(kind) / f"{name}.json"
        if self._preset_files is not None:
            return self._preset_files.get(f"{kind}/{name}") is not None
        return path.exists()

    def _write_preset(self, kind: str, name: str, data: dict) -> None:
        folder = self._preset_dir(kind)
        if self._preset_files is not None:
            self._preset_files.put(f"{kind}/{name}", data)
            return
        folder.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=folder, prefix=".preset-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(data, indent=2, sort_keys=True))
            os.replace(tmp_name, folder / f"{name}.json")
        except OSError:
            Path(tmp_name).unlink(missing_ok=True)
            raise

    def _drop_preset(self, kind: str, name: str) -> None:
        path = self._preset_dir(kind) / f"{name}.json"
        if self._preset_files is not None:
            self._preset_files.remove(f"{kind}/{name}")
        else:
            path.unlink(missing_ok=True)

    def presets(self, kind: str | None = None) -> dict:
        out = {}
        for k in ([kind] if kind else KINDS):
            items = []
            for data in self._read_presets(k):
                if isinstance(data, dict):
                    if k.startswith("deploy-"):
                        data["password_set"] = self.secrets.has(f"{k}:{data.get('name')}")
                    items.append(data)
            out[k] = items
        return out

    def preset(self, kind: str, name: str) -> dict:
        path = self._preset_dir(kind) / f"{self._check_name(name)}.json"
        try:
            if self._preset_files is not None:
                data = self._preset_files.get(f"{kind}/{path.stem}")
                if data is None:
                    raise FileNotFoundError(name)
            else:
                data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise SyncError(f"No {kind} preset called {name!r}") from None
        except (OSError, ValueError) as exc:
            raise SyncError(f"The {kind} preset {name!r} cannot be read") from exc
        return data if isinstance(data, dict) else {}

    def _validate(self, kind: str, data: dict) -> dict:
        data = {k: v for k, v in data.items() if k not in ("password", "password_set")}
        data["name"] = self._check_name(data.get("name"))
        if kind.startswith("project-"):
            target = str(data.get("target") or data["name"]).strip()
            if not safe_folder(target) or "/" in target:
                raise SyncError("The projection folder must be one plain folder name")
            data["target"] = target
            mapping = str(data.get("mapping") or "")
            prefix = "roms-" if kind == "project-rom" else "bios-"
            if not mapping.startswith(prefix) or mapping not in self.mappings.names():
                raise SyncError(f"Pick a {prefix[:-1].upper()} mapping table")
            platforms = data.get("platforms") or {}
            if platforms.get("mode", "all") not in ("all", "include", "exclude"):
                raise SyncError("Platforms mode must be all, include or exclude")
            disc_dir = str(data.get("disc_dir") or "").strip()
            if disc_dir and (not safe_folder(disc_dir) or any(
                    is_protected(part, ALWAYS_PROTECTED) for part in disc_dir.split("/"))):
                raise SyncError("The disc folder must be a plain folder that is not a "
                                "protected one such as saves or media")
        else:
            source = str(data.get("source") or "").strip()
            if not source or "/" in source or not safe_folder(source):
                raise SyncError("Pick the projection folder to push")
            data["source"] = source
            endpoints = data.get("endpoints") or {}
            if not isinstance(endpoints, dict) or not any(
                    (endpoints.get(k) or {}).get("host") for k in ("lan", "wan")):
                raise SyncError("Give the handheld's LAN or WAN address")
            from .handheld_deploy import endpoint, host_keys, max_delete, remote_path
            data["known_hosts"] = str(data.get("known_hosts") or "").strip()[:20000]
            for which in ("lan", "wan"):
                if (endpoints.get(which) or {}).get("host"):
                    # The server key is checked before any password is sent.
                    host_keys(data, endpoint(data, which))
            remote_path(data)
            if kind == "deploy-rom":
                data["max_delete"] = max_delete(data)
            unknown = set(data.get("templates") or []) - set(EXCLUDE_TEMPLATES)
            if unknown:
                raise SyncError("Unknown exclude template: " + ", ".join(sorted(unknown)))
        return data

    @staticmethod
    def _obscured(password: str) -> str | None:
        """The stored form of a new SSH password; checked before anything changes."""
        if not password:
            return None
        if "\n" in password or "\r" in password:
            # rclone obscure reads one line, so the rest would be lost silently.
            raise SyncError("The SSH password cannot contain a line break")
        return obscure(password)

    def save_preset(self, body: dict) -> dict:
        kind = str(body.get("kind") or "")
        data = self._validate(kind, dict(body.get("preset") or {}))
        previous = str(body.get("previous_name") or "").strip()
        if previous:
            previous = self._check_name(previous)
        new_secret = False
        obscured = None
        if kind.startswith("deploy-") and "password" in (body.get("preset") or {}):
            new_secret = True
            obscured = self._obscured(str(body["preset"]["password"] or ""))
        renaming = bool(previous) and previous != data["name"]
        if renaming and self._has_preset(kind, data["name"]):
            raise SyncError(f"A preset named {data['name']} already exists; pick another name")
        self._write_preset(kind, data["name"], data)
        # The new password is stored before anything old is removed, so a
        # failed save never leaves the preset with no password at all.
        if new_secret:
            try:
                self.secrets.set(f"{kind}:{data['name']}", obscured)
            except BaseException:
                if renaming:  # the old preset stays as it was, password and all
                    self._drop_preset(kind, data["name"])
                raise
        if renaming:
            if not new_secret:
                self.secrets.rename(f"{kind}:{previous}", f"{kind}:{data['name']}")
            else:
                self.secrets.set(f"{kind}:{previous}", None)
            self._drop_preset(kind, previous)
        return {"ok": True, "kind": kind, "name": data["name"]}

    def delete_preset(self, body: dict) -> dict:
        kind, name = str(body.get("kind") or ""), self._check_name(body.get("name"))
        self._drop_preset(kind, name)
        if kind.startswith("deploy-"):
            self.secrets.set(f"{kind}:{name}", None)
        return {"ok": True}

    def copy_preset(self, body: dict) -> dict:
        """Duplicate a preset, e.g. a ROM deploy into its BIOS twin."""
        kind = str(body.get("kind") or "")
        to_kind = str(body.get("to_kind") or kind)
        if kind.split("-")[0] != to_kind.split("-")[0]:
            raise SyncError("A preset can only be copied between ROM and BIOS of the same step")
        data = dict(self.preset(kind, body.get("name")))
        data["name"] = self._check_name(body.get("new_name") or f"{data['name']} copy")
        if body.get("source"):
            data["source"] = str(body["source"])
        if to_kind == "deploy-bios" and body.get("remote_path"):
            data["remote_path"] = str(body["remote_path"])
        if to_kind.startswith("project-") and kind != to_kind:
            data["mapping"] = data.get("mapping", "").replace(
                "roms-" if to_kind == "project-bios" else "bios-",
                "bios-" if to_kind == "project-bios" else "roms-", 1)
        if self._has_preset(to_kind, data["name"]):
            raise SyncError(f"A {to_kind} preset called {data['name']!r} already exists")
        result = self.save_preset({"kind": to_kind, "preset": data})
        old = self.secrets.get(f"{kind}:{body.get('name')}")
        if old and to_kind.startswith("deploy-"):
            self.secrets.set(f"{to_kind}:{data['name']}", old)
        return result

    def set_password(self, body: dict) -> dict:
        kind, name = str(body.get("kind") or ""), self._check_name(body.get("name"))
        if not kind.startswith("deploy-"):
            raise SyncError("Only deploy presets have a password")
        self.preset(kind, name)
        obscured = self._obscured(str(body.get("password") or ""))
        self.secrets.set(f"{kind}:{name}", obscured)
        return {"ok": True, "password_set": bool(obscured)}

    # -- jobs ------------------------------------------------------------------

    def job(self) -> dict:
        with self._job_lock:
            current = dict(self._job) if self._job else None
            history = [dict(h) for h in self._history]
        return {"job": current, "history": history}

    def _cancel_for(self, job: dict) -> threading.Event:
        """This job's own cancel event."""
        with self._job_lock:
            return self._events.setdefault(job["id"], threading.Event())

    def start(self, name: str, work, *, fail_when_not_ok: bool = False) -> dict:
        """Run ``work(job)`` on a thread; refuse while any job's worker is alive.

        The slot is held until the worker has returned, not just until its job
        is reset, so two jobs never write the same projection at once. With
        ``fail_when_not_ok`` a result of ``{"ok": False}`` (a push or SFTP test
        that did not work) is recorded as failed, keeping its details.
        """
        with self._job_lock:
            if self._job and self._job["state"] == "running":
                raise Busy(f"{self._job['name']} is running")
            self._workers = {w for w in self._workers if w.is_alive()}
            if self._workers:
                raise Busy("an earlier job is still finishing; try again in a moment")
            job = {"id": secrets.token_hex(6), "name": name, "state": "running",
                   "started": time.time(), "progress": None, "message": "", "result": None}
            cancel = threading.Event()
            self._events = {job["id"]: cancel}
            self._job = job

            def runner():
                try:
                    result = work(job)
                    if cancel.is_set():
                        self._finish(job, "cancelled", result=result)
                    elif fail_when_not_ok and isinstance(result, dict) and result.get("ok") is False:
                        self._finish(job, "failed", result=result,
                                     message=_failure_message(result))
                    else:
                        self._finish(job, "done", result=result)
                except Cancelled:
                    self._finish(job, "cancelled")
                except (SyncError, DeployError, RommError, OSError, ValueError) as exc:
                    self._finish(job, "failed", message=str(exc))
                except Exception as exc:  # noqa: BLE001 - a job must always end
                    self._finish(job, "failed", message=f"{exc.__class__.__name__}: {exc}")
                finally:
                    with self._job_lock:
                        self._events.pop(job["id"], None)

            worker = threading.Thread(target=runner, name=f"handheld-{name}", daemon=True)
            self._workers.add(worker)
            try:
                worker.start()
            except RuntimeError:
                self._workers.discard(worker)
                self._job = None
                raise
        return {"ok": True, "job": dict(job)}

    def _finish(self, job: dict, state: str, *, result=None, message: str = "") -> None:
        with self._job_lock:
            if job.get("state") == "reset":
                state = "reset"  # the operator gave up on it; keep saying so
            job.update(state=state, finished=time.time(), result=result,
                       message=message or job.get("message", ""))
            self._history.insert(0, {k: job[k] for k in ("id", "name", "state", "started",
                                                         "finished", "message")})
            del self._history[HISTORY:]

    def _progress(self, job: dict, value, message: str = "") -> None:
        with self._job_lock:
            job["progress"] = value
            if message:
                job["message"] = message

    def cancel(self) -> dict:
        with self._job_lock:
            for event in self._events.values():
                event.set()
        return {"ok": True}

    def reset(self) -> dict:
        """Stop and forget the current job.

        Its worker is told to stop, but the slot stays taken until the worker
        has actually returned: until then a new job is refused as busy.
        """
        with self._job_lock:
            for event in self._events.values():
                event.set()
            if self._job and self._job["state"] == "running":
                self._job.update(state="reset", finished=time.time())
            self._job = None
            finishing = any(w.is_alive() for w in self._workers)
        return {"ok": True, "finishing": finishing}

    def purge(self) -> dict:
        """Remove leftover temp files and history; refused while a job runs.

        The job lock is held for the whole purge so no job can start half way
        through and lose a temp file it is about to move into place.
        """
        removed = 0
        with self._job_lock:
            if self._job and self._job["state"] == "running":
                raise Busy(f"{self._job['name']} is running")
            if any(w.is_alive() for w in self._workers):
                # A job that was reset may still be writing: wait until it exits.
                raise Busy("an earlier job is still finishing")
            root = self.projections_root()
            if root is not None and root.is_dir():
                for tmp in owned_temp_files(root):
                    try:
                        tmp.unlink()
                        removed += 1
                    except OSError:
                        pass
            self._history.clear()
        self._forget_catalogue()
        return {"ok": True, "temp_files_removed": removed}

    # -- RomM catalogue -------------------------------------------------------

    def _forget_catalogue(self) -> None:
        with self._job_lock:
            self._catalogue_gen += 1
            self._catalogue = None

    def catalogue(self, job: dict | None = None, *, fresh: bool = False) -> dict:
        with self._job_lock:
            cached = self._catalogue
            generation = self._catalogue_gen
        if cached and not fresh and time.time() - cached[0] < CATALOGUE_SECONDS:
            return cached[1]
        api = self.romm()
        if not api.configured:
            raise SyncError("Connect RomM first (Settings, or this plugin's RomM address)")
        if job is not None:
            self._progress(job, None, "Reading platforms from RomM")
        platforms = api.platforms()
        if job is not None:
            self._progress(job, None, "Reading ROMs from RomM")
        roms = api.roms(progress=(lambda done, total: self._progress(
            job, [done, total], f"Reading ROMs ({done}/{total})")) if job is not None else None)
        if job is not None:
            self._progress(job, None, "Reading collections from RomM")
        collections = api.collections()
        data = {"platforms": platforms, "roms": roms, "collections": collections}
        with self._job_lock:
            # A change made while this read ran (a new collection, another
            # RomM) wins: this copy is used once but not kept.
            if generation == self._catalogue_gen:
                self._catalogue = (time.time(), data)
        return data

    def _target(self, name: str) -> Path:
        root = self.projections_root()
        if root is None:
            raise SyncError("Set the projections folder first")
        if not safe_folder(name) or "/" in name:
            raise SyncError("Bad projection folder name")
        return root / name

    def _protected(self, preset: dict) -> list[str]:
        return self.mappings.protected_patterns(preset.get("disabled_packs") or ())

    # -- job bodies ------------------------------------------------------------

    def run_rom_projection(self, name: str, *, apply: bool) -> dict:
        preset = self.preset("project-rom", name)

        def work(job):
            cancel = self._cancel_for(job)
            cat = self.catalogue(job)
            self._progress(job, None, "Planning")
            plan = plan_roms(cat["roms"], cat["collections"], library_root=self.library_root(),
                             target=self._target(preset["target"]),
                             mapping=self.mappings.table(preset["mapping"]), preset=preset,
                             protected=self._protected(preset), cancel=cancel)
            report = plan.report()
            if not apply or cancel.is_set():
                return report
            self._progress(job, [0, len(plan.adds) + len(plan.updates)], "Writing hardlinks")
            report["applied"] = apply_roms(plan, cancel=cancel, progress=lambda d, t:
                                           self._progress(job, [d, t], f"Linked {d}/{t}"))
            return report

        return self.start(f"{'Apply' if apply else 'Dry run'} ROM projection {name}", work)

    def run_bios_projection(self, name: str, *, apply: bool) -> dict:
        preset = self.preset("project-bios", name)

        def work(job):
            cancel = self._cancel_for(job)
            api = self.romm()
            if not api.configured:
                raise SyncError("Connect RomM first")
            self._progress(job, None, "Reading firmware from RomM")
            platforms = api.platforms()
            firmware = api.firmware(platforms)
            plan = plan_bios(firmware, target=self._target(preset["target"]),
                             table=self.mappings.table(preset["mapping"]),
                             platforms=preset.get("platforms"))
            report = plan.report()
            if apply and not cancel.is_set():
                report["applied"] = apply_bios(plan, api.firmware_bytes, cancel=cancel,
                                               progress=lambda d, t: self._progress(
                                                   job, [d, t], f"Downloaded {d}/{t}"))
            return report

        return self.start(f"{'Apply' if apply else 'Dry run'} BIOS projection {name}", work)

    def run_deploy(self, kind: str, name: str, *, dry_run: bool, which: str | None = None) -> dict:
        if kind not in ("deploy-rom", "deploy-bios"):
            raise SyncError("kind must be deploy-rom or deploy-bios")
        preset = self.preset(kind, name)
        password = self.secrets.get(f"{kind}:{name}")
        protected = self._protected(preset)
        source = self._target(preset["source"])

        def work(job):
            self._progress(job, None, "Starting rclone")
            return deploy_run(preset, source=source, kind=kind.split("-")[1],
                              protected=protected, password=password, dry_run=dry_run,
                              which=which, cancel=self._cancel_for(job),
                              progress=lambda stats: self._progress(job, stats))

        return self.start(f"{'Dry run' if dry_run else 'Push'} {name}", work,
                          fail_when_not_ok=True)

    def run_test(self, kind: str, name: str, which: str | None = None) -> dict:
        preset = self.preset(kind, name)
        password = self.secrets.get(f"{kind}:{name}")
        return self.start(f"Test SFTP {name}",
                          lambda job: deploy_test(preset, password=password, which=which),
                          fail_when_not_ok=True)

    def run_tool(self, body: dict) -> dict:
        """Lists, set maths, collection builder and list import, as one job each."""
        tool = str(body.get("tool") or "")
        mode = "editorial" if body.get("mode") == "editorial" else "strict"

        def pick(cat, spec):
            if not spec:
                return list(cat["roms"])
            return romm_curation.build(spec, cat["roms"], cat["collections"], mode="strict")

        def work(job):
            cat = self.catalogue(job, fresh=bool(body.get("refresh")))
            if tool == "export":
                chosen = pick(cat, body.get("selection"))
                fmt = "tsv" if body.get("format") == "tsv" else "txt"
                return {"count": len(chosen), "format": fmt,
                        "text": romm_curation.export(chosen, fmt)}
            if tool == "setops":
                a, b = pick(cat, body.get("a")), pick(cat, body.get("b"))
                out = romm_curation.set_op(a, b, str(body.get("op") or ""), mode)
                fmt = "tsv" if body.get("format") == "tsv" else "txt"
                return {"count": len(out), "format": fmt, "text": romm_curation.export(out, fmt)}
            if tool in ("build-preview", "build-create"):
                chosen = romm_curation.build(body.get("expression") or {}, cat["roms"],
                                             cat["collections"], mode=mode,
                                             platforms=body.get("platforms"))
                if tool == "build-preview":
                    return {"count": len(chosen),
                            "sample": [romm_curation.list_line(r) for r in chosen[:100]]}
                return self._create_collection(body, chosen, cat, job)
            if tool in ("import-preview", "import-create"):
                entries, errors = romm_curation.parse_list(str(body.get("text") or "")[:2_000_000])
                matched = romm_curation.match_list(entries, cat["roms"], strict=bool(body.get("strict")))
                summary = {"lines": len(entries), "errors": errors[:200],
                           "found": len(matched["found"]),
                           "not_found": matched["not_found"][:500],
                           "ambiguous": matched["ambiguous"][:200]}
                if tool == "import-preview":
                    return summary
                summary.update(self._create_collection(body, matched["found"], cat, job))
                return summary
            raise SyncError("Unknown tool")

        return self.start(f"Tool: {tool}", work)

    def _create_collection(self, body: dict, roms: list[dict], cat: dict, job: dict) -> dict:
        name = str(body.get("name") or "").strip()
        if not name or len(name) > 200:
            raise SyncError("Give the new collection a name")
        if any(str(c.get("name") or "").strip().lower() == name.lower() for c in cat["collections"]):
            raise SyncError(f"RomM already has a collection called {name!r}")
        if not roms:
            raise SyncError("Nothing matched, so no collection was made")
        api = self.romm()
        self._progress(job, None, "Creating the collection in RomM")
        created = api.create_collection(name, str(body.get("description") or ""))
        # RomM has the collection now, whatever happens next: a retry must see
        # it rather than make a second one.
        self._forget_catalogue()
        cid = int(created["id"])
        try:
            added = api.add_to_collection(cid, [int(r["id"]) for r in roms])
        except (RommError, OSError) as exc:
            raise SyncError(f"RomM made the collection {name!r} (id {cid}) but adding its ROMs "
                            f"failed: {exc}. Add them to that collection in RomM rather than "
                            "making it again.") from exc
        return {"created": {"id": cid, "name": name, "roms": added}}

    def run_audit(self, body: dict) -> dict:
        kind = str(body.get("audit") or "")

        def work(job):
            cat = self.catalogue(job, fresh=bool(body.get("refresh")))
            root = self.library_root() if self.library_root().is_dir() else None
            if kind == "coverage":
                return romm_curation.audit_coverage(
                    cat["roms"], cat["collections"], library_root=root,
                    projected_ids=self._projected_ids(cat))
            if kind == "arcade":
                return romm_curation.audit_arcade(cat["roms"], str(body.get("a") or ""),
                                                  str(body.get("b") or ""), library_root=root)
            if kind == "duplicates":
                return romm_curation.audit_duplicates(cat["roms"])
            if kind == "hygiene":
                return romm_curation.audit_hygiene(cat["roms"], library_root=root)
            if kind == "arcade-sources":
                return {"sources": arcade_sources(cat["roms"]),
                        "homonyms": homonyms(cat["roms"], body.get("sources"))[:500]}
            raise SyncError("audit must be coverage, arcade, duplicates, hygiene or arcade-sources")

        return self.start(f"Audit: {kind}", work)

    def _projected_ids(self, cat: dict) -> set[int] | None:
        presets = self.presets("project-rom")["project-rom"]
        if not presets:
            return None
        ids: set[int] = set()
        for preset in presets:
            try:
                mapping = self.mappings.table(preset["mapping"])
            except (OSError, ValueError, KeyError):
                continue
            protected = self._protected(preset)
            for rom in select_roms(cat["roms"], cat["collections"], preset):
                folder = target_folder(rom, mapping, preset)
                # A protected folder is never written, so it covers nothing.
                if folder and not protected_path(folder + "/x", protected):
                    ids.add(int(rom["id"]))
        return ids

    # -- health ------------------------------------------------------------------

    def health(self) -> dict:
        """Eight checks, each ok / warn / fail with a sentence."""
        checks = []

        def add(name, state, detail):
            checks.append({"check": name, "state": state, "detail": detail})

        api = self.romm()
        if not api.configured:
            add("RomM", "fail", "RomM is not connected")
        else:
            try:
                version = api.version()
                ok = version_tuple(version) >= MIN_VERSION
                add("RomM", "ok" if ok else "fail",
                    f"RomM {version or 'unknown'}" + ("" if ok else " (needs 5.5.2 or newer)"))
            except RommError as exc:
                add("RomM", "fail", str(exc))
        root = self.projections_root()
        library = self.library_root()
        writable = os.access(self.root.parent, os.W_OK) and (
            root is None or (root.exists() and os.access(root, os.W_OK))
            or (not root.exists() and os.access(root.parent, os.W_OK)))
        add("Permissions", "ok" if writable else "fail",
            "ROMarr can write its data and projections folders" if writable
            else "ROMarr cannot write the data or projections folder")
        if root is None:
            add("Hardlinks", "warn", f"Set the projections folder (for example {self.suggested_root()})")
        else:
            probe = root if root.exists() else root.parent
            try:
                same = probe.exists() and library.exists() and probe.stat().st_dev == library.stat().st_dev
            except OSError:
                same = False
            if not same:
                add("Hardlinks", "fail",
                    "The projections folder must be on the same filesystem as the library")
            elif not root.is_dir() or root.is_symlink() or hardlinks_work(root):
                # Probe only inside an existing projections folder, which
                # Handheld Sync owns; never write into its parent.
                add("Hardlinks", "ok", "Projections and library share a filesystem")
            else:
                add("Hardlinks", "warn",
                    "This filesystem has no hardlinks (exFAT, FAT32 or a network share), "
                    "so projections are written as copies and use extra space")
        try:
            tables = self.mappings.list()
            add("Mappings", "ok" if tables else "fail", f"{len(tables)} mapping tables")
        except OSError as exc:
            add("Mappings", "fail", str(exc))
        presets = self.presets()
        bad = []
        names = set(self.mappings.names())
        for kind in ("project-rom", "project-bios"):
            for preset in presets[kind]:
                if preset.get("mapping") not in names:
                    bad.append(f"{preset.get('name')} uses a missing table")
        for kind in ("deploy-rom", "deploy-bios"):
            for preset in presets[kind]:
                if root is not None and not (root / str(preset.get("source"))).is_dir():
                    bad.append(f"{preset.get('name')} pushes a folder not built yet")
        add("Presets", "warn" if bad else "ok", "; ".join(bad[:5]) or
            f"{sum(len(v) for v in presets.values())} presets")
        overridden = [k for p in presets["project-rom"]
                      for k, v in ((p.get("arcade") or {}).get("sources") or {}).items()
                      if v.get("target") and not safe_folder(str(v["target"]))]
        add("Arcade sources", "warn" if overridden else "ok",
            "Unsafe arcade target folders: " + ", ".join(overridden[:5]) if overridden
            else "Arcade routing is valid")
        built, broken = [], []
        if root is not None and root.is_dir():
            for child in sorted(root.iterdir()):
                if child.is_dir() and not child.is_symlink():
                    count, damaged = 0, False
                    for name in (ROM_MANIFEST, BIOS_MANIFEST):
                        try:
                            count += len(read_manifest(child / name).get("files") or {})
                        except ManifestError as exc:
                            broken.append(str(exc))
                            damaged = True
                    if not damaged:
                        built.append(f"{child.name} ({count} files)")
        add("Projections", "fail" if broken else "ok" if built else "warn",
            "; ".join(broken[:3]) if broken else
            ", ".join(built[:8]) or "No projection built yet")
        version = rclone_version()
        add("rclone", "ok" if version else "warn",
            f"rclone {version}" if version else "rclone is not installed, so deploy is off")
        return {"checks": checks, "ok": all(c["state"] != "fail" for c in checks)}

    def status(self) -> dict:
        return {"enabled": self.enabled(), "settings": self.public_settings(),
                "profiles": PROFILES, "templates": {k: list(v) for k, v in EXCLUDE_TEMPLATES.items()},
                "templates_builder": romm_curation.TEMPLATES, "kinds": list(KINDS),
                "rclone": bool(rclone_binary()), **self.job()}

    def projections(self) -> list[dict]:
        root = self.projections_root()
        out = []
        if root is not None and root.is_dir():
            for child in sorted(root.iterdir()):
                if child.is_dir():
                    inv = child.with_name(child.name + ".tsv")
                    out.append({"name": child.name, "inventory": inv.is_file()})
        return out

    def inventory(self, name: str) -> str:
        path = self._target(name)
        inv = path.with_name(path.name + ".tsv")
        if not inv.is_file():
            raise SyncError("That projection has no inventory yet")
        return inv.read_text(encoding="utf-8")


_INSTANCE_LOCK = threading.Lock()


def get(service) -> HandheldSync:
    """The one HandheldSync for a ROMarr service, made on first use."""
    with _INSTANCE_LOCK:
        found = getattr(service, "_handheld_sync", None)
        if found is None:
            found = HandheldSync(service)
            service._handheld_sync = found
        return found
