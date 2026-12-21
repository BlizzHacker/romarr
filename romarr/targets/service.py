"""The "send to" targets as ROMarr's running service sees them.

This is the glue between the registry, the engine and the app: it reads the
library rows and BIOS folders from the service, keeps each target's saved
destination and options in settings (so a backup and a restore carry them),
and runs one send at a time in a background thread that the page polls.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

from .. import builtin_plugins
from ..store import StateWriteUncertain
from . import engine, get, registry
from .base import Context, Target

log = logging.getLogger(__name__)

#: settings key: {slug: {"destination", "device_root", "options", "include"}}.
SETTINGS_KEY = "send_to"
INCLUDE = ("games", "bios", "saves", "settings")


class TargetError(ValueError):
    """A request the targets refuse, with a reason a person can act on."""

    def __init__(self, message: str, code: int = 400):
        super().__init__(message)
        self.code = code


class SendTo:
    """One per ROMarr service; holds the single running send."""

    def __init__(self, service):
        self.service = service
        self._lock = threading.Lock()
        self._job: dict | None = None
        self._cancel = threading.Event()
        self._history: list[dict] = []

    # ------------------------------------------------------------ settings
    @property
    def settings(self) -> dict:
        return self.service.store.settings

    def saved(self, slug: str, settings: dict | None = None) -> dict:
        if settings is None:
            settings = self.service.store.settings_snapshot(SETTINGS_KEY)
        table = settings.get(SETTINGS_KEY)
        entry = table.get(slug) if isinstance(table, dict) else None
        return entry if isinstance(entry, dict) else {}

    def target(self, slug: str, *, must_be_on: bool = True) -> Target:
        target = get(slug)
        if target is None:
            raise TargetError(f"No send-to target called {slug!r}", 404)
        if must_be_on and not builtin_plugins.enabled(self.settings, slug):
            raise TargetError(f"{target.name} is switched off; turn it on first", 404)
        return target

    def catalogue(self) -> dict:
        settings = self.service.store.settings_snapshot(SETTINGS_KEY, builtin_plugins.SETTINGS_KEY)
        out = []
        for slug, target in registry().items():
            item = target.describe()
            item["enabled"] = builtin_plugins.enabled(settings, slug)
            saved = self.saved(slug, settings)
            item["saved"] = {k: saved.get(k) for k in ("destination", "device_root",
                                                        "options", "include") if k in saved}
            out.append(item)
        from .base import KINDS
        return {"targets": out, "kinds": KINDS, "job": self.job()}

    def save(self, body: dict) -> dict:
        target = self.target(_s(body, "slug"))
        for key in ("destination", "device_root"):
            if key in body and not isinstance(body[key], str):
                raise TargetError(f"{key} must be text")
        entry = {
            "destination": _s(body, "destination")[:1024],
            "device_root": _s(body, "device_root")[:512],
            "options": target.clean_options(body.get("options")),
            "include": _include(body, target),
        }
        try:
            self.service.store.save_send_to_settings(target.slug, entry)
        except StateWriteUncertain as err:
            raise TargetError("Send To preferences are visible, but storage could not confirm "
                              "they will survive a restart. Check storage and retry.", 503) from err
        return {"ok": True, "saved": entry}

    # ---------------------------------------------------------------- plan
    def _rows(self, platform: str) -> list[dict]:
        rows = self.service.frontend_rows(platform)
        return [row for row in rows if row.get("path")]

    def _bios_folders(self) -> list[Path]:
        folders = []
        try:
            folder = self.service.bios_folder()
            if folder:
                folders.append(Path(folder))
        except Exception:  # a missing share is "no BIOS", not a failed send
            log.debug("no BIOS share", exc_info=True)
        try:
            from .. import presets
            folders.append(Path(presets.get_directories(self.service.store.path.parent)["bios_dir"]))
        except Exception:
            log.debug("no emulator BIOS folder", exc_info=True)
        return folders

    def _context(self, target: Target, body: dict, destination: str = "") -> Context:
        # A destination typed as ~/... is the server's own folder; expand it as
        # check_destination does, so generated files name the real folder.
        device_root = (_s(body, "device_root") or target.default_root
                       or (os.path.expanduser(destination) if destination else ""))
        return Context(options=target.clean_options(body.get("options")),
                       device_root=device_root, path_style=target.device_path_style(device_root))

    def build(self, body: dict) -> tuple[Target, engine.Plan, Context]:
        target = self.target(_s(body, "slug"))
        ctx = self._context(target, body, _s(body, "destination"))
        include = _include(body, target)
        the_plan = engine.plan(target, self._rows(_s(body, "platform")), ctx,
                               include=include, bios_folders=self._bios_folders(),
                               all_bios=body.get("all_bios") is True)
        return target, the_plan, ctx

    def preview(self, body: dict) -> dict:
        _target, the_plan, _ctx = self.build(body)
        limit = body.get("limit")
        return the_plan.summary(limit if isinstance(limit, int) and 0 <= limit <= 5000 else 200)

    def bundle(self, body: dict) -> tuple[str, bytes]:
        target, the_plan, _ctx = self.build(body)
        try:
            data = engine.bundle(the_plan, with_bios=body.get("with_bios") is not False)
        except engine.Refused as err:
            raise TargetError(str(err)) from err
        return f"romarr-{target.slug}.zip", data

    # ---------------------------------------------------------------- send
    def _forbidden(self) -> list[Path]:
        out = [Path(self.service.store.path.parent)]
        try:
            out.extend(Path(p) for p in self.service._library_roots() if p)
        except Exception as err:
            log.warning("Unable to verify library folders before a device send", exc_info=True)
            raise TargetError("Could not verify the library folders; no files were sent", 503) from err
        return out

    def send(self, body: dict) -> dict:
        target = self.target(_s(body, "slug"))
        try:
            dest = engine.check_destination(_s(body, "destination"), self._forbidden())
        except engine.Refused as err:
            raise TargetError(str(err)) from err
        if not isinstance(body.get("link", False), bool) or not isinstance(
                body.get("overwrite", False), bool):
            raise TargetError("link and overwrite must be true or false")
        with self._lock:
            if self._job and self._job.get("state") == "running":
                raise TargetError("A send is already running; wait for it or stop it", 409)
            self._cancel.clear()
            job = {"state": "running", "target": target.slug, "name": target.name,
                   "destination": str(dest), "started": time.time(), "done": 0,
                   "total": 0, "current": "", "result": None, "error": ""}
            self._job = job
        thread = threading.Thread(target=self._run, args=(job, body, dest),
                                  name=f"send-to-{target.slug}", daemon=True)
        thread.start()
        return {"ok": True, "job": dict(job)}

    def _run(self, job: dict, body: dict, dest: Path) -> None:
        try:
            _target, the_plan, _ctx = self.build(body)
            job["total"] = len(the_plan.ops)
            job["plan"] = {k: v for k, v in the_plan.summary(0).items()
                           if k in ("counts", "bytes", "games", "skipped_total",
                                    "missing_bios", "warnings")}

            def progress(done, total, current):
                job.update(done=done, total=total, current=current)

            result = engine.apply(the_plan, dest, link=body.get("link") is True,
                                  overwrite=body.get("overwrite") is True,
                                  progress=progress, cancelled=self._cancel.is_set)
            job["result"] = result.as_dict()
            job["state"] = "cancelled" if result.cancelled else (
                "finished with errors" if result.errors else "finished")
        except Exception as err:
            log.exception("send to %s failed", job.get("target"))
            job["state"] = "failed"
            job["error"] = str(err)
        finally:
            job["ended"] = time.time()
            job["current"] = ""
            self._history = ([{k: job.get(k) for k in ("target", "name", "state", "started",
                                                        "ended", "destination")}]
                             + self._history)[:20]

    def cancel(self) -> dict:
        self._cancel.set()
        return {"ok": True, "job": self.job()}

    def job(self) -> dict:
        job = dict(self._job) if self._job else None
        return {"current": job, "history": list(self._history)}


def _s(body: dict, key: str) -> str:
    value = body.get(key, "") if isinstance(body, dict) else ""
    return value.strip() if isinstance(value, str) else ""


def _include(body: dict, target: Target) -> list[str]:
    raw = body.get("include")
    if raw is None:
        return [kind for kind in INCLUDE if kind in target.sends and kind != "saves"]
    if not isinstance(raw, list) or any(not isinstance(x, str) for x in raw):
        raise TargetError("include must be a list of games, bios, saves or settings")
    unknown = set(raw) - set(INCLUDE)
    if unknown:
        raise TargetError("include must be a list of games, bios, saves or settings")
    return [kind for kind in INCLUDE if kind in raw and kind in target.sends]


_INSTANCES: dict[int, SendTo] = {}
_INSTANCES_LOCK = threading.Lock()


def for_service(service) -> SendTo:
    with _INSTANCES_LOCK:
        found = _INSTANCES.get(id(service))
        if found is None or found.service is not service:
            found = _INSTANCES[id(service)] = SendTo(service)
        return found
