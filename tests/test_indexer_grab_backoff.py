"""An indexer that refuses a grab is backed off, the way Sonarr and Radarr do it.

Without this, an indexer whose grab quota is used up stays the best pick: each
request and each RSS sweep picks its release again and gets the same 429. The
rules follow Sonarr's ProviderStatusServiceBase/EscalationBackOff (see
romarr/indexer_status.py). The search side has its own 429 cooldown, covered
by test_indexer_backoff.py.
"""

from __future__ import annotations

import pytest
import requests

from romarr.app import ROMarr
from romarr.downloaders import SabConfig, SABnzbd
from romarr.indexer_status import PERIODS, IndexerStatus
from romarr.platforms import resolve
from romarr.selection import Release, best_release
from tests._dl_fakes import Reply


class _Clock:
    """A monotonic clock the test moves by hand."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _status():
    """An IndexerStatus on a hand-moved clock."""
    clock = _Clock()
    return IndexerStatus(clock=clock), clock


# --- the rules ----------------------------------------------------------------

def test_failures_climb_the_ladder_like_sonarr():
    status, _ = _status()
    # The first failure sets level 1 without escalating; each later one climbs.
    assert [status.record_failure("Busy") for _ in range(4)] == [
        PERIODS[1], PERIODS[2], PERIODS[3], PERIODS[4]]


def test_the_ladder_stops_at_a_day():
    status, _ = _status()
    for _ in range(30):
        last = status.record_failure("Busy")
    assert last == PERIODS[-1] == 86400


def test_retry_after_is_used_as_given_and_does_not_climb():
    status, clock = _status()
    assert status.record_failure("Busy", retry_after=90) == 90
    clock.now += 90
    assert status.record_failure("Busy", retry_after=7200) == 7200
    clock.now += 7200
    # Still level 1: the next failure without a Retry-After climbs to level 2.
    assert status.record_failure("Busy") == PERIODS[2]


def test_a_shorter_retry_after_does_not_cut_a_longer_wait_short():
    """Overlapping requests can answer out of order; the longer wait stands."""
    status, clock = _status()
    for _ in range(6):
        status.record_failure("Busy")          # level 6: three hours
    clock.now += 60
    assert status.record_failure("Busy", retry_after=5) == PERIODS[6] - 60
    assert status.blocked_for("Busy") == PERIODS[6] - 60


def test_a_refusal_without_retry_after_keeps_a_longer_requested_wait():
    status, clock = _status()
    status.record_failure("Busy", retry_after=3600)
    clock.now += 60
    # Escalates to level 2 (5 minutes), but the indexer asked for an hour.
    assert status.record_failure("Busy") == 3540
    assert status.blocked_for("Busy") == 3540
    # A shorter new Retry-After does not cut it short either.
    assert status.record_failure("Busy", retry_after=90) == 3540


def test_a_backoff_ends():
    status, clock = _status()
    status.record_failure("Busy")
    assert status.blocked_for("busy") == PERIODS[1]
    clock.now += PERIODS[1]
    assert status.blocked_for("Busy") == 0


def test_success_steps_down_and_lifts_the_backoff():
    status, _ = _status()
    for _ in range(3):
        status.record_failure("Busy")
    status.record_success("Busy")
    assert status.blocked_for("Busy") == 0
    # Level 3 stepped down to 2: the next failure climbs back to 3.
    assert status.record_failure("Busy") == PERIODS[3]


def test_a_success_older_than_the_latest_refusal_is_ignored():
    """Two grabs overlap: the one that began first succeeds after the other was refused."""
    status, clock = _status()
    started = status.now()
    clock.now += 5
    status.record_failure("Busy")
    status.record_success("Busy", since=started)
    assert status.blocked_for("Busy") == PERIODS[1]


def test_a_success_begun_at_the_same_clock_reading_as_the_refusal_is_ignored():
    """A coarse monotonic clock can read the same for both: the refusal stands."""
    status, _ = _status()
    started = status.now()
    status.record_failure("Busy")
    status.record_success("Busy", since=started)
    assert status.blocked_for("Busy") == PERIODS[1]


def test_a_success_begun_after_the_refusal_still_counts():
    status, clock = _status()
    status.record_failure("Busy")
    clock.now += PERIODS[1]
    status.record_success("Busy", since=status.now())
    assert status.blocked_for("Busy") == 0
    assert status.record_failure("Busy") == PERIODS[1]


def test_an_unnamed_indexer_is_never_backed_off():
    status, _ = _status()
    assert status.record_failure("") == 0
    assert status.blocked_for("") == 0


def test_available_leaves_out_backed_off_indexers_only():
    status, _ = _status()
    status.record_failure("Busy")
    releases = [_release("Busy", 1), _release("Other", 2), _release("Busy", 3)]
    assert [r.indexer for r in status.available(releases)] == ["Other"]


# --- through a request ----------------------------------------------------------

class _Indexers:
    """Indexer 1 answers every NZB download with `status`; indexer 2 serves it."""

    def __init__(self, status=429, headers=None):
        self.status = status
        self.headers = headers or {}
        self.fetches: list[int] = []
        self.uploads = 0

    def get(self, url, **kw):
        if url.startswith("http://sab"):
            return Reply({"status": True, "nzo_ids": ["SAB_url"]})
        indexer = int(url.split("/")[3])
        self.fetches.append(indexer)
        if indexer == 1 and self.status != 200:
            return Reply(content=b"Too Many Requests", status=self.status, headers=self.headers)
        return Reply(content=b'<?xml version="1.0"?><nzb xmlns="x"></nzb>')

    def post(self, url, **kw):
        self.uploads += 1
        return Reply({"status": True, "nzo_ids": [f"SAB_{self.uploads}"]})


def _release(indexer, n, title="Super Metroid (USA).smc"):
    """A usenet release from `indexer`, its NZB behind Prowlarr download URL `n`."""
    return Release(title=title, size=3_000_000, seeders=0, categories=(1030,),
                   download_url=f"http://prowlarr:9696/{n}/download?apikey=SECRET",
                   protocol="usenet", indexer=indexer)


class _FakeProwlarr:
    """Prowlarr returning a fixed list of releases for any search."""

    def __init__(self, releases):
        self._releases = releases
        self._config = type("C", (), {"base_url": "http://prowlarr", "api_key": "k"})()

    def search(self, *a, **kw):
        return list(self._releases)


def _service(tmp_path, indexers):
    """ROMarr with SABnzbd and two indexers holding the same release."""
    releases = [_release("Busy Indexer", 1), _release("Other Indexer", 2)]
    # The busy indexer's copy is the one the scorer prefers.
    assert best_release(releases, "Super Metroid", resolve("snes")) is releases[0]
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    service.prowlarr = _FakeProwlarr(releases)
    service.clients = [SABnzbd(SabConfig(base_url="http://sab:8080", api_key="k",
                                         category="roms"), indexers)]
    return service


def test_a_refusing_indexer_is_skipped_by_the_next_request(tmp_path):
    indexers = _Indexers(429)
    service = _service(tmp_path, indexers)
    both = service.prowlarr
    service.prowlarr = _FakeProwlarr([_release("Busy Indexer", 1)])

    first = service.request("Super Metroid", "snes")
    assert first["ok"] is False and "HTTP 429" in first["error"]
    assert service.indexer_status.blocked_for("Busy Indexer") > 0

    # The busy indexer's copy is still the best scored, but it is not picked.
    service.prowlarr = both
    second = service.request("Super Metroid", "snes")
    assert second["ok"] is True
    assert indexers.fetches == [1, 2]


def test_no_request_reaches_the_indexer_while_it_backs_off(tmp_path):
    indexers = _Indexers(429)
    service = _service(tmp_path, indexers)
    service.prowlarr = _FakeProwlarr([_release("Busy Indexer", 1)])

    for _ in range(5):
        assert service.request("Super Metroid", "snes")["ok"] is False

    assert indexers.fetches == [1]
    assert "backing off" in service.queue[-1].detail


def test_the_indexers_retry_after_is_honoured(tmp_path):
    service = _service(tmp_path, _Indexers(429, headers={"Retry-After": "3600"}))
    service.request("Super Metroid", "snes")
    assert 3590 < service.indexer_status.blocked_for("Busy Indexer") <= 3600


@pytest.mark.parametrize("status", [404, 410])
def test_a_gone_nzb_does_not_back_the_indexer_off(tmp_path, status):
    service = _service(tmp_path, _Indexers(status))
    service.request("Super Metroid", "snes")
    assert service.indexer_status.blocked_for("Busy Indexer") == 0


def test_a_successful_grab_steps_the_indexer_down(tmp_path):
    indexers = _Indexers(200)
    service = _service(tmp_path, indexers)
    service.indexer_status, clock = _status()
    service.indexer_status.record_failure("Busy Indexer")
    clock.now += PERIODS[1]  # the backoff is over

    assert service.request("Super Metroid", "snes")["ok"] is True
    assert indexers.fetches == [1]
    # Back at level 0: the next failure is a first failure again.
    assert service.indexer_status.record_failure("Busy Indexer") == PERIODS[1]


def test_a_refusal_during_a_slower_grab_keeps_its_backoff(tmp_path):
    """Another grab is refused while this one's NZB is still being uploaded."""
    indexers = _Indexers(200)
    service = _service(tmp_path, indexers)
    service.indexer_status, clock = _status()
    upload = indexers.post

    def refused_meanwhile(url, **kw):
        clock.now += 1
        service.indexer_status.record_failure("Busy Indexer")
        return upload(url, **kw)

    indexers.post = refused_meanwhile
    assert service.request("Super Metroid", "snes")["ok"] is True
    assert indexers.fetches == [1]
    assert service.indexer_status.blocked_for("Busy Indexer") == PERIODS[1]


def test_a_fetched_nzb_steps_the_indexer_down_even_if_sabnzbd_rejects_it(tmp_path):
    """The indexer served the NZB; the download client's answer is about the upload."""
    indexers = _Indexers(200)
    service = _service(tmp_path, indexers)
    service.indexer_status, clock = _status()
    service.indexer_status.record_failure("Busy Indexer")
    service.indexer_status.record_failure("Busy Indexer")  # level 2
    clock.now += PERIODS[2]
    indexers.post = lambda url, **kw: Reply({"status": False, "error": "rejected"})

    assert service.request("Super Metroid", "snes")["ok"] is False
    assert indexers.fetches == [1]
    # Level 2 stepped down to 1: the next failure climbs to level 2 again.
    assert service.indexer_status.record_failure("Busy Indexer") == PERIODS[2]


def test_a_url_handed_to_sabnzbd_is_not_a_success(tmp_path):
    """Only an NZB ROMarr fetched shows the indexer is serving them again."""
    indexers = _Indexers(200)
    service = _service(tmp_path, indexers)
    service.indexer_status, clock = _status()
    service.indexer_status.record_failure("Busy Indexer")
    service.indexer_status.record_failure("Busy Indexer")  # level 2
    clock.now += PERIODS[2]

    def unreachable(url, **kw):
        if url.startswith("http://sab"):
            return Reply({"status": True, "nzo_ids": ["SAB_url"]})
        raise requests.ConnectionError()

    indexers.get = unreachable
    assert service.request("Super Metroid", "snes")["ok"] is True
    # Still level 2: the next failure climbs to level 3.
    assert service.indexer_status.record_failure("Busy Indexer") == PERIODS[3]


def test_a_release_chosen_by_hand_is_still_sent(tmp_path):
    indexers = _Indexers(429)
    service = _service(tmp_path, indexers)
    service.indexer_status.record_failure("Busy Indexer")

    service.grab(_release("Busy Indexer", 1), "Super Metroid", "snes", manual=True)

    assert indexers.fetches == [1]


def test_rss_skips_a_backed_off_indexer(tmp_path):
    indexers = _Indexers(429)
    service = _service(tmp_path, indexers)
    service.indexer_status.record_failure("Busy Indexer")
    service.store.want("Super Metroid", "snes")

    message = service.rss_sync()

    assert "grabbed 1" in message
    assert indexers.fetches == [2]


def test_search_picks_like_a_request_and_reports_the_backoff(tmp_path):
    service = _service(tmp_path, _Indexers(429))
    service.indexer_status.record_failure("Busy Indexer")

    found = service.search("Super Metroid", "snes")

    assert found["best"]["indexer"] == "Other Indexer"
    assert 55 < found["indexers"]["Busy Indexer"]["backing_off_seconds"] <= PERIODS[1]
    assert "backing_off_seconds" not in found["indexers"]["Other Indexer"]


# --- across a restart -------------------------------------------------------------

class _Wall:
    """A wall clock the test moves by hand, separate from the monotonic one."""

    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


def test_a_snapshot_restores_the_level_and_the_time_left():
    status, _ = _status()
    wall = _Wall()
    status._wall = wall
    status.record_failure("Busy")
    status.record_failure("Busy")  # level 2: five minutes
    saved = status.snapshot()

    # A new process: another monotonic origin, thirty seconds later.
    restored, later = _status()
    later.now = 50.0
    wall.now += 30
    restored._wall = wall
    restored.restore(saved)

    assert restored.blocked_for("Busy") == PERIODS[2] - 30
    assert restored.record_failure("Busy") == PERIODS[3]


def test_an_expired_backoff_keeps_its_level_but_not_its_wait():
    status, _ = _status()
    status.restore({"busy": {"level": 3, "until": 0}})
    assert status.blocked_for("Busy") == 0
    assert status.record_failure("Busy") == PERIODS[4]


def test_a_saved_state_is_never_trusted_beyond_the_longest_backoff():
    status, _ = _status()
    wall = _Wall()
    status._wall = wall
    status.restore({
        "far": {"level": 99, "until": wall.now + 10 * 86400},
        "bad": {"level": "x", "until": 5},
        "nan": {"level": 1, "until": "nan"},
        "": {"level": 1, "until": wall.now + 60},
        "x" * 201: {"level": 1, "until": wall.now + 60},
        "list": [1, 2],
    })
    assert status.blocked_for("far") == PERIODS[-1]
    assert status.snapshot().keys() == {"far"}
    assert status.snapshot()["far"]["level"] == len(PERIODS) - 1
    status.restore(["not", "a", "dict"])


def test_a_backoff_survives_a_restart(tmp_path):
    indexers = _Indexers(429, headers={"Retry-After": "3600"})
    service = _service(tmp_path, indexers)
    service.prowlarr = _FakeProwlarr([_release("Busy Indexer", 1)])
    assert service.request("Super Metroid", "snes")["ok"] is False

    restarted = _service(tmp_path, indexers)

    assert 3500 < restarted.indexer_status.blocked_for("Busy Indexer") <= 3600
    assert restarted.request("Super Metroid", "snes")["ok"] is True
    assert indexers.fetches == [1, 2]


def test_what_restore_skipped_is_not_saved_back(tmp_path):
    """A malformed saved entry is dropped at startup, not carried into the next save."""
    import json
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"indexer_backoff": {
        "busy indexer": {"name": "Busy Indexer", "level": 2, "until": 2e12},
        "junk": "not a row", "x" * 500: {"level": 1, "until": 2e12}}}))

    service = _service(tmp_path, _Indexers(200))

    assert service.store.indexer_backoff.keys() == {"busy indexer"}
    service.store.save()
    assert json.loads(path.read_text())["indexer_backoff"].keys() == {"busy indexer"}


def test_a_recovered_indexer_is_dropped_from_the_saved_state(tmp_path):
    service = _service(tmp_path, _Indexers(200))
    service.indexer_status.record_failure("Busy Indexer")
    assert "busy indexer" in service.store.indexer_backoff

    service.indexer_status.record_success("Busy Indexer")

    assert service.store.indexer_backoff == {}
    assert "indexer_backoff" not in (tmp_path / "s.json").read_text()
    assert "indexer_backoff" not in service.store.settings
