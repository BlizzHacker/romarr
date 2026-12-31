"""A directly configured indexer whose search fails backs off, as in Sonarr.

Sonarr counts a failed search against the indexer, on the same ladder as a
refused grab: a 429 or a Newznab "request limit" answer for its Retry-After,
any other HTTP error or a timeout one step up, and a connection that never
opened without climbing. A search that works steps it back down. Searches
through Prowlarr are Prowlarr's to count: it backs off its own indexers.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
import requests

from romarr.app import ROMarr
from romarr.indexer_status import PERIODS
from romarr.indexers import IndexerBackoff, IndexerRefused, Torznab, TorznabConfig
from tests._dl_fakes import Reply


class _Failing:
    """A directly configured indexer whose search raises `error`."""

    def __init__(self, name, error=None):
        self.name = name
        self.error = error
        self.terms: list[str] = []

    def search(self, term, *, limit=100):
        self.terms.append(term)
        if self.error is not None:
            raise self.error
        return []


def _romarr(tmp_path):
    """ROMarr whose indexer backoff runs on a clock that stands still."""
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    service.indexer_status._clock = lambda: 1000.0
    return service


def _service(tmp_path, error):
    """ROMarr with one failing direct indexer."""
    service = _romarr(tmp_path)
    service.indexers = [_Failing("Direct", error)]
    return service


def _http_error(status):
    """The error raise_for_status gives for `status`."""
    return requests.HTTPError(response=Reply(status=status))


@pytest.mark.parametrize("error", [_http_error(503), _http_error(403), requests.Timeout()])
def test_a_failed_search_backs_the_indexer_off(tmp_path, error):
    service = _service(tmp_path, error)

    service._search_releases("Super Metroid", None)
    service._search_releases("Zelda", None)

    assert service.indexer_status.blocked_for("Direct") == PERIODS[1]
    assert service.indexers[0].terms == ["Super Metroid"]


def test_a_rate_limited_search_waits_for_what_the_indexer_asked(tmp_path):
    service = _service(tmp_path, IndexerBackoff(900))

    service._search_releases("Super Metroid", None)

    assert service.indexer_status.blocked_for("Direct") == 900


def test_a_search_romarrs_own_cooldown_held_back_is_not_counted(tmp_path):
    """The 429 cooldown answered without asking the indexer: nothing to hold against it."""
    service = _service(tmp_path, IndexerBackoff(30, sent=False))

    service._search_releases("Super Metroid", None)

    assert service.indexer_status.blocked() == {}


def _rate_limited(headers=None):
    """A direct indexer answering every search with HTTP 429."""

    class Session:
        def get(self, url, **kw):
            return Reply(status=429, headers=headers or {})

    return Torznab(TorznabConfig(name="Direct", base_url="http://indexer/api", api_key="k"),
                   session=Session())


def test_a_429_without_retry_after_climbs_the_ladder(tmp_path):
    """ROMarr's own 429 fallback wait is not the indexer's Retry-After."""
    service = _romarr(tmp_path)
    service.indexers = [_rate_limited()]
    status = service.indexer_status

    service._search_releases("Super Metroid", None)
    assert status.blocked_for("Direct") == PERIODS[1]
    status._status["direct"] = (1, 0.0)              # the wait is over
    service.indexers[0]._requests._until = 0.0       # and so is the client's cooldown
    service._search_releases("Super Metroid", None)

    assert status.blocked_for("Direct") == PERIODS[2]


def test_a_429_with_retry_after_waits_for_it(tmp_path):
    service = _romarr(tmp_path)
    service.indexers = [_rate_limited({"Retry-After": "1800"})]

    service._search_releases("Super Metroid", None)

    assert service.indexer_status.blocked_for("Direct") == 1800


class _Platform:
    """Enough of a platform for a two-term search."""

    name = "Super Nintendo"
    slug = "snes"


def test_both_terms_failing_at_once_count_once(tmp_path):
    """A platform search sends two terms at once; one outage is one failure."""
    both_in_flight = threading.Barrier(2, timeout=5)

    class Overlapping(_Failing):
        def search(self, term, *, limit=100):
            self.terms.append(term)
            both_in_flight.wait()
            raise _http_error(503)

    service = _romarr(tmp_path)
    service.indexers = [Overlapping("Direct")]

    service._search_releases("Super Metroid", _Platform())

    assert len(service.indexers[0].terms) == 2
    assert service.indexer_status.blocked_for("Direct") == PERIODS[1]


def test_the_second_term_is_not_sent_after_the_first_failed(tmp_path, monkeypatch):
    """Once one term has failed on an indexer, the other term of that search skips it."""
    noted = threading.Event()
    qualified_submitted = threading.Event()

    service = _romarr(tmp_path)
    service.prowlarr = _Failing("Prowlarr")
    direct = _Failing("Direct", _http_error(503))
    service.indexers = [direct]
    original = service._note_indexer_search

    def note(*args, **kw):
        original(*args, **kw)
        noted.set()

    class OrderedExecutor(ThreadPoolExecutor):
        """Let the bare-title failure be recorded before submitting the direct second term."""

        def submit(self, fn, /, *args, **kwargs):
            # Each indexer now has its own task; delaying Prowlarr cannot
            # order a direct indexer's two requests.
            if args == ("Super Metroid Super Nintendo", "Direct", direct):
                assert noted.wait(5), "The first direct search did not record its failure"
                qualified_submitted.set()
            return super().submit(fn, *args, **kwargs)

    monkeypatch.setattr("romarr.app.ThreadPoolExecutor", OrderedExecutor)
    service._note_indexer_search = note
    service._search_releases("Super Metroid", _Platform())

    assert qualified_submitted.is_set()
    assert direct.terms == ["Super Metroid"]
    assert service.indexer_status.blocked_for("Direct") == PERIODS[1]


def test_a_connection_that_never_opened_does_not_climb(tmp_path):
    service = _service(tmp_path, requests.ConnectionError())

    for _ in range(3):
        service._search_releases("Super Metroid", None)
        service.indexer_status._status["direct"] = (
            service.indexer_status._status["direct"][0], 0.0)  # the wait is over

    assert service.indexer_status.record_failure("Direct") == PERIODS[2]


def test_a_fault_in_romarr_itself_is_not_held_against_the_indexer(tmp_path):
    service = _service(tmp_path, ValueError("parser bug"))

    service._search_releases("Super Metroid", None)

    assert service.indexer_status.blocked_for("Direct") == 0


def test_a_working_search_steps_the_indexer_down(tmp_path):
    service = _service(tmp_path, None)
    status = service.indexer_status
    status.record_failure("Direct", kind="search")
    status.record_failure("Direct", kind="search")   # two failed searches: level 2
    status._status["direct"] = (2, 0.0)       # the wait is over
    status._clock = lambda: 1001.0            # and the search begins after it

    service._search_releases("Super Metroid", None)

    # Level 1 now: the next failure is the second step again.
    assert status.record_failure("Direct") == PERIODS[2]


def test_a_working_search_does_not_lift_a_refused_grab(tmp_path):
    """An indexer at its grab limit still answers searches; they must not reset its ladder."""
    service = _service(tmp_path, None)
    status = service.indexer_status
    status.record_failure("Direct")
    status.record_failure("Direct")          # two refused grabs: level 2
    status._status["direct"] = (2, 0.0)       # the wait is over

    service._search_releases("Super Metroid", None)

    assert status.record_failure("Direct") == PERIODS[3]


def _moving_status():
    """An IndexerStatus on a clock the test moves, and that clock."""
    from romarr.indexer_status import IndexerStatus

    now = [1000.0]
    status = IndexerStatus()
    status._clock = lambda: now[0]
    return status, now


def test_a_search_failing_after_a_refused_grab_keeps_the_grab_on_record():
    """Searches working again do not lift a refused grab a failed search came after."""
    status, now = _moving_status()
    status.record_failure("Direct")                         # a refused grab: level 1
    now[0] += PERIODS[1] + 1
    status.record_failure("Direct", kind="search")          # then a failed search: level 2
    now[0] += PERIODS[2] + 1

    status.record_success("Direct", since=status.now(), kind="search")

    assert status.record_failure("Direct") == PERIODS[3]   # still at level 2


def test_after_a_grab_goes_through_searches_recover_on_their_own_again():
    status, now = _moving_status()
    status.record_failure("Direct")                         # a refused grab: level 1
    now[0] += PERIODS[1] + 1
    status.record_failure("Direct", kind="search")          # level 2
    now[0] += PERIODS[2] + 1
    status.record_success("Direct", since=status.now())     # a grab goes through: level 1
    now[0] += 1
    status.record_failure("Direct", kind="search")          # a search fails: level 2
    now[0] += PERIODS[2] + 1

    status.record_success("Direct", since=status.now(), kind="search")

    assert status.record_failure("Direct", kind="search") == PERIODS[2]


def test_what_was_refused_survives_a_restart():
    """A saved search failure can still be lifted by a working search after a restart."""
    from romarr.indexer_status import IndexerStatus

    before = IndexerStatus(clock=lambda: 1000.0, wall=lambda: 5000.0)
    before.record_failure("Searched", kind="search")
    before.record_failure("Grabbed")
    after = IndexerStatus(clock=lambda: 9000.0, wall=lambda: 5000.0)
    after.restore(before.snapshot())

    after.record_success("Searched", kind="search")
    after.record_success("Grabbed", kind="search")

    assert after.snapshot().keys() == {"grabbed"}


def test_a_search_failures_retry_after_is_honoured(tmp_path):
    """A 503 with Retry-After waits as long as the indexer asked, as a grab does."""
    error = requests.HTTPError(response=Reply(status=503, headers={"Retry-After": "3600"}))
    service = _service(tmp_path, error)

    service._search_releases("Super Metroid", None)

    assert service.indexer_status.blocked_for("Direct") == 3600


def test_an_rss_read_that_fails_counts_too(tmp_path):
    service = _service(tmp_path, _http_error(502))
    service.store.want("Super Metroid", "snes")

    service.rss_sync()

    assert service.indexer_status.blocked_for("Direct") == PERIODS[1]


def test_a_prowlarr_failure_is_not_counted_against_any_indexer(tmp_path):
    service = _romarr(tmp_path)
    service.indexers = []

    class Down:
        """Prowlarr itself answering 503."""

        _config = type("C", (), {"base_url": "http://prowlarr", "api_key": "k"})()

        def search(self, *a, **kw):
            raise _http_error(503)

    service.prowlarr = Down()
    service._search_releases("Super Metroid", None)

    assert service.indexer_status.blocked() == {}


# --- a Newznab error document in place of results -------------------------------

def _newznab(body, headers=None):
    """A direct Newznab indexer answering every search with `body`."""

    class Session:
        def get(self, url, **kw):
            return Reply(text=body, headers=headers or {})

    return Torznab(TorznabConfig(name="Direct", base_url="http://indexer/api", api_key="k"),
                   session=Session())


def test_a_search_answered_with_a_newznab_error_is_a_refusal():
    indexer = _newznab('<?xml version="1.0"?><error code="500" description="Request limit reached"/>',
                       headers={"Retry-After": "1800"})

    with pytest.raises(IndexerRefused) as refused:
        indexer.search("Super Metroid")

    assert refused.value.retry_after == 1800


def test_a_newznab_error_without_retry_after_still_fails_the_search():
    indexer = _newznab('<?xml version="1.0"?><error code="100" description="Incorrect user credentials"/>')

    with pytest.raises(IndexerRefused) as refused:
        indexer.search("Super Metroid")

    assert refused.value.retry_after is None
    assert isinstance(refused.value, requests.RequestException)


def test_an_empty_newznab_feed_is_still_an_empty_search():
    indexer = _newznab('<?xml version="1.0"?><rss><channel></channel></rss>')

    assert indexer.search("Super Metroid") == []


def test_a_newznab_error_backs_the_indexer_off_through_romarr(tmp_path):
    service = _romarr(tmp_path)
    service.indexers = [_newznab('<?xml version="1.0"?><error code="501" description="Download limit"/>',
                                 headers={"Retry-After": "1200"})]

    service._search_releases("Super Metroid", None)

    assert service.indexer_status.blocked_for("Direct") == 1200


# --- what a failed search logs ----------------------------------------------------

def test_a_failed_search_does_not_log_the_indexers_api_key(tmp_path, caplog):
    """requests names the URL in its errors, and a Torznab URL carries the key."""

    class Session:
        def get(self, url, **kw):
            raise requests.ConnectionError(f"Max retries exceeded with url: {url}")

    service = _romarr(tmp_path)
    service.indexers = [Torznab(TorznabConfig(name="Direct", base_url="http://indexer/api",
                                              api_key="SECRETKEY"), session=Session())]

    with caplog.at_level("WARNING"):
        service._search_releases("Super Metroid", None)
        service.candidates("Super Metroid", "snes")

    assert "Direct search failed" in caplog.text
    assert "SECRETKEY" not in caplog.text


def test_an_http_error_is_logged_by_its_status():
    from romarr.app import loggable_search_error

    error = requests.HTTPError("503 Server Error for url: http://indexer/api?apikey=SECRETKEY",
                               response=Reply(status=503))

    assert loggable_search_error(error) == "HTTPError (HTTP 503)"
    assert loggable_search_error(IndexerBackoff(60)) == "indexer rate limited; retry in 60 seconds"
