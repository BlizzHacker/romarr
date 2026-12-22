"""An update the library already has, or that fits another copy of the game.

ROMarr used to grab "Update v1.0.2" again minutes after importing it: a wanted
update meant the best-scored release named an update, whatever was owned. What
arrived was then left for review, where nothing kept it from being grabbed again.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests._packages import nsp, ps4_pkg, write
from romarr.app import QueueItem, ROMarr
from romarr.game_packages import existing_game_folder
from romarr.platforms import by_slug
from romarr.selection import Release

GAME = "Space Hunter"
BASE_ID, UPDATE_ID, DLC_ID = "0100abcd12340000", "0100abcd12340800", "0100abcd12341001"
OTHER_REGION = "0100ffff00000800"


def rel(title, slug="switch", size=300_000_000):
    return Release(title=title, size=size, seeders=0, categories=(1000,),
                   download_url="http://indexer.invalid/" + title.replace(" ", "_"),
                   protocol="usenet", indexer="Test")


class Usenet:
    """A download client that finishes whatever `content` holds for a release."""

    name = display_name = "usenet"
    protocol = "usenet"
    configured = True
    romarr_id = "client"

    def __init__(self, root, content):
        self.root, self.content = root, content
        self.added, self.removed = [], []
        self.last_job_id = self.last_error = ""

    def add(self, url, **kw):
        self.added.append(url.rsplit("/", 1)[-1].replace("_", " "))
        self.last_job_id = f"job-{len(self.added)}"
        return True

    def completed(self):
        rows = []
        for number, title in enumerate(self.added, 1):
            job = f"job-{number}"
            if job in self.removed:
                continue
            folder = self.root / title
            for name, data in self.content[title].items():
                if not (folder / name).exists():
                    write(folder / name, data)
            rows.append({"name": title, "id": job, "content_path": str(folder)})
        return rows

    def remove_download(self, job, **kw):
        self.removed.append(job)
        return True


@pytest.fixture
def lab(tmp_path, monkeypatch):
    """A service with one library, and releases that come and go."""
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json")})
    library = tmp_path / "library"
    cfg = {"path": str(library), "type": "folder"}
    monkeypatch.setattr(service, "library_for",
                        lambda slug: (cfg, SimpleNamespace(rescan=lambda slug: None)))
    monkeypatch.setattr(service, "_virus_check", lambda *a, **kw: None)
    service.store.update_settings({"reconcile_after_import": False})
    out = SimpleNamespace(service=service, library=library, cfg=cfg, offered=[], content={})
    monkeypatch.setattr(service, "_search_releases", lambda game, platform: list(out.offered))
    out.client = Usenet(tmp_path / "downloads", out.content)
    service.clients = [out.client]

    def offer(title, files, size=300_000_000):
        out.offered.append(rel(title, size=size))
        out.content[title] = files

    def owns(version=None, slug="switch"):
        folder = library / slug / f"{GAME} [{BASE_ID}]"
        write(folder / f"{GAME} [{BASE_ID}][v0].nsp", b"base")
        if version is not None:
            write(folder / "update" / f"{GAME} Update v{version}.nsp", nsp(UPDATE_ID))
        return folder

    out.offer, out.owns = offer, owns
    return out


def blocked(service):
    return [entry["title"] for entry in service.store.list_items("blocklist")]


def sweeps(lab, times=4):
    """What the scheduler does over and over: search, download, import, retire."""
    for _ in range(times):
        for item in list(lab.service.store.wanted):
            lab.service._automatic_request(item.game, item.platform)
        lab.service.import_finished(retry_failed=False)
        lab.service.retire_dead_downloads()
    return lab.client.added


def test_an_old_update_is_dropped_blocked_and_the_newer_one_taken(lab):
    """The whole loop, as it ran on a real library."""
    folder = lab.owns(131072)
    lab.offer(f"{GAME} Update v1.0.2 NSW-GROUP", {"x_v131072.nsp.hdf": nsp(UPDATE_ID)})
    service = lab.service
    assert service.request(GAME, "switch", parts=["update"])["ok"]

    result, = service.import_finished()
    assert not result["ok"] and "not newer" in result["reason"]
    assert service.queue[-1].state == "import-failed" and service.queue[-1].release_fault

    lab.offer(f"{GAME} Update v1.0.3 NSW-GROUP", {"x_v196608.nsp": nsp(UPDATE_ID, 196608)})
    out = service.retire_dead_downloads()
    assert out["blocklisted"] == 1 and out["regrabbed"] == 1
    assert blocked(service) == [f"{GAME} Update v1.0.2 NSW-GROUP"]
    assert lab.client.removed == ["job-1"]
    assert lab.client.added[-1] == f"{GAME} Update v1.0.3 NSW-GROUP"

    result, = service.import_finished()
    assert result["ok"], result["reason"]
    # The name says neither whose it is nor what: the package does.
    assert (folder / "update" / "x_v196608.nsp").is_file()
    assert not service.store.wanted


def test_an_update_whose_name_says_it_is_old_is_not_downloaded(lab):
    lab.owns(131072)
    lab.offer(f"{GAME} Update [{UPDATE_ID}][v131072].nsp", {})
    service = lab.service
    assert service.request(GAME, "switch", parts=["update"])["ok"] is False
    found = service.search(GAME, "switch")
    assert found["best"] is None and found["rejected"] == 1 and not lab.client.added
    item, = service.candidates(GAME, "switch")["items"]
    assert not item["accepted"] and "not newer" in " ".join(item["reasons"])


def test_an_update_for_another_region_is_dropped(lab):
    lab.owns()
    lab.offer(f"{GAME} Update v1.0.9 NSW-GROUP", {"x_v589824.nsp": nsp(OTHER_REGION)})
    lab.service.request(GAME, "switch", parts=["update"])
    result, = lab.service.import_finished()
    assert "0100FFFF00000000" in result["reason"] and BASE_ID.upper() in result["reason"]
    assert lab.service.retire_dead_downloads()["blocklisted"] == 1


def test_an_update_for_the_other_copy_of_the_game_is_kept(lab):
    lab.owns(131072)
    other = lab.library / "switch" / "Uchuu Hunter"
    write(other / "Uchuu Hunter [0100ffff00000000][v0].nsp", b"base")
    lab.offer(f"{GAME} Update v1.0.9 NSW-GROUP", {"x_v589824.nsp": nsp(OTHER_REGION)})
    lab.service.request(GAME, "switch", parts=["update"])
    result, = lab.service.import_finished()
    assert result["ok"] and (other / "update" / "x_v589824.nsp").is_file()


@pytest.mark.parametrize("files", [
    {"x_v196608.nsp": nsp(UPDATE_ID)},                                    # newer
    {"x.nsp": nsp(UPDATE_ID)},                                            # no version anywhere
    {"x_v65536.nsp": nsp(UPDATE_ID), "y.nsp": nsp(DLC_ID, 0)},            # something else with it
    {"x_v65536.nsp": nsp(UPDATE_ID), "z.nsp": nsp(BASE_ID, 0)},           # the game itself
    {"x_v65536.nsp": nsp(OTHER_REGION), "y.nsp": nsp(DLC_ID, 0)},         # new DLC beside another's
    {"x_v65536.nsp": b"not a package"},
])
def test_anything_that_may_be_useful_goes_on_as_before(lab, files):
    lab.owns(131072)
    lab.offer(f"{GAME} Update NSW-GROUP", files)
    lab.service.request(GAME, "switch", parts=["update"])
    result, = lab.service.import_finished()
    assert "Not imported" not in result["reason"]
    assert not lab.service.queue[-1].release_fault


@pytest.mark.parametrize("change", [
    {"manual": True}, {"import_intent": {"token": "stale", "choices": []}}])
def test_what_a_person_picked_or_reviewed_is_left_to_them(lab, change):
    lab.owns(131072)
    lab.offer(f"{GAME} Update v1.0.1 NSW-GROUP", {"x_v65536.nsp": nsp(UPDATE_ID)})
    lab.service.request(GAME, "switch", parts=["update"])
    for name, value in change.items():
        setattr(lab.service.queue[-1], name, value)
    lab.service.import_finished()
    assert not lab.service.queue[-1].release_fault


def test_a_game_that_is_not_in_the_library_is_not_judged(lab):
    lab.offer(f"{GAME} Update v1.0.1 NSW-GROUP", {"x_v65536.nsp": nsp(UPDATE_ID)})
    lab.service.request(GAME, "switch", parts=["update"])
    result, = lab.service.import_finished()
    assert "Not imported" not in result["reason"]


def test_ps4_versions_are_known_before_anything_is_downloaded(lab):
    """The release and the package count the same way on a PS4."""
    folder = lab.library / "ps4" / GAME
    write(folder / "base.pkg", ps4_pkg("CUSA00001", "01.00", flags=0))
    write(folder / "update" / "patch.pkg", ps4_pkg("CUSA00001", "01.05"))
    lab.offer("Space.Hunter.Update.v1.05.PS4-GROUP", {})
    assert lab.service.request(GAME, "ps4", parts=["update"])["ok"] is False
    lab.offer("Space.Hunter.Update.v1.06.PS4-GROUP", {})
    assert lab.service.request(GAME, "ps4", parts=["update"])["ok"]
    assert lab.client.added == ["Space.Hunter.Update.v1.06.PS4-GROUP"]


def test_the_library_is_found_under_another_title(lab):
    lab.owns(131072)
    lab.service.store.set_game_meta("switch", "Uchuu Hunter", additional_titles=[GAME])
    lab.offer(f"{GAME} Update [{UPDATE_ID}][v65536].nsp", {})
    assert lab.service.request("Uchuu Hunter", "switch", parts=["update"])["ok"] is False


# -- nothing is fetched over and over --------------------------------------

def test_a_nameless_update_without_a_game_folder_waits_and_is_fetched_once(lab):
    """Filed loose, nobody could tell again what it is."""
    write(lab.library / "switch" / f"{GAME} [{BASE_ID}][v0].nsp", b"base")
    lab.service.store.want(GAME, "switch", parts=["update"])
    lab.offer(f"{GAME} Update NSW-GROUP", {"sxs-sh.nsp": nsp(UPDATE_ID)})
    assert len(sweeps(lab)) == 1
    assert lab.service.queue[-1].state == "import-review"
    assert not (lab.library / "switch" / "sxs-sh.nsp").exists()


def test_a_base_that_states_its_title_id_only_inside_still_gets_its_update(lab):
    game = lab.library / "switch" / GAME
    write(game / "scene.nsp", nsp(BASE_ID, 0))
    lab.cfg["type"] = "romm"
    assert existing_game_folder(game.parent, BASE_ID, "switch", (".nsp",)) == GAME


@pytest.mark.parametrize("slug,name", [("wiiu", "Space Hunter.wua"), ("switch", "scene.nsz")])
def test_a_filed_format_nobody_can_read_is_fetched_once_more_at_most(lab, slug, name):
    write(lab.library / slug / name, b"the same file")
    lab.service.store.want(GAME, slug, parts=["update"])
    title = f"{GAME} Update {'NSW' if slug == 'switch' else 'WiiU'}-GROUP"
    lab.offer(title, {name: b"the same file"})
    assert len(sweeps(lab)) == 1
    assert blocked(lab.service) == [title]


def test_a_backport_of_the_version_that_is_here_is_not_dropped(lab):
    folder = lab.library / "ps4" / GAME
    write(folder / "base.pkg", ps4_pkg("CUSA00001", "01.00", flags=0))
    write(folder / "update" / "patch.pkg", ps4_pkg("CUSA00001", "01.05"))
    lab.offer("Space.Hunter.Update.v1.05.BACKPORT.PS4-GROUP", {"b.pkg": ps4_pkg("CUSA00001", "01.05")})
    assert lab.service.request(GAME, "ps4", parts=["update"])["ok"]
    lab.service.import_finished()
    assert not lab.service.queue[-1].release_fault


@pytest.mark.parametrize("parts", [["base"], ["base", "update", "dlc"]])
def test_a_game_release_that_holds_only_an_update_is_not_fetched_for_ever(lab, parts):
    folder = lab.owns()
    lab.service.store.want(GAME, "switch", parts=parts)
    lab.offer(f"{GAME} NSW-GROUP", {"sxs.nsp": nsp(UPDATE_ID), "base.nsp.part1": b"half"})
    assert len(sweeps(lab, 6)) == 2
    filed = folder / "update" / "sxs.nsp"
    assert filed.is_file() and lab.service.queue[-1].state == "import-review"
    said = [e for e in lab.service.store.history(50) if e["kind"] == "failed"]
    assert len(said) == 1
    # With the file gone, the import button takes it.
    filed.unlink()
    lab.service.import_finished()
    assert filed.is_file()


def test_a_game_that_is_already_here_does_not_hold_up_its_update(lab):
    name = f"{GAME} [{BASE_ID}][v0].nsp"
    write(lab.library / "switch" / name, b"base")
    lab.offer(f"{GAME} NSW-GROUP", {name: b"base"})
    lab.client.add(f"{GAME} NSW-GROUP")
    lab.service.store.enqueue(QueueItem(GAME, "switch", f"{GAME} NSW-GROUP", 0, "grabbed", release_id="g",
                                        download_id="job-1", download_client="client", manual=True))
    lab.service.store.want(GAME, "switch", parts=["update"])
    lab.service.import_finished()
    assert lab.service.queue[-1].state == "import-failed"


def test_a_file_already_filed_is_blocked_when_it_comes_again(lab):
    write(lab.library / "switch" / "sxs-sh.nsp", nsp(UPDATE_ID))
    lab.service.store.want(GAME, "switch", parts=["update"])
    lab.offer(f"{GAME} Update NSW-GROUP", {"sxs-sh.nsp": nsp(UPDATE_ID)})
    assert len(sweeps(lab)) == 1
    assert blocked(lab.service) == [f"{GAME} Update NSW-GROUP"]


@pytest.mark.parametrize("handling", [True, False])
def test_a_useless_update_is_fetched_once(lab, handling):
    """Without failed download handling nothing blocks it: the row holds its place."""
    lab.service.store.update_settings({"blocklist_failed_downloads": handling})
    lab.owns(131072)
    lab.service.store.want(GAME, "switch", parts=["update"])
    lab.offer(f"{GAME} Update NSW-GROUP", {"x_v65536.nsp": nsp(UPDATE_ID)})
    assert len(sweeps(lab)) == 1
    if not handling:
        row, = lab.service.queue
        assert row.state == "import-review" and "not newer" in row.detail
        assert sum(e["kind"] == "failed" for e in lab.service.store.history(50)) == 1


def test_a_second_copy_that_arrives_late_asks_for_no_third(lab):
    """The first one imported and answered the request."""
    lab.owns(131072)
    for number in (1, 2):
        lab.offer(f"{GAME} Update v1.0.3 NSW-GROUP{number}", {"x_v196608.nsp": nsp(UPDATE_ID)})
    service = lab.service
    service.request(GAME, "switch", parts=["update"])
    lab.offered.pop(0)
    service.request(GAME, "switch", parts=["update"])
    assert len(lab.client.added) == 2
    service.queue[-1].external_request_id = "r2"
    told = {}
    service.store.update_seerr_request = lambda request, **kw: told.update({request: kw})
    service.import_finished()
    service.retire_dead_downloads()
    assert len(lab.client.added) == 2 and not service.store.wanted
    assert not blocked(service)
    assert told["r2"]["status"] == "available" and told["r2"]["assets"][0].endswith("x_v196608.nsp")


@pytest.mark.parametrize("other,answered", [("game", False), ("another title", False)])
def test_only_the_same_part_answers_a_request(lab, other, answered):
    """The game itself importing meanwhile says nothing about its update."""
    folder = lab.owns(131072)
    old = nsp(UPDATE_ID) if other == "game" else nsp(OTHER_REGION)
    lab.offer(f"{GAME} Update NSW-GROUP", {"x_v65536.nsp": old})
    lab.service.request(GAME, "switch", parts=["update"])
    imported = folder / (f"{GAME} [{BASE_ID}][v0].nsp" if other == "game"
                         else f"update/{GAME} Update v131072.nsp")
    lab.service.store.enqueue(QueueItem(GAME, "switch", "x", 0, "imported",
                                        imported_at="2999-01-01T00:00:00+00:00",
                                        imported_paths=[str(imported)]))
    lab.service.import_finished()
    row = next(r for r in lab.service.queue if r.state != "imported")
    assert row.release_fault is not answered


def test_a_restart_between_filing_and_saving_blames_nobody(lab):
    folder = lab.owns(131072)
    title, data = f"{GAME} Update v1.0.3 NSW-GROUP", nsp(UPDATE_ID)
    write(folder / "update" / "x_v196608.nsp", data)
    lab.offer(title, {"x_v196608.nsp": data})
    lab.service.request(GAME, "switch", parts=["update"])
    lab.service.import_finished()
    lab.service.retire_dead_downloads()
    assert not blocked(lab.service) and not lab.service.store.wanted
    assert len(lab.client.added) == 1


def test_a_bad_package_does_not_stop_the_downloads_behind_it(lab):
    lab.owns(131072)
    lab.offer(f"{GAME} Update v1.0.3 NSW-GROUP", {"x.nsp": nsp(UPDATE_ID, 1)[:70]})
    lab.service.request(GAME, "switch", parts=["update"])
    lab.offered[:] = []
    lab.offer("Mega Man X Update v1.0 NSW-GROUP", {f"m [{OTHER_REGION}][v65536].nsp": nsp(OTHER_REGION)})
    lab.service.request("Mega Man X", "switch", parts=["update"])
    assert lab.service.import_finished()[-1]["ok"]


@pytest.mark.parametrize("files", [
    {"x_v65536.nsp": nsp(UPDATE_ID), "dlc.nsp.part1": b"more"},           # old, but more is with it
    {f"{GAME} Update v131072.nsp": nsp(UPDATE_ID, 196608)},               # newer, under a name in use
])
def test_what_only_a_person_can_settle_waits_and_is_fetched_once(lab, files):
    folder = lab.owns(131072)
    before = sorted(p.name for p in (folder / "update").iterdir())
    lab.service.store.want(GAME, "switch", parts=["update", "dlc"])
    lab.offer(f"{GAME} Update NSW-GROUP", files)
    assert len(sweeps(lab)) == 1
    row, = lab.service.queue
    assert row.state == "import-review" and row.import_preview["items"]
    assert sorted(p.name for p in (folder / "update").iterdir()) == before and not blocked(lab.service)


def test_an_old_update_and_its_disguised_copy_are_dropped(lab):
    lab.owns(131072)
    lab.offer(f"{GAME} Update NSW-GROUP", {"x_v65536.nsp": nsp(UPDATE_ID), "x_v65536.nsp.hdf": nsp(UPDATE_ID)})
    lab.service.request(GAME, "switch", parts=["update"])
    lab.service.import_finished()
    assert lab.service.queue[-1].release_fault


def test_the_rss_sync_leaves_an_owned_update_alone(lab):
    lab.owns(131072)
    lab.service.store.want(GAME, "switch", parts=["update"])
    feed = [rel(f"{GAME} Update [{UPDATE_ID}][v65536].nsp")]
    lab.service.prowlarr = SimpleNamespace(
        _config=SimpleNamespace(base_url="http://prowlarr.invalid", api_key="k"),
        search=lambda *a, **kw: list(feed))
    lab.service.rss_sync()
    assert not lab.client.added
    feed[:] = [rel(f"{GAME} Update [{UPDATE_ID}][v196608].nsp")]
    lab.content[feed[0].title] = {}
    lab.service.rss_sync()
    assert lab.client.added == [feed[0].title]


def test_a_request_for_the_game_is_not_judged_by_its_updates(lab):
    """It may be there to replace the copy in the library."""
    lab.owns(131072)
    assert lab.service._owned_updates(GAME, by_slug("switch"), ("base", "update")) is None
    assert lab.service._owned_updates(GAME, by_slug("win"), ("update",)) is None
    assert lab.service._owned_updates(GAME, by_slug("switch"), ("update",)) is not None


def test_a_nameless_update_makes_the_older_ones_go(lab):
    """Keeping only the newest starts from what was imported, whatever it is called."""
    folder = lab.owns(65536)
    lab.service.store.update_settings({"keep_update_versions": 1})
    lab.offer(f"{GAME} Update v1.0.2 NSW-GROUP", {"x_v131072.nsp": nsp(UPDATE_ID)})
    lab.service.request(GAME, "switch", parts=["update"])
    assert lab.service.import_finished()[0]["ok"]
    assert [p.name for p in (folder / "update").iterdir()] == ["x_v131072.nsp"]


# -- the client and the queue ----------------------------------------------

@pytest.mark.parametrize("protocol,retain,removed", [
    ("torrent", True, []), ("torrent", False, ["job-1"]), ("usenet", True, ["job-1"])])
def test_a_complete_torrent_keeps_seeding(lab, protocol, retain, removed):
    lab.client.protocol = protocol
    lab.service.store.update_settings({"retain_downloads_after_import": retain})
    lab.owns(131072)
    title = f"{GAME} Update v1.0.1 NSW-GROUP"
    lab.content[title] = {"x_v65536.nsp": nsp(UPDATE_ID)}
    lab.client.add(title)
    lab.service.store.want(GAME, "switch", parts=["update"])
    lab.service.store.enqueue(QueueItem(GAME, "switch", title, 5, "grabbed", release_id="x",
                                        download_id="job-1", download_client="client", parts=["update"]))
    lab.service.import_finished()
    assert lab.service.retire_dead_downloads()["blocklisted"] == 1
    assert lab.client.removed == removed


def test_a_dead_update_goes_back_on_wanted_as_an_update(lab):
    """A request that never was on Wanted: its new entry must not ask for the game."""
    lab.service.store.enqueue(QueueItem(GAME, "switch", f"{GAME} Update v1.0.2", 0, "import-failed",
                                        release_id="x", release_fault=True, parts=["update"]))
    lab.service.retire_dead_downloads()
    assert [(w.game, w.parts) for w in lab.service.store.wanted] == [(GAME, ["update"])]
    # An entry that exists keeps what it asks for.
    assert lab.service.store.want(GAME, "switch", parts_if_new=["dlc"]).parts == ["update"]


def test_a_review_row_left_by_an_older_version_is_settled(lab):
    """Rows already waiting for review are judged on the first sweep."""
    lab.owns(131072)
    lab.offer(f"{GAME} Update v1.0.1 NSW-GROUP", {"x_v65536.nsp.hdf": nsp(UPDATE_ID)})
    lab.service.request(GAME, "switch", parts=["update"])
    lab.service.queue[-1].state = "import-review"
    lab.service.import_finished()
    assert lab.service.queue[-1].state == "import-failed"


def test_the_page_says_why_an_older_update_is_not_first(lab):
    lab.offer(f"{GAME} Update v1.0.2 NSW-GROUP", {}, size=100_000_000)
    lab.offer(f"{GAME} Update v1.0.3 NSW-GROUP", {}, size=200_000_000)
    lab.service.store.want(GAME, "switch", parts=["update"])
    first, second = lab.service.candidates(GAME, "switch")["items"]
    assert first["title"].endswith("v1.0.3 NSW-GROUP")
    assert "A newer update is on offer" in second["reasons"]
    assert "A newer update is on offer" not in first["reasons"]
