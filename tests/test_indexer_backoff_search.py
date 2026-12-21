"""An indexer backing off is left out of searches and RSS, as Sonarr does it.

Sonarr leaves a blocked indexer out of RSS, automatic and interactive
searches. Prowlarr cannot do it for ROMarr: it redirects usenet downloads, so
it never sees an indexer refuse a grab. ROMarr asks Prowlarr for every other
indexer instead (indexerIds), and skips a directly configured indexer that is
backing off. See romarr/indexer_status.py for when an indexer backs off.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from romarr.app import ROMarr
from romarr.indexer_status import IndexerStatus
from romarr.indexers import Prowlarr, ProwlarrConfig
from tests._dl_fakes import Reply

CATALOG = [
    {"id": 1, "name": "Busy Indexer", "enable": True},
    {"id": 2, "name": "Other Indexer", "enable": True},
    {"id": 3, "name": "Switched Off", "enable": False},
]


class _Prowlarr:
    """A Prowlarr answering its indexer list and searches, remembering each call."""

    def __init__(self, catalog=None, catalog_status=200):
        self.catalog = CATALOG if catalog is None else catalog
        self.catalog_status = catalog_status
        self.urls: list[str] = []

    def get(self, url, **kw):
        self.urls.append(url)
        if "/api/v1/indexer" in url:
            return Reply(self.catalog, status=self.catalog_status)
        return Reply([])

    def searches(self) -> list[dict]:
        """The query of each search sent, parsed."""
        return [parse_qs(urlsplit(u).query) for u in self.urls if "/api/v1/search" in u]

    def catalog_reads(self) -> int:
        """How often the indexer list was asked for."""
        return sum("/api/v1/indexer" in u for u in self.urls)


def _client(session, indexer_ids=(), status=None):
    """A Prowlarr client on `session`, leaving out what `status` has backing off."""
    client = Prowlarr(ProwlarrConfig(base_url="http://prowlarr:9696", api_key="k",
                                     indexer_ids=indexer_ids), session=session)
    client.indexer_status = status if status is not None else IndexerStatus()
    return client


def test_a_backed_off_indexer_is_left_out_of_a_prowlarr_search():
    session = _Prowlarr()
    status = IndexerStatus()
    status.record_failure("busy indexer")

    _client(session, status=status).search("Super Metroid")

    # Both queries (game categories, then Other) ask only the indexer left;
    # a switched-off indexer is not added to the list.
    assert [q["indexerIds"] for q in session.searches()] == [["2"], ["2"]]


def test_with_nothing_backing_off_the_search_is_unchanged():
    before, after = _Prowlarr(), _Prowlarr()
    plain = Prowlarr(ProwlarrConfig(base_url="http://prowlarr:9696", api_key="k"),
                     session=before)

    plain.search("Super Metroid")
    _client(after).search("Super Metroid")

    assert after.urls == before.urls
    assert all("indexerIds" not in q for q in after.searches())


def test_a_chosen_set_of_indexers_only_loses_the_one_backing_off():
    session = _Prowlarr()
    status = IndexerStatus()
    status.record_failure("Busy Indexer")

    _client(session, indexer_ids=(1, 2, 9), status=status).search("Super Metroid")

    # 9 is not in Prowlarr's list: kept, as it was before.
    assert session.searches()[0]["indexerIds"] == ["2", "9"]


def test_an_indexer_backing_off_that_was_not_asked_changes_nothing():
    session = _Prowlarr()
    status = IndexerStatus()
    status.record_failure("Busy Indexer")

    _client(session, indexer_ids=(2,), status=status).search("Super Metroid")

    assert session.searches()[0]["indexerIds"] == ["2"]


def test_with_every_indexer_backing_off_prowlarr_is_not_searched():
    session = _Prowlarr()
    status = IndexerStatus()
    status.record_failure("Busy Indexer")
    status.record_failure("Other Indexer")

    assert _client(session, status=status).search("Super Metroid") == []
    assert session.searches() == []


def test_without_prowlarrs_indexer_list_the_search_is_unchanged():
    session = _Prowlarr(catalog_status=500)
    status = IndexerStatus()
    status.record_failure("Busy Indexer")

    _client(session, status=status).search("Super Metroid")

    assert [q.get("indexerIds") for q in session.searches()] == [None, None]


def test_a_failed_indexer_list_is_not_asked_for_again_at_once():
    """Every search would otherwise wait on Prowlarr's list again, one behind another."""
    session = _Prowlarr(catalog_status=500)
    status = IndexerStatus()
    status.record_failure("Busy Indexer")
    client = _client(session, status=status)
    plain = _Prowlarr(catalog_status=500)     # the reads a search makes anyway
    for term in ("Super Metroid", "Zelda"):
        _client(plain).search(term)

    client.search("Super Metroid")
    client.search("Zelda")

    assert session.catalog_reads() == plain.catalog_reads() + 1


def test_a_failed_indexer_list_is_asked_for_again_after_a_minute():
    session = _Prowlarr(catalog_status=500)
    status = IndexerStatus()
    status.record_failure("Busy Indexer", retry_after=3600)
    client = _client(session, status=status)
    client.search("Super Metroid")
    assert session.searches()[-1].get("indexerIds") is None

    client._catalog["at"] -= Prowlarr.CATALOG_RETRY + 1
    session.catalog_status = 200
    client.search("Zelda")

    assert session.searches()[-1]["indexerIds"] == ["2"]


def test_the_indexer_list_is_reused_between_searches():
    session = _Prowlarr()
    status = IndexerStatus()
    status.record_failure("Busy Indexer")
    client = _client(session, status=status)

    client.search("Super Metroid")
    reads = session.catalog_reads()
    client.search("Zelda")

    assert session.catalog_reads() == reads


# --- through ROMarr -----------------------------------------------------------

class _Direct:
    """A directly configured indexer counting the searches it gets."""

    def __init__(self, name):
        self.name = name
        self.terms: list[str] = []

    def search(self, term, *, limit=100):
        self.terms.append(term)
        return []


def _service(tmp_path):
    """ROMarr with two directly configured indexers and no Prowlarr."""
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    service.indexers = [_Direct("Busy Direct"), _Direct("Calm Direct")]
    return service


def test_romarr_hands_its_backoff_to_the_prowlarr_client(tmp_path):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    assert service.prowlarr.indexer_status is service.indexer_status

    service.store.put_item("indexers", {"type": "prowlarr", "name": "Prowlarr",
                                        "url": "http://prowlarr:9696", "api_key": "k"})
    service.reload_clients()

    assert service.prowlarr._config.base_url == "http://prowlarr:9696"
    assert service.prowlarr.indexer_status is service.indexer_status


def test_a_backed_off_direct_indexer_is_not_searched(tmp_path):
    service = _service(tmp_path)
    busy, calm = service.indexers
    service.indexer_status.record_failure("busy direct")

    service._search_releases("Super Metroid", None)

    assert busy.terms == []
    assert calm.terms == ["Super Metroid"]


def test_rss_does_not_read_a_backed_off_direct_indexer(tmp_path):
    service = _service(tmp_path)
    busy, calm = service.indexers
    service.indexer_status.record_failure("Busy Direct")
    service.store.want("Super Metroid", "snes")

    service.rss_sync()

    assert busy.terms == []
    assert calm.terms == [""]


def test_rss_skips_an_indexer_that_starts_backing_off_during_the_sweep(tmp_path):
    service = _service(tmp_path)
    busy = service.indexers[0]

    class Slow(_Direct):
        """A feed read during which the next indexer refuses a grab elsewhere."""

        def search(self, term, *, limit=100):
            service.indexer_status.record_failure("Busy Direct")
            return super().search(term, limit=limit)

    first = Slow("Calm Direct")
    service.indexers = [first, busy]
    service.store.want("Super Metroid", "snes")

    service.rss_sync()

    assert first.terms == [""]
    assert busy.terms == []


def test_the_search_page_and_api_say_which_indexers_were_left_out(tmp_path):
    service = _service(tmp_path)
    service.indexer_status.record_failure("Busy Direct", retry_after=600)

    page = service.candidates("Super Metroid", "snes")
    diagnostic = service.search("Super Metroid", "snes")

    assert page["backing_off"] == [{"indexer": "Busy Direct", "seconds": 600}]
    assert diagnostic["indexers"]["Busy Direct"] == {
        "found": 0, "kept": 0, "backing_off_seconds": 600}


def test_a_request_that_found_nothing_names_the_indexers_left_out(tmp_path):
    """"0 results" alone reads as nothing being out there."""
    service = _service(tmp_path)
    service.indexer_status.record_failure("Busy Direct", retry_after=600)

    result = service.request("Super Metroid", "snes")

    assert result["ok"] is False
    assert result["error"] == ("no usable release among 0 result(s); "
                               "left out while backing off: Busy Direct (10 min)")


def test_a_search_of_all_indexers_rereads_the_list_within_seconds():
    """The list stands in for Prowlarr's "all": an indexer added there is searched soon."""
    session = _Prowlarr(catalog=list(CATALOG))
    status = IndexerStatus()
    status.record_failure("Busy Indexer", retry_after=3600)
    client = _client(session, status=status)
    client.search("Super Metroid")

    session.catalog.append({"id": 4, "name": "New Indexer", "enable": True})
    client._catalog["at"] -= Prowlarr.CATALOG_TTL_ALL + 1
    client.search("Zelda")

    assert session.searches()[-1]["indexerIds"] == ["2", "4"]


def test_a_chosen_set_of_indexers_keeps_the_list_longer():
    session = _Prowlarr()
    status = IndexerStatus()
    status.record_failure("Busy Indexer", retry_after=3600)
    client = _client(session, indexer_ids=(1, 2), status=status)
    client.search("Super Metroid")
    reads = session.catalog_reads()

    client._catalog["at"] -= Prowlarr.CATALOG_TTL_ALL + 1
    client.search("Zelda")

    assert session.catalog_reads() == reads


def test_the_client_says_which_indexers_its_search_left_out():
    session = _Prowlarr()
    status = IndexerStatus()
    status.record_failure("Busy Indexer", retry_after=600)
    client = _client(session, status=status)

    client.search("Super Metroid")

    assert list(client.left_out) == ["Busy Indexer"]
    assert 599 < client.left_out["Busy Indexer"] <= 600


def test_without_the_list_nothing_is_said_to_be_left_out():
    """Prowlarr asked every indexer, the one backing off included."""
    session = _Prowlarr(catalog_status=500)
    status = IndexerStatus()
    status.record_failure("Busy Indexer", retry_after=600)
    client = _client(session, status=status)

    client.search("Super Metroid")

    assert client.left_out == {}


def _prowlarr_service(tmp_path, session):
    """ROMarr whose Prowlarr is `session`, with no direct indexers."""
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    client = Prowlarr(ProwlarrConfig(base_url="http://prowlarr:9696", api_key="k"),
                      session=session)
    client.indexer_status = service.indexer_status
    service.prowlarr = client
    service.indexers = []
    return service


def test_the_search_page_reports_what_this_search_left_out(tmp_path):
    session = _Prowlarr()
    service = _prowlarr_service(tmp_path, session)
    service.indexer_status.record_failure("Busy Indexer", retry_after=600)

    page = service.candidates("Super Metroid", "snes")

    assert page["backing_off"] == [{"indexer": "Busy Indexer", "seconds": 600}]


def test_an_indexer_prowlarr_still_asked_is_not_reported_left_out(tmp_path):
    """Without Prowlarr's list the search reached every indexer: no "left out" note."""
    session = _Prowlarr(catalog_status=500)
    service = _prowlarr_service(tmp_path, session)
    service.indexer_status.record_failure("Busy Indexer", retry_after=600)

    page = service.candidates("Super Metroid", "snes")
    result = service.request("Super Metroid", "snes")

    assert page["backing_off"] == []
    assert "left out" not in result["error"]


def test_an_indexer_left_out_is_reported_even_if_its_backoff_ends_before_the_answer(tmp_path):
    class _Recovering(_Prowlarr):
        """Prowlarr whose searches take long enough for the backoff to end."""

        def get(self, url, **kw):
            if "/api/v1/search" in url:
                service.indexer_status.record_success("Busy Indexer")
            return super().get(url, **kw)

    session = _Recovering()
    service = _prowlarr_service(tmp_path, session)
    service.indexer_status.record_failure("Busy Indexer", retry_after=600)

    page = service.candidates("Super Metroid", "snes")

    assert [row["indexer"] for row in page["backing_off"]] == ["Busy Indexer"]
    assert service.indexer_status.blocked() == {}
