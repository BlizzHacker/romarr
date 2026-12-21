"""A request whose NZB the indexer refuses moves on to the next best release.

Sonarr and Radarr try the next release in the same pass when a grab fails
at the indexer (ProcessDownloadDecisions). A request here used to fail
outright, leaving the game to wait out its Wanted backoff while another
indexer had a copy it would have handed over.
"""

from __future__ import annotations

from dataclasses import replace

from romarr.app import ROMarr
from romarr.downloaders import SabConfig, SABnzbd
from romarr.platforms import resolve
from romarr.selection import Release, best_release
from romarr.store import SeerrRequest, Store
from tests._dl_fakes import Reply


class _Indexers:
    """Each indexer `n` answers NZB downloads with `statuses[n]` (200 when unlisted)."""

    def __init__(self, statuses, sab_accepts=True):
        self.statuses = statuses
        self.sab_accepts = sab_accepts
        self.fetches: list[int] = []

    def get(self, url, **kw):
        if url.startswith("http://sab"):
            return Reply({"status": True, "nzo_ids": ["SAB_url"]})
        indexer = int(url.split("/")[3])
        self.fetches.append(indexer)
        status = self.statuses.get(indexer, 200)
        if status != 200:
            return Reply(content=b"refused", status=status)
        return Reply(content=b'<?xml version="1.0"?><nzb xmlns="x"></nzb>')

    def post(self, url, **kw):
        if not self.sab_accepts:
            return Reply({"status": False, "error": "rejected"})
        return Reply({"status": True, "nzo_ids": [f"SAB_{len(self.fetches)}"]})


class _FakeProwlarr:
    """Prowlarr returning a fixed list of releases for any search."""

    def __init__(self, releases):
        self._releases = releases
        self._config = type("C", (), {"base_url": "http://prowlarr", "api_key": "k"})()

    def search(self, *a, **kw):
        return list(self._releases)


def _release(n, linked=True):
    """The same release on indexer `n`, its NZB behind Prowlarr download URL `n`."""
    return Release(title="Super Metroid (USA).smc", size=3_000_000, seeders=0,
                   categories=(1030,),
                   download_url=f"http://prowlarr:9696/{n}/download?apikey=SECRET" if linked else "",
                   protocol="usenet", indexer=f"Indexer {n}")


def _service(tmp_path, indexers, count=2):
    """ROMarr with SABnzbd and `count` indexers holding the same release."""
    releases = [_release(n) for n in range(1, count + 1)]
    assert best_release(releases, "Super Metroid", resolve("snes")) is releases[0]
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    service.prowlarr = _FakeProwlarr(releases)
    service.clients = [SABnzbd(SabConfig(base_url="http://sab:8080", api_key="k",
                                         category="roms"), indexers)]
    return service


def test_a_rate_limited_grab_falls_through_to_another_indexer(tmp_path):
    indexers = _Indexers({1: 429})
    service = _service(tmp_path, indexers)

    result = service.request("Super Metroid", "snes")

    assert result["ok"] is True
    assert indexers.fetches == [1, 2]
    # Activity shows both: the refusal and the grab that replaced it.
    assert [row.state for row in service.queue] == ["failed", "grabbed"]
    assert "HTTP 429" in service.queue[0].detail


def test_the_next_release_may_name_the_game_by_another_title(tmp_path):
    """The fall-through matches the game's other titles, as the first pick does."""
    indexers = _Indexers({1: 429})
    service = _service(tmp_path, indexers)
    other = Release(title="Space Hunter (Japan).smc", size=3_000_000, seeders=0,
                    categories=(1030,), download_url=_release(2).download_url,
                    protocol="usenet", indexer="Indexer 2")
    service.prowlarr = _FakeProwlarr([_release(1), other])
    service._title_aliases = lambda game, platform: ["Space Hunter"]

    result = service.request("Super Metroid", "snes")

    assert result["ok"] is True
    assert indexers.fetches == [1, 2]


def test_a_sweep_does_not_grab_the_game_while_the_request_tries_its_next_release(tmp_path):
    """The refusal puts the game on Wanted; the request still owns it meanwhile."""
    indexers = _Indexers({1: 429})
    service = _service(tmp_path, indexers)
    service._automatic_downloads_allowed = lambda: True
    sweeps = []

    class Pacer:
        calls = 0

        def wait(self, url):
            Pacer.calls += 1
            if Pacer.calls == 2:                  # between the two releases
                sweeps.append(service._automatic_grab(_release(2), "Super Metroid", "snes"))
            return 0.0

        def start(self, url):
            return 0.0

    service.grab_pacer = Pacer()

    assert service.request("Super Metroid", "snes")["ok"] is True
    assert sweeps and sweeps[0].get("skipped") is True
    assert indexers.fetches == [1, 2]
    # Released afterwards: the finished request holds nothing back.
    assert service._automatic_grab_reservations == set()


def test_a_gone_nzb_falls_through_to_the_next_release(tmp_path):
    indexers = _Indexers({1: 404})
    service = _service(tmp_path, indexers)

    assert service.request("Super Metroid", "snes")["ok"] is True
    assert indexers.fetches == [1, 2]


def test_a_gone_nzb_replaced_in_the_request_is_not_replaced_again(tmp_path):
    """The dead-download sweep must not search again for a game the request
    already replaced, even once the replacement has finished and imported."""
    indexers = _Indexers({1: 404})
    service = _service(tmp_path, indexers)
    assert service.request("Super Metroid", "snes")["ok"] is True
    service.queue[-1].state = "imported"

    swept = service.retire_dead_downloads()

    assert swept["regrabbed"] == 0
    assert indexers.fetches == [1, 2]


def test_the_fall_through_is_bounded(tmp_path):
    indexers = _Indexers({n: 429 for n in range(1, 7)})
    service = _service(tmp_path, indexers, count=6)

    result = service.request("Super Metroid", "snes")

    assert result["ok"] is False
    assert len(indexers.fetches) == ROMarr.MAX_GRAB_ATTEMPTS_PER_REQUEST


def _attempts(service):
    """The Wanted attempts counted for the game, 0 when it is not on Wanted."""
    return next((w.attempts for w in service.store.wanted if w.game == "Super Metroid"), 0)


def _watch_seerr(service):
    """Record every status the integration request is set to."""
    statuses: list[str] = []
    update = service.store.update_seerr_request

    def recording(request_id, **kw):
        statuses.append(kw.get("status"))
        return update(request_id, **kw)

    service.store.update_seerr_request = recording
    return statuses


def test_refusals_that_use_up_the_fall_through_count_one_wanted_attempt(tmp_path):
    """Refusals are the indexers' doing: one request is one attempt, not three."""
    indexers = _Indexers({n: 429 for n in range(1, 7)})
    service = _service(tmp_path, indexers, count=6)
    assert service.store.claim_seerr_request(
        SeerrRequest("peer-1", "snes", game="Super Metroid", status="searching"))
    statuses = _watch_seerr(service)

    assert service.request("Super Metroid", "snes", external_request_id="peer-1")["ok"] is False

    assert _attempts(service) == 1
    assert statuses.count("failed") == 1
    assert service.store.get_seerr_request("peer-1").status == "failed"


def test_a_request_can_be_cancelled_while_its_next_release_waits(tmp_path):
    """After a refusal the hand-off is over: a cancel during the next wait stands."""
    indexers = _Indexers({1: 429})
    service = _service(tmp_path, indexers)
    assert service.store.claim_seerr_request(
        SeerrRequest("peer-1", "snes", game="Super Metroid", status="searching"))
    answers = []

    class Pacer:
        def wait(self, url):
            if indexers.fetches:                  # the second release's wait
                answers.append(service.store.cancel_seerr_request("peer-1"))
            return 0.0

        def start(self, url):
            return 0.0

    service.grab_pacer = Pacer()

    result = service.request("Super Metroid", "snes", external_request_id="peer-1")

    assert answers == ["cancelled"]
    assert result == {"ok": False, "error": "the request was cancelled"}
    assert indexers.fetches == [1]
    assert service.store.get_seerr_request("peer-1").status == "cancelled"
    # The refusal still counts, so the Wanted sweep does not search straight away.
    assert _attempts(service) == 1


def test_the_refusal_counts_even_when_another_request_counts_the_game_meanwhile(tmp_path):
    """The attempt is settled from this request's own outcome, not a shared counter."""
    indexers = _Indexers({1: 429})
    service = _service(tmp_path, indexers)
    assert service.store.claim_seerr_request(
        SeerrRequest("peer-1", "snes", game="Super Metroid", status="searching"))

    class Pacer:
        def wait(self, url):
            if indexers.fetches:                  # the second release's wait
                service.store.note_failure("Super Metroid", "snes", "another request")
                service.store.cancel_seerr_request("peer-1")
            return 0.0

        def start(self, url):
            return 0.0

    service.grab_pacer = Pacer()

    service.request("Super Metroid", "snes", external_request_id="peer-1")

    assert _attempts(service) == 2


def test_a_restart_between_releases_settles_the_request(tmp_path):
    """Nothing resumes a request between a refused release and the next after a restart."""
    indexers = _Indexers({1: 429})
    service = _service(tmp_path, indexers)
    assert service.store.claim_seerr_request(
        SeerrRequest("peer-1", "snes", game="Super Metroid", status="searching"))

    class Stopped(Exception):
        """The process stopping during the next release's wait."""

    class Pacer:
        def wait(self, url):
            if indexers.fetches:
                raise Stopped
            return 0.0

        def start(self, url):
            return 0.0

    service.grab_pacer = Pacer()
    try:
        service.request("Super Metroid", "snes", external_request_id="peer-1")
    except Stopped:
        pass
    assert service.store.get_seerr_request("peer-1").status == "searching"

    restarted = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    restarted.store.recover_seerr_dispatches()

    request = restarted.store.get_seerr_request("peer-1")
    assert request.status == "failed" and "429" in request.error
    assert next(w.attempts for w in restarted.store.wanted if w.game == "Super Metroid") == 1


def test_a_restart_after_a_release_held_back_says_nothing_was_handed_off(tmp_path):
    """Held at the hand-off, the first release wrote no queue row: no hand-off to check."""
    indexers = _Indexers({})
    service = _service(tmp_path, indexers)
    assert service.store.claim_seerr_request(
        SeerrRequest("peer-1", "snes", game="Super Metroid", status="searching"))

    class Stopped(Exception):
        """The process stopping during the next release's wait."""

    calls = []

    class Pacer:
        def wait(self, url):
            calls.append(url)
            if len(calls) == 2:
                raise Stopped
            return 0.0

        def start(self, url):
            if len(calls) == 1:                   # its indexer started backing off
                service.indexer_status.record_failure("Indexer 1", retry_after=600)
            return 0.0

    service.grab_pacer = Pacer()
    try:
        service.request("Super Metroid", "snes", external_request_id="peer-1")
    except Stopped:
        pass
    assert indexers.fetches == []

    restarted = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    restarted.store.recover_seerr_dispatches()

    request = restarted.store.get_seerr_request("peer-1")
    assert request.status == "failed" and "nothing was handed off" in request.error
    assert restarted.store.cancel_seerr_request("peer-1") != "confirmation"
    assert next(w.attempts for w in restarted.store.wanted if w.game == "Super Metroid") == 1


def test_a_request_never_handed_off_is_left_for_the_peer(tmp_path):
    """Only a row dispatched before is settled; a plain searching row is as it was."""
    service = _service(tmp_path, _Indexers({}))
    assert service.store.claim_seerr_request(
        SeerrRequest("peer-1", "snes", game="Super Metroid", status="searching"))

    service.store.recover_seerr_dispatches()

    assert service.store.get_seerr_request("peer-1").status == "searching"


def test_a_cancel_stands_when_the_next_release_has_no_download_client(tmp_path, monkeypatch):
    """The next pick is a torrent and only SABnzbd is set up: its failure must not undo the cancel."""
    import romarr.app as app_module

    monkeypatch.setattr(app_module, "best_release", lambda releases, *a, **kw: (
        next((r for r in releases if r.protocol == "usenet"), releases[0] if releases else None)))
    indexers = _Indexers({1: 429})
    service = _service(tmp_path, indexers)
    torrent = replace(_release(2), protocol="torrent", seeders=1,
                      download_url="http://prowlarr:9696/2/download.torrent")
    service.prowlarr = _FakeProwlarr([_release(1), torrent])
    assert service.store.claim_seerr_request(
        SeerrRequest("peer-1", "snes", game="Super Metroid", status="searching"))
    answers = []

    class Pacer:
        def wait(self, url):
            if indexers.fetches:                  # the torrent's wait
                answers.append(service.store.cancel_seerr_request("peer-1"))
            return 0.0

        def start(self, url):
            return 0.0

    service.grab_pacer = Pacer()

    assert service.request("Super Metroid", "snes", external_request_id="peer-1")["ok"] is False

    assert answers == ["cancelled"]
    assert service.store.get_seerr_request("peer-1").status == "cancelled"
    assert _attempts(service) == 1                # counted once, by the failed torrent


def test_a_request_whose_next_release_stops_before_the_hand_off_fails(tmp_path):
    """Nothing else would settle it: the refusal counts and the request is failed."""
    indexers = _Indexers({1: 429})
    service = _service(tmp_path, indexers)
    assert service.store.claim_seerr_request(
        SeerrRequest("peer-1", "snes", game="Super Metroid", status="searching"))
    grab = service.grab
    calls = []

    def grabbing(pick, *a, **kw):
        calls.append(pick)
        if len(calls) == 1:
            return grab(pick, *a, **kw)
        return {"ok": False, "error": "stopped before the hand-off"}

    service.grab = grabbing

    assert service.request("Super Metroid", "snes", external_request_id="peer-1")["ok"] is False

    request = service.store.get_seerr_request("peer-1")
    assert (request.status, request.error) == ("failed", "stopped before the hand-off")
    assert _attempts(service) == 1


def test_refusals_with_no_release_left_count_one_wanted_attempt(tmp_path):
    indexers = _Indexers({1: 429, 2: 429})
    service = _service(tmp_path, indexers)

    assert service.request("Super Metroid", "snes")["ok"] is False

    assert indexers.fetches == [1, 2]
    assert _attempts(service) == 1


def test_a_refusal_the_fall_through_recovers_from_is_not_a_failure(tmp_path):
    """Neither the Wanted backoff nor the integration request sees the refused attempt."""
    indexers = _Indexers({1: 429})
    service = _service(tmp_path, indexers)
    assert service.store.claim_seerr_request(
        SeerrRequest("peer-1", "snes", game="Super Metroid", status="searching"))
    statuses = _watch_seerr(service)

    assert service.request("Super Metroid", "snes", external_request_id="peer-1")["ok"] is True

    assert _attempts(service) == 0
    assert "failed" not in statuses
    assert service.store.get_seerr_request("peer-1").status == "downloading"


def test_a_download_client_rejection_does_not_fall_through(tmp_path):
    """Only an indexer refusal moves on; the client saying no is not the indexer's doing."""
    indexers = _Indexers({}, sab_accepts=False)
    service = _service(tmp_path, indexers)

    assert service.request("Super Metroid", "snes")["ok"] is False
    assert indexers.fetches == [1]


def test_a_release_without_a_link_does_not_end_the_fall_through(tmp_path):
    """A linkless result ranked next is passed over for one that can be grabbed."""
    indexers = _Indexers({1: 429})
    service = _service(tmp_path, indexers)
    service.prowlarr = _FakeProwlarr([_release(1), _release(2, linked=False), _release(3)])

    assert service.request("Super Metroid", "snes")["ok"] is True
    assert indexers.fetches == [1, 3]


def test_recovery_does_not_read_an_earlier_attempt_as_the_handoff(tmp_path):
    """Killed after SABnzbd took the fallback grab but before ROMarr saved it,
    the request asks for the client to be checked; it does not report the
    first attempt's refusal as the outcome."""
    indexers = _Indexers({1: 429})
    service = _service(tmp_path, indexers)
    assert service.store.claim_seerr_request(
        SeerrRequest("peer-1", "snes", game="Super Metroid", status="searching"))
    enqueue = service.store.enqueue

    def killed_on_the_second_row(item):
        """Save the first attempt's row, then die before saving the next."""
        if service.queue:
            raise SystemExit("killed")
        enqueue(item)

    service.store.enqueue = killed_on_the_second_row
    try:
        service.request("Super Metroid", "snes", external_request_id="peer-1")
    except SystemExit:
        pass
    assert indexers.fetches == [1, 2]

    restarted = Store(service.store.path)
    restarted.recover_seerr_dispatches()

    row = restarted.get_seerr_request("peer-1")
    assert row.status == "failed"
    assert row.error.startswith("The server restarted during download handoff.")


def test_recovery_skips_every_earlier_attempt_not_just_the_newest(tmp_path):
    """Two refused attempts, the newest removed from the queue while the third
    is handed off, then killed before the third is saved: recovery still asks
    for the client to be checked instead of reporting the first refusal."""
    indexers = _Indexers({1: 429, 2: 429})
    service = _service(tmp_path, indexers, count=3)
    assert service.store.claim_seerr_request(
        SeerrRequest("peer-1", "snes", game="Super Metroid", status="searching"))
    enqueue = service.store.enqueue

    def removed_then_killed(item):
        """Save two attempts; on the third, drop the newest row and die."""
        if len(service.queue) == 2:
            service.store.queue.remove(service.queue[-1])
            service.store.save()
            raise SystemExit("killed")
        enqueue(item)

    service.store.enqueue = removed_then_killed
    try:
        service.request("Super Metroid", "snes", external_request_id="peer-1")
    except SystemExit:
        pass
    assert indexers.fetches == [1, 2, 3]

    restarted = Store(service.store.path)
    restarted.recover_seerr_dispatches()

    row = restarted.get_seerr_request("peer-1")
    assert row.status == "failed"
    assert row.error.startswith("The server restarted during download handoff.")


def test_recovery_still_reads_the_handoff_that_was_saved(tmp_path):
    """Killed after the fallback grab was saved, the request is downloading."""
    indexers = _Indexers({1: 429})
    service = _service(tmp_path, indexers)
    assert service.store.claim_seerr_request(
        SeerrRequest("peer-1", "snes", game="Super Metroid", status="searching"))
    update = service.store.update_seerr_request

    def killed_after_the_grab(request_id, **kw):
        """Die just before the request is marked downloading."""
        if kw.get("status") == "downloading":
            raise SystemExit("killed")
        return update(request_id, **kw)

    service.store.update_seerr_request = killed_after_the_grab
    try:
        service.request("Super Metroid", "snes", external_request_id="peer-1")
    except SystemExit:
        pass

    restarted = Store(service.store.path)
    restarted.recover_seerr_dispatches()

    assert restarted.get_seerr_request("peer-1").status == "downloading"
