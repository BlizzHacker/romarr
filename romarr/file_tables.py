"""The tables for the small files ROMarr keeps beside its state.

Each of these is a JSON file without a database, and a table with one:

- `romarr-hashes.json`: the hash of every game file (hashes.py),
- `reconcile-hashes.json`: hashes that save reading a file again
  (reconcile_hashes.py),
- `netplay_invites.json`, and what save sync last agreed on
  (`save-sync/ledger.json`),
- `chat/*.json`, one conversation each, and `handheld/presets/*/*.json`.

This is where their tables are declared and how a file's content becomes rows
and back. moved_files.py says when that happens. It needs nothing but the
standard library, as state_tables.py builds its schema from here.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from .moved_files import FolderShelf, Shelf, reach
from .state_db import StateDatabase
from .tables import Column, Table

_POSITION = Column("position", "int", computed=True, required=True)

HASHES = Table(
    "romarr_file_hashes", _POSITION, Column("platform", "key"), Column("name"),
    Column("verified", "bool"), Column("path"), Column("physical_sha1", "key"),
    key=Column("sha1", "key", required=True))

#: `file` is the path, after `archive:` when the archive itself is the game.
RECONCILE = Table(
    "romarr_reconcile_hashes", Column("folder", "key", computed=True), Column("size", "int"),
    Column("mtime_ns", "int"), Column("ctime_ns", "int"), Column("hashes", "json"),
    key=Column("file", "key", required=True),
    # Finds what a folder no longer holds.
    indexes=(("folder",),))

INVITES = Table(
    "romarr_netplay_invites", _POSITION, Column("status", "key"), Column("direction", "key"),
    Column("game"), Column("platform", "key"), Column("session_type", "key"), Column("host_name"),
    Column("created_at", "real"), Column("expires_at", "real"), Column("rsvps", "json"))

SAVE_SYNC = Table(
    "romarr_save_sync", Column("remote", "key"), Column("file"), Column("sha256", "key"),
    Column("version"), key_is_field=False)

CHATS = Table(
    "romarr_chats", Column("messages", "json"), key=Column("user", "key", required=True),
    key_is_field=False)

PRESETS = Table(
    "romarr_handheld_presets", Column("name"), Column("mapping", "key"), Column("target"),
    Column("source"), Column("remote_path"), key_is_field=False)

FILE_TABLES = (HASHES, RECONCILE, INVITES, SAVE_SYNC, CHATS, PRESETS)


def _read(text: str, kind: type) -> Any:
    """A file's JSON. Raises when it is damaged or not what the file should hold."""
    found = json.loads(text)
    if isinstance(found, kind):
        return found
    raise ValueError(f"it holds no {kind.__name__}")


# -- netplay_invites.json: a list, the newest first ---------------------------

def invite_rows(invites: Iterable[dict]) -> list[tuple[str, dict]]:
    """Invites as rows, the oldest first: a new one is then added at the end."""
    return [(invite["id"] if isinstance(invite.get("id"), str) else "", invite)
            for invite in reversed(list(invites))]


def invites_of(rows: Iterable[tuple[str, dict]]) -> list[dict]:
    """What `invite_rows` was given."""
    return [invite for _, invite in reversed(list(rows))]


def _parse_invites(text: str) -> list[tuple[str, dict]]:
    return invite_rows(item for item in _read(text, list) if isinstance(item, dict))


def invites_shelf(database: StateDatabase, path: str | Path) -> Shelf:
    """`netplay_invites.json` in its table."""
    return Shelf(database, INVITES, path, parse=_parse_invites,
                 render=lambda rows: json.dumps(invites_of(rows), indent=2))


# -- save-sync/ledger.json: {remote: {file: {"sha256", "version"}}} -----------

def ledger_rows(ledger: dict[str, Any]) -> Iterator[tuple[str, dict]]:
    """What both sides last agreed on, one row for each file."""
    for remote, files in ledger.items():
        if not isinstance(files, dict):
            yield remote, {"remote": remote, "all": files}
            continue
        for file, agreed in files.items():
            row = {"remote": remote, "file": file}
            if isinstance(agreed, dict) and not agreed.keys() & {"remote", "file", "all", "row"}:
                row |= agreed
            else:
                row["row"] = agreed
            yield f"{remote} {file}", row


def ledger_of(rows: Iterable[tuple[str, dict]]) -> dict[str, Any]:
    """What `ledger_rows` was given."""
    ledger: dict[str, Any] = {}
    for _, row in rows:
        remote = row.pop("remote")
        if "all" in row:
            ledger[remote] = row["all"]
        else:
            file = row.pop("file")
            ledger.setdefault(remote, {})[file] = row.get("row", row)
    return ledger


def _parse_ledger(text: str) -> Iterator[tuple[str, dict]]:
    return ledger_rows(_read(text, dict))


def ledger_shelf(database: StateDatabase, path: str | Path) -> Shelf:
    """`save-sync/ledger.json` in its table."""
    return Shelf(database, SAVE_SYNC, path, parse=_parse_ledger,
                 render=lambda rows: json.dumps(ledger_of(rows), indent=1, sort_keys=True))


# -- folders -------------------------------------------------------------------

def chats_shelf(database: StateDatabase, folder: str | Path) -> FolderShelf:
    """`chat/<user>.json` in their table."""
    return FolderShelf(database, CHATS, folder, forget=True)


def presets_shelf(database: StateDatabase, folder: str | Path) -> FolderShelf:
    """`handheld/presets/<kind>/<name>.json` in their table."""
    return FolderShelf(database, PRESETS, folder, pattern="*/*.json",
                       render=lambda preset: json.dumps(preset, indent=2, sort_keys=True))


# -- python -m romarr export ----------------------------------------------------

def exported(database: StateDatabase) -> Iterator[tuple[str, str]]:
    """These files as they are without a database, by their name in the data folder."""
    from .hashes import hashes_text
    from .reconcile_hashes import reconcile_text

    def stored(name: str) -> bool:
        return reach(lambda: database.query(lambda tx: tx.document(name))) is not None

    for table, name, text in ((HASHES, "romarr-hashes.json", hashes_text),
                              (RECONCILE, "reconcile-hashes.json", reconcile_text)):
        if stored(f"file:{table.name}"):
            yield name, reach(lambda text=text: database.query(text))
    for name, make in (("netplay_invites.json", invites_shelf),
                       ("save-sync/ledger.json", ledger_shelf)):
        shelf = make(database, name)
        if stored(shelf.file.name):
            yield name, reach(shelf.text)
    for folder, make in (("chat", chats_shelf), ("handheld/presets", presets_shelf)):
        shelf = make(database, folder)
        if stored(shelf.name):
            yield from reach(shelf.texts)
