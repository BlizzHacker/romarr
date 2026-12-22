"""Reading and comparing the version numbers updates go by."""
from __future__ import annotations

import pytest

from romarr import update_versions as uv

GAME = "Space Hunter"


@pytest.mark.parametrize("title,slug,key", [
    # One release shape per numbering.
    ("Space Hunter Update v1.0.2 NSW-GROUP", "switch", "dotted:1.0.2"),
    ("Space.Hunter.Update.v1.0.2.NSW-GROUP", "switch", "dotted:1.0.2"),
    ("Space.Hunter.v1.0.3.Update.NSW-GROUP", "switch", "dotted:1.0.3"),
    ("Space.Hunter.Update.NSW.v1.0.3-GROUP", "switch", "dotted:1.0.3"),
    ("Space.Hunter.Update.v1.0.3.2026.NSW-GROUP", "switch", "dotted:1.0.3"),
    ("Space Hunter Update v4.04c NSW-GROUP", "switch", "dotted:4.04c"),
    ("Space Hunter Update v1.0.131497 NSW-GROUP", "switch", "dotted:1.0.131497"),
    ("Space Hunter Update 1.3.0 NSW + 2 DLC", "switch", "dotted:1.3.0"),
    ("Space Hunter Update v1.0.2 (requires v1.0.0) NSW", "switch", "dotted:1.0.2"),
    ("Space Hunter [0100ABCD12340800][v131072][US].nsp", "switch", "title:131072"),
    ("Space Hunter [0100ABCD12340800][196608][1.2][UPD].nsp", "switch", "title:196608"),
    ("Space.Hunter.v131072.nsp", "switch", "title:131072"),
    ("Space.Hunter.Update.v1.05.PS4-GROUP", "ps4", "dotted:01.05"),
    # A backport is that version for another firmware, not that version.
    ("Space.Hunter.Update.v1.05.5.05.BACKPORT.PS4-GROUP", "ps4", None),
    ("Space Hunter Update v1.05 PS4 (Backport 5.05)", "ps4", None),
    ("UP0000-CUSA00001_00-0000000000000000-A0105-V0100", "ps4", "dotted:01.05"),
    ("Space Hunter v01.004.000 Update PS5", "ps5", "dotted:01.04.000"),
    ("Space Hunter Title Update 5 XBOX360", "xbox360", "number:5"),
    ("Space Hunter TU5 XBOX360", "xbox360", "number:5"),
    ("Space Hunter [0004000E00012300][v2112]", "3ds", "title:2112"),
    ("Space Hunter Update v1.2 (Luma v13) 3DS", "3ds", None),
    ("Space Hunter Update version 1.0.2 NSW", "switch", "dotted:1.0.2"),
    ("Space.Hunter.Update.1.0.2.NSW-GROUP", "switch", "dotted:1.0.2"),
    ("Space.Hunter.Update.1.05.PS4-GROUP", "ps4", "dotted:01.05"),
    ("Space Hunter Update v131072 (requires v65536) NSW", "switch", "title:131072"),
    ("Space Hunter Update v1.04 PS5", "ps5", None),          # any 01.004.xxx
    ("Space Hunter [0100ABCD12340800][v0] Update v1.0.3", "switch", "dotted:1.0.3"),
    ("Space Hunter v01.004.002 Update PS5", "ps5", "dotted:01.04.002"),
    ("Space Hunter Update v5 NSW", "switch", None),
    ("Space Hunter Update v1.5 PS4", "ps4", None),           # 01.05 or 01.50
    ("Space Hunter Update [5.05] PS4", "ps4", None),         # a firmware, most likely
    ("Space.Hunter.Update.5.05.Backport.v1.02.PS4", "ps4", None),
    ("Space Hunter 1.5 Remix (Update).nsp", "switch", None),
    ("Space Hunter Update v1.0" + " " * 30_000, "switch", None),
])
def test_stated_version(title, slug, key):
    found = uv.stated_version(title, GAME, slug)
    assert (found.key if found else None) == key


@pytest.mark.parametrize("rest", [
    # Several versions, or an end of a range.
    "Update v1.0.2-v1.0.5", "Update v1.0.2-5", "Update v1.0.2, v1.0.3", "v1.0 v1.1 Update",
    "Update 1.0.2 + Update 1.0.5", "Update v1.0.2 & Update 1.0.5", "Update v1.0.2 up to 1.0.5",
    "Update 1.0.2 incl. 1.0.5", "Update v1.0.2 and later", "Update from v1.0.2 to v1.0.5",
    "Update [v65536][v131072]",
    # The base game's version, and an update's that cannot be read.
    "v1.0.0 Update v1.0.3b2", "v1.0 Update v5", "v1.0 Update 3", "v1.0.0 Latest Update", "v1.0 + Update",
    # More follows the version.
    "Update v1.0.2b2", "Update v1.0.2rc1", "Update v1.0.2 b5000", "Update v1.0.2 (2)",
    "Update v1.0.2 PROPER", "Update v1.0.3 Hotfix 2", "Update v1.0.3 Build 5000", "v1.0.2 Patch 3",
    "Update v1.0.2-Hotfix", "Update v1.0.2-HF1", "Update v1.0.2 NSW PROPER", "Update v1.0.2-beta",
    "Update v1.0.2-hotfix2", "Update v1.0.2 NSW Hotfix2", "Update v1.0.2-build5000", "Update v1.0.2 NSW Build5000", "Update v1.0.2-fix",
    "Update v65536-131072", "Update v65536 to 131072",
    # Something else's version.
    "Update NSW (FW v18.0.1)", "Update NSW [System v18.0.1]", "Update 16.0.3 FW", "Update for v1.0.0",
    "Update (requires v1.0.0)", "Update NSW (works with v1.0.0)", "Update NSW (v1.0.0 needed)",
    "Update Tactics v9.0", "Update NSW mod v1.0.1",
    # A size, a count or a date.
    "Update 1.2 GB", "Update (1.5G)", "Update 1.5 GO", "Update 60 FPS", "Update 3 DLC",
    "Update (07.01.2021)", "Update 25.06.24", "Update 26.1.31", "Update v20250624", "Update v1.2.20260131",
    "Update NSW",
])
def test_a_title_with_a_number_not_accounted_for_states_nothing(rest):
    assert uv.stated_version(f"{GAME} {rest} NSW-GROUP", GAME, "switch") is None


@pytest.mark.parametrize("rest", [
    "v1.0.0.Update.NSW.1.0.5", "v1.0.0.Update.Patch.3.NSW", "Update.v1.0.2.NSW.up.to.1.0.5",
    "Update.v1.0.2.NSW.Hotfix.2", "Update.v1.0.2.NSW.Build.5000", "Update.v1.0.2.NSW.Rev.2"])
def test_a_dotted_name_hides_no_number(rest):
    assert uv.stated_version(f"Space.Hunter.{rest}-GROUP", GAME, "switch") is None


@pytest.mark.parametrize("rest", ["Title Update TU1-TU5", "Title Update 1-5", "Title Update 1 to 5", "TU 1, 2, 3", "TU1\u20135",
                                  "Title Update 1/2", "Title Update 1 Media ID 1234ABCD"])
def test_several_title_updates_state_nothing(rest):
    assert uv.stated_version(f"{GAME} {rest}", GAME, "xbox360") is None


def test_a_number_in_the_games_own_name_is_not_a_version():
    assert uv.stated_version("Super Metroid v1.5 Update NSW", "Super Metroid v1.5", "switch") is None
    assert uv.stated_version("Super.Metroid.v1.5.Update.v1.3.NSW", "Super Metroid v1.5",
                             "switch").key == "dotted:1.3"
    # A letter that grows when lowered must not shift where the number is read.
    assert uv.stated_version("\u0130\u0130 Space Hunter Update v1.0.3", GAME, "switch").key == "dotted:1.0.3"


@pytest.mark.parametrize("a,b,order", [
    ("dotted:1.0.2", "dotted:1.0.3", -1),
    ("dotted:1.0.10", "dotted:1.0.9", 1),
    ("dotted:1.10.0", "dotted:1.9.2", 1),
    ("dotted:1.2.0", "dotted:1.2.10", -1),
    ("dotted:1.0", "dotted:1.0.0", 0),
    ("dotted:1.0", "dotted:1.10", -1),
    ("dotted:10.1", "dotted:9.9", 1),
    ("dotted:4.04b", "dotted:4.04c", -1),
    ("dotted:01.09", "dotted:01.10", -1),
    ("title:131072", "title:65536", 1),
    ("title:0", "title:65536", -1),
    ("dotted:1.0.2", "dotted:01.0.5", -1),
    ("dotted:01.04", "dotted:01.04.000", 0),
    ("dotted:01.04.000", "dotted:01.04.002", -1),
    ("number:10", "number:9", 1),
    # A decimal or a counter? Nobody says, so neither is older.
    ("dotted:1.10", "dotted:1.9", None),
    ("dotted:1.09", "dotted:1.1", None),
    ("dotted:1.15", "dotted:1.2.1", None),
    ("dotted:1.04", "dotted:1.4", None),
    # A fix or a beta? Nobody says that either.
    ("dotted:4.04", "dotted:4.04a", None),
    # Different things are being counted.
    ("dotted:1.0.2", "title:131072", None),
    ("number:5", "dotted:5.0", None),
])
def test_compare(a, b, order):
    left, right = uv.from_key(a), uv.from_key(b)
    assert uv.compare(left, right) == order
    assert uv.compare(right, left) == (None if order is None else -order)


def test_keys_read_back_and_nothing_else_does():
    for key in ("title:131072", "dotted:4.04c", "number:5"):
        assert uv.from_key(key).key == key
    for key in ("", "dotted:", "words:1.0", "dotted:1..0", "dotted:x", None, "1.0"):
        assert uv.from_key(key) is None


# -- what the library already has ------------------------------------------

FAMILY, OTHER = "0100abcd12340000", "0100ffff00000000"


def owned(updates=(), *, bases=(FAMILY,)):
    have = uv.Holdings(set(bases), {FAMILY: [uv.from_key(u) for u in updates]} if updates else {})
    return uv.OwnedUpdates(lambda: have)


@pytest.mark.parametrize("held,offered,refused", [
    (["title:131072"], "title:65536", True),
    (["title:131072"], "title:131072", True),
    (["title:131072"], "title:196608", False),
    (["title:65536", "title:196608"], "title:131072", True),
    (["title:131072"], "dotted:1.0.2", False),      # cannot be compared: not refused
    ([], "title:65536", False),
])
def test_only_a_version_known_to_be_owned_is_refused(held, offered, refused):
    assert bool(owned(held).refusal(uv.from_key(offered), FAMILY)) is refused
    assert bool(owned(held).refusal(uv.from_key(offered))) is refused


def test_an_update_for_another_title_id_is_refused_whatever_its_version():
    assert "0100FFFF00000000" in owned().refusal(None, OTHER)
    assert not owned(bases=[""]).refusal(None, OTHER)       # the copy here names no ID
    assert not owned(bases=[]).refusal(None, OTHER)         # no copy here
    assert not owned(bases=[FAMILY, OTHER]).refusal(None, OTHER)


def test_the_reason_names_the_newest_update_that_is_here():
    assert "v196608" in owned(["title:65536", "title:196608", "title:131072"]).refusal(
        uv.from_key("title:65536"))


def test_a_copy_that_names_no_id_is_the_one_its_updates_name():
    have = uv.Holdings({""}, {FAMILY: [uv.from_key("title:131072")]})
    assert uv.OwnedUpdates(lambda: have).refusal(uv.from_key("title:65536"))


def test_two_copies_of_a_game_both_have_to_have_the_update():
    have = uv.Holdings({FAMILY, OTHER}, {FAMILY: [uv.from_key("title:131072")]})
    assert not uv.OwnedUpdates(lambda: have).refusal(uv.from_key("title:131072"))
    have.updates[OTHER] = [uv.from_key("title:196608")]
    assert uv.OwnedUpdates(lambda: have).refusal(uv.from_key("title:131072"))
