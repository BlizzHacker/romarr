"""A game whose downloads keep dying waits out the Wanted backoff.

Retiring a dead download grabs the next best release straight away (#27), and
nothing limited how often that happened for one game. When every upload of a
release is gone -- the same post under several names, regions and reposts --
each failure costs a full indexer search and another grab, and the next one
dies the same way, over and over. A failed search already counts towards the
Wanted item's backoff; a download that died did not, so the ladder in
scheduler.BACKOFF_HOURS never engaged.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from romarr.app import QueueItem, ROMarr
from romarr.scheduler import next_search_due
from romarr.selection import Release
from romarr.store import SeerrRequest


def svc(tmp_path):
    """A ROMarr with its state in `tmp_path`."""
    return ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})


class FakeProwlarr:
    """Prowlarr returning a fixed list of releases for any search, counting searches."""

    def __init__(self, releases):
        self._releases = releases
        self._config = type("C", (), {"base_url": "http://prowlarr", "api_key": "k"})()
        self.searches = 0

    def search(self, *a, **kw):
        self.searches += 1
        return list(self._releases)


class DyingUsenetClient:
    """Accepts every NZB, then reports each job failed, as SABnzbd does for a removed post."""

    name = "SABnzbd"
    protocol = "usenet"
    configured = True
    romarr_id = "sab1"
    TAKES_NAME = True

    def __init__(self):
        self.added = []
        self.last_job_id = ""

    def add(self, url, **kw):
        self.added.append(url)
        self.last_job_id = f"job{len(self.added)}"
        return True

    def failed_jobs(self):
        return [{"id": f"job{n}", "release_fault": True,
                 "detail": "Aborted, cannot be completed"}
                for n in range(1, len(self.added) + 1)]


def dead_posts(count):
    """`count` reposts of one release, each a different Usenet post."""
    return [Release(title=f"Super Metroid (USA) (Repost {n}).smc", size=3_000_000,
                    seeders=0, categories=(1030,), protocol="usenet", indexer="Usenet",
                    download_url=f"http://prowlarr:9696/1/download?id={n}")
            for n in range(count)]


def wanted(service, game="Super Metroid"):
    """The Wanted item for `game`."""
    return next(w for w in service.store.wanted if w.game == game)


def test_a_game_whose_downloads_keep_dying_stops_being_replaced_at_once(tmp_path):
    service = svc(tmp_path)
    service.prowlarr = FakeProwlarr(dead_posts(10))
    client = DyingUsenetClient()
    service.clients = [client]

    assert service.request("Super Metroid", "snes")["ok"] is True

    sweeps = [service.retire_dead_downloads() for _ in range(5)]

    regrabbed = [s["regrabbed"] for s in sweeps]
    assert regrabbed[:ROMarr.MAX_IMMEDIATE_REPLACEMENTS] == [1] * ROMarr.MAX_IMMEDIATE_REPLACEMENTS
    assert sum(regrabbed) == ROMarr.MAX_IMMEDIATE_REPLACEMENTS
    assert len(client.added) == 1 + ROMarr.MAX_IMMEDIATE_REPLACEMENTS
    deferred = sweeps[ROMarr.MAX_IMMEDIATE_REPLACEMENTS]
    assert deferred["deferred"] == 1
    assert "waiting out backoff" in deferred["message"]


def test_dead_downloads_count_towards_the_wanted_backoff(tmp_path):
    service = svc(tmp_path)
    service.prowlarr = FakeProwlarr(dead_posts(10))
    service.clients = [DyingUsenetClient()]
    service.request("Super Metroid", "snes")

    for _ in range(ROMarr.MAX_IMMEDIATE_REPLACEMENTS + 1):
        service.retire_dead_downloads()

    item = wanted(service)
    assert item.attempts == ROMarr.MAX_IMMEDIATE_REPLACEMENTS + 1
    assert item.searched_at
    # The scheduled sweep now waits out the ladder instead of searching again.
    assert next_search_due(item.attempts, item.searched_at) is False


def test_the_search_count_stays_bounded(tmp_path):
    """Each replacement is a full indexer search; the chain must stop costing them."""
    service = svc(tmp_path)
    prowlarr = FakeProwlarr(dead_posts(10))
    service.prowlarr = prowlarr
    service.clients = [DyingUsenetClient()]
    service.request("Super Metroid", "snes")
    per_request = prowlarr.searches

    for _ in range(10):
        service.retire_dead_downloads()

    assert prowlarr.searches == per_request * (1 + ROMarr.MAX_IMMEDIATE_REPLACEMENTS)


def test_a_refused_hand_off_is_not_counted_twice(tmp_path):
    """_grab_impl already notes a hand-off the client refused; retiring it adds nothing."""
    service = svc(tmp_path)
    service.prowlarr = FakeProwlarr([])
    service.store.want("Contra", "nes")
    service.store.enqueue(QueueItem(
        "Contra", "nes", "Contra (USA)", 5, "failed",
        detail="SABnzbd rejected the release",
        release_id="btih:" + "c" * 40, release_fault=True))
    service.store.note_failure("Contra", "nes", "SABnzbd rejected the release")

    service.retire_dead_downloads()

    # One for the refusal, one for the replacement search that found nothing;
    # counting the refusal again on retirement would make it three.
    assert wanted(service, "Contra").attempts == 2


def test_a_stalled_download_counts(tmp_path):
    service = svc(tmp_path)
    service.prowlarr = FakeProwlarr([])
    service.store.want("Contra", "nes")
    stamp = (datetime.now(UTC) - timedelta(minutes=500)).isoformat(timespec="seconds")
    service.store.enqueue(QueueItem(
        "Contra", "nes", "Contra (USA)", 5, "grabbed",
        release_id="btih:" + "c" * 40, at=stamp))
    service._download_liveness = lambda row: False

    assert service.retire_dead_downloads()["blocklisted"] == 1
    # One for the stall, one for the replacement search that found nothing.
    assert wanted(service, "Contra").attempts == 2


def test_a_first_death_is_still_replaced_straight_away(tmp_path):
    """The existing behaviour (#27) is kept for the common case."""
    service = svc(tmp_path)
    service.prowlarr = FakeProwlarr(dead_posts(3))
    client = DyingUsenetClient()
    service.clients = [client]
    service.request("Super Metroid", "snes")

    out = service.retire_dead_downloads()

    assert out["regrabbed"] == 1 and out["deferred"] == 0
    assert len(client.added) == 2


def _dying_game(tmp_path):
    """ROMarr whose download client fails every download it takes."""
    service = svc(tmp_path)
    service.prowlarr = FakeProwlarr(dead_posts(10))
    client = DyingUsenetClient()
    service.clients = [client]
    return service, client


def _sweep_past_the_limit(service):
    """Sweep once per immediate replacement, then return the sweep after them."""
    for _ in range(ROMarr.MAX_IMMEDIATE_REPLACEMENTS):
        service.retire_dead_downloads()
    return service.retire_dead_downloads()


def test_with_the_wanted_search_off_the_replacement_still_runs_at_once(tmp_path):
    """Nothing would ever search a deferred game, so it is not deferred."""
    service, client = _dying_game(tmp_path)
    service.store.settings["search_missing_interval_hours"] = 0
    service.request("Super Metroid", "snes")

    out = _sweep_past_the_limit(service)

    assert out["regrabbed"] == 1 and out["deferred"] == 0
    assert len(client.added) == 2 + ROMarr.MAX_IMMEDIATE_REPLACEMENTS


def test_an_unmonitored_game_is_still_replaced_at_once(tmp_path):
    """The Wanted search skips an unmonitored item, so it is not deferred."""
    service, _ = _dying_game(tmp_path)
    service.store.want("Super Metroid", "snes", monitored=False)
    service.request("Super Metroid", "snes")

    out = _sweep_past_the_limit(service)

    assert out["regrabbed"] == 1 and out["deferred"] == 0


def test_a_deferred_integration_request_is_reported_failed(tmp_path):
    """The deferred search does not carry the request id, so the request is
    not left at downloading; it fails as it does when its search finds nothing."""
    service, _ = _dying_game(tmp_path)
    assert service.store.claim_seerr_request(
        SeerrRequest("peer-1", "snes", game="Super Metroid", status="searching"))
    service.request("Super Metroid", "snes", external_request_id="peer-1")
    assert service.store.get_seerr_request("peer-1").status == "downloading"

    assert _sweep_past_the_limit(service)["deferred"] == 1

    row = service.store.get_seerr_request("peer-1")
    assert row.status == "failed"
    assert "Wanted backoff" in row.error


def test_deaths_past_the_sweep_replacement_limit_still_count(tmp_path):
    """The per-sweep replacement limit must not drop a death from the count."""
    games = ["Contra", "Gradius", "Excitebike", "Kid Icarus"]
    assert len(games) > ROMarr.MAX_REGRABS_PER_SWEEP
    service = svc(tmp_path)
    service.prowlarr = FakeProwlarr([
        Release(title=f"{game} (USA).nes", size=100_000, seeders=0, categories=(1030,),
                protocol="usenet", indexer="Usenet",
                download_url=f"http://prowlarr:9696/1/download?id={n}")
        for n, game in enumerate(games)])
    service.clients = [DyingUsenetClient()]
    stamp = (datetime.now(UTC) - timedelta(minutes=500)).isoformat(timespec="seconds")
    for n, game in enumerate(games):
        service.store.enqueue(QueueItem(game, "nes", f"{game} (USA)", 0, "grabbed",
                                        release_id=f"old-{n}", at=stamp))
    service._download_liveness = lambda row: False

    out = service.retire_dead_downloads()

    assert out["blocklisted"] == len(games)
    assert out["regrabbed"] == ROMarr.MAX_REGRABS_PER_SWEEP
    assert wanted(service, games[-1]).attempts == 1


def test_earlier_failed_searches_do_not_use_up_the_immediate_replacements(tmp_path):
    """Only downloads that died count: a long-wanted game's first death is replaced at once."""
    service, client = _dying_game(tmp_path)
    service.store.want("Super Metroid", "snes")
    for _ in range(5):
        service.store.note_failure("Super Metroid", "snes", "no usable release")
    service.request("Super Metroid", "snes")

    out = service.retire_dead_downloads()

    assert out["regrabbed"] == 1 and out["deferred"] == 0
    assert len(client.added) == 2


def test_rows_of_one_game_dying_in_one_sweep_are_one_death(tmp_path):
    """Several downloads of one game dying together count once towards the limit."""
    service, _ = _dying_game(tmp_path)
    stamp = (datetime.now(UTC) - timedelta(minutes=500)).isoformat(timespec="seconds")
    for n in range(3):
        service.store.enqueue(QueueItem("Super Metroid", "snes", f"Super Metroid part {n}", 0,
                                        "grabbed", release_id=f"old-{n}", at=stamp))
    service._download_liveness = lambda row: False

    first = service.retire_dead_downloads()
    second = service.retire_dead_downloads()

    assert first["blocklisted"] == 3
    assert (first["regrabbed"], first["deferred"]) == (1, 0)
    assert (second["regrabbed"], second["deferred"]) == (1, 0)


def test_an_import_starts_the_count_again(tmp_path):
    """Deaths in a row are counted since the game last arrived."""
    service, _ = _dying_game(tmp_path)
    service.request("Super Metroid", "snes")
    for _ in range(ROMarr.MAX_IMMEDIATE_REPLACEMENTS):
        service.retire_dead_downloads()
    service.store.fulfil("Super Metroid", "snes")

    out = service.retire_dead_downloads()

    assert out["regrabbed"] == 1 and out["deferred"] == 0


def test_removing_and_re_adding_a_game_starts_the_count_again(tmp_path):
    """A new Wanted entry does not inherit the deaths counted on the old one."""
    service, _ = _dying_game(tmp_path)
    service.request("Super Metroid", "snes")
    for _ in range(ROMarr.MAX_IMMEDIATE_REPLACEMENTS):
        service.retire_dead_downloads()
    service.store.unwant("Super Metroid", "snes")
    service.store.want("Super Metroid", "snes")

    out = service.retire_dead_downloads()

    assert out["regrabbed"] == 1 and out["deferred"] == 0


def test_a_deferral_past_the_sweep_replacement_limit_still_starts_the_backoff(tmp_path):
    """Other games using up the sweep's replacements must not skip a deferral."""
    others = ["Contra", "Gradius", "Excitebike"]
    assert len(others) == ROMarr.MAX_REGRABS_PER_SWEEP
    service, _ = _dying_game(tmp_path)
    service.prowlarr = FakeProwlarr(dead_posts(10) + [
        Release(title=f"{game} (USA).nes", size=100_000, seeders=0, categories=(1030,),
                protocol="usenet", indexer="Usenet",
                download_url=f"http://prowlarr:9696/2/download?id={n}")
        for n, game in enumerate(others)])
    service.request("Super Metroid", "snes")
    for _ in range(ROMarr.MAX_IMMEDIATE_REPLACEMENTS):
        service.retire_dead_downloads()
    stamp = (datetime.now(UTC) - timedelta(minutes=500)).isoformat(timespec="seconds")
    for n, game in enumerate(others):
        service.store.enqueue(QueueItem(game, "nes", f"{game} (USA)", 0, "grabbed",
                                        release_id=f"old-{n}", at=stamp))
    service._download_liveness = lambda row: False
    # The other games' rows come first, so their replacements use up the limit.
    service.store.queue.sort(key=lambda row: row.game == "Super Metroid")

    out = service.retire_dead_downloads()

    assert out["regrabbed"] == ROMarr.MAX_REGRABS_PER_SWEEP
    assert out["deferred"] == 1
    item = wanted(service)
    assert next_search_due(item.attempts, item.searched_at) is False


def _two_deaths_in(tmp_path):
    """A requested game whose first two downloads died and were replaced at once."""
    service, client = _dying_game(tmp_path)
    service.request("Super Metroid", "snes")
    for _ in range(ROMarr.MAX_IMMEDIATE_REPLACEMENTS):
        service.retire_dead_downloads()
    return service, client


def test_a_refused_hand_off_earlier_in_the_sweep_does_not_skip_the_deferral(tmp_path):
    """Every death in the sweep is counted before any game is replaced, so a
    refused hand-off ahead of the third death does not get an early replacement."""
    service, client = _two_deaths_in(tmp_path)
    grabs = len(client.added)
    service.store.queue.insert(0, QueueItem(
        "Super Metroid", "snes", "Super Metroid (USA) (Refused)", 0, "failed",
        detail="SABnzbd rejected the release", release_id="refused-1", release_fault=True))

    out = service.retire_dead_downloads()

    assert (out["regrabbed"], out["deferred"]) == (0, 1)
    assert len(client.added) == grabs


def test_every_integration_request_on_a_deferred_game_is_reported_failed(tmp_path):
    """Two dead downloads of one deferred game, each for its own request."""
    service, _ = _two_deaths_in(tmp_path)
    for request_id in ("peer-1", "peer-2"):
        assert service.store.claim_seerr_request(
            SeerrRequest(request_id, "snes", game="Super Metroid", status="searching"))
        service.store.update_seerr_request(request_id, status="downloading")
    service.queue[-1].external_request_id = "peer-1"
    stamp = (datetime.now(UTC) - timedelta(minutes=500)).isoformat(timespec="seconds")
    service.store.enqueue(QueueItem("Super Metroid", "snes", "Super Metroid (USA) (Other)", 0,
                                    "grabbed", release_id="other-1", at=stamp,
                                    external_request_id="peer-2"))
    service._download_liveness = lambda row: False

    assert service.retire_dead_downloads()["deferred"] == 1

    for request_id in ("peer-1", "peer-2"):
        assert service.store.get_seerr_request(request_id).status == "failed"


def test_an_import_that_keeps_the_wanted_entry_still_starts_the_count_again(tmp_path):
    """An update imported while its DLC stays wanted ends the run of deaths too."""
    service, _ = _dying_game(tmp_path)
    service.request("Super Metroid", "snes")
    for _ in range(ROMarr.MAX_IMMEDIATE_REPLACEMENTS):
        service.retire_dead_downloads()
    entry = wanted(service)
    service._note_import_success("Super Metroid", "snes")
    assert wanted(service) is entry  # the Wanted entry was not replaced

    out = service.retire_dead_downloads()

    assert out["regrabbed"] == 1 and out["deferred"] == 0


def test_the_import_path_ends_the_run_of_deaths():
    """The one place a queue item becomes imported also resets the count."""
    import inspect

    source = inspect.getsource(ROMarr)
    marker = 'queue_item.state = "imported" if all_ok else "import-failed"'
    block = source[source.index(marker):source.index(marker) + 400]
    assert "self._note_import_success(queue_item.game, queue_item.platform)" in block
