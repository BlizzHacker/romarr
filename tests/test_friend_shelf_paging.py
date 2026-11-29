"""A friend's whole shelf, under one name per platform (issue #324 follow-ups).

The live failure: a library of 82,789 games reached friends as its first 5,000
rows -- four platforms -- and a server with a folder library and a RomM
library shared `3ds` and `Nintendo 3DS` as two consoles.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from http.server import ThreadingHTTPServer

from romarr.app import ROMarr, make_handler
from romarr.federation import Federation, Peer


@dataclass
class G:
    name: str
    platform: str = ""
    year: int = 0
    verified: bool = False


def confirmed(**kw):
    return Peer(peer_id="p", name="friend", token="t", confirmed=True,
                **{"scope": "all", **kw})


# -- one name per platform ---------------------------------------------------

def test_the_projection_names_each_platform_once():
    shelf = [G("Zelda", "Nintendo 3DS"), G("Mario Kart 7", "3ds"),
             G("Crazy Taxi", "naomi")]
    rows = Federation("Alice").project(confirmed(), shelf)
    assert [r["platform"] for r in rows] == ["3ds", "3ds", "naomi"], (
        "a platform resolve() does not know is kept, not dropped")


def test_sharing_by_platform_matches_either_spelling():
    shelf = [G("Zelda", "Nintendo 3DS"), G("Mario Kart 7", "3ds"), G("Contra", "nes")]
    alice = Federation("Alice")
    for named in ("3ds", "Nintendo 3DS"):
        peer = confirmed(scope="platforms", platforms=(named,))
        assert {r["title"] for r in alice.project(peer, shelf)} == {
            "Zelda", "Mario Kart 7"}, named


def test_a_friend_on_an_older_romarr_is_canonicalised_on_the_way_in():
    rows = ROMarr._shelf_rows({"items": [
        {"title": "Zelda", "platform": "Nintendo 3DS"},
        {"title": "Mario Kart 7", "platform": "3ds"}, "junk"]})
    assert [r["platform"] for r in rows] == ["3ds", "3ds"]
    page = ROMarr._slice_shelf(rows, "", "", 0, 10)
    assert page["platforms"] == ["3ds"]
    assert page["platform_names"] == {"3ds": "Nintendo 3DS"}


# -- the whole shelf, a page at a time -----------------------------------------

def test_a_page_carries_its_rows_and_the_shelf_total():
    shelf = [G(f"Game {i}", "snes") for i in range(12)]
    rows, total = Federation("Alice").project_page(confirmed(), shelf, offset=5, limit=5)
    assert total == 12
    assert [r["title"] for r in rows] == [f"Game {i}" for i in range(5, 10)]


def test_the_total_counts_only_what_this_peer_may_see():
    shelf = [G("a", verified=True), G("b"), G("c", verified=True)]
    rows, total = Federation("Alice").project_page(confirmed(scope="verified"), shelf)
    assert total == 2 and [r["title"] for r in rows] == ["a", "c"]


class _Friend:
    """Only what `_fetch_friend_shelf` touches, with a scripted far side."""

    FRIEND_SHELF_MAX = ROMarr.FRIEND_SHELF_MAX
    _shelf_rows = staticmethod(ROMarr._shelf_rows)

    def __init__(self, rows, *, page=5000, paged=True, fail_at=None):
        self.rows, self.page, self.paged, self.fail_at = rows, page, paged, fail_at
        self.paths = []

    def _call_friend(self, peer, method, path):
        self.paths.append(path)
        offset = int(path.split("offset=")[1]) if "offset=" in path else 0
        if offset == self.fail_at:
            return None, "could not reach friend"
        body = {"items": self.rows[offset:offset + self.page], "access": "fetch"}
        if self.paged:
            body["total"] = len(self.rows)
        return body, ""


def rows(n):
    return [{"title": f"Game {i}", "platform": "Nintendo 3DS"} for i in range(n)]


def test_a_shelf_past_one_page_is_fetched_whole():
    friend = _Friend(rows(12_000))
    body, err = ROMarr._fetch_friend_shelf(friend, None)
    assert err == ""
    assert len(body["items"]) == 12_000
    assert body["items"][-1]["title"] == "Game 11999"
    assert {r["platform"] for r in body["items"]} == {"3ds"}
    assert body["access"] == "fetch"
    assert friend.paths == ["/api/v1/peer/shelf", "/api/v1/peer/shelf?offset=5000",
                            "/api/v1/peer/shelf?offset=10000"]


def test_a_friend_on_an_older_romarr_is_asked_once():
    friend = _Friend(rows(12_000), paged=False)
    body, err = ROMarr._fetch_friend_shelf(friend, None)
    assert err == "" and len(body["items"]) == 5000
    assert friend.paths == ["/api/v1/peer/shelf"]


def test_a_page_that_fails_fails_the_fetch_rather_than_cutting_the_shelf():
    friend = _Friend(rows(12_000), fail_at=10_000)
    body, err = ROMarr._fetch_friend_shelf(friend, None)
    assert body is None and err == "could not reach friend"


def test_a_server_that_overstates_its_total_cannot_loop_forever():
    friend = _Friend(rows(6000))
    friend.rows_total = 10**9

    def lying_call(peer, method, path):
        body, err = _Friend._call_friend(friend, peer, method, path)
        if body is not None:
            body["total"] = 10**9
        return body, err

    friend._call_friend = lying_call
    body, _ = ROMarr._fetch_friend_shelf(friend, None)
    assert len(body["items"]) == 6000
    assert len(friend.paths) == 3, "an empty page ends the fetch"


def test_the_shelf_held_for_one_friend_has_a_ceiling():
    friend = _Friend(rows(9000))
    friend.FRIEND_SHELF_MAX = 7000
    body, _ = ROMarr._fetch_friend_shelf(friend, None)
    assert len(body["items"]) == 7000


# -- the wire ----------------------------------------------------------------

def _call(url, headers):
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def test_the_peer_shelf_route_pages_and_reports_the_total(tmp_path):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "alice.json"),
                      "ROMARR_API_KEY": "alicekey", "ROMARR_PEER_NAME": "Alice"})
    peer = Peer(peer_id="bob", name="Bob", token="s3cret", confirmed=True, scope="all")
    service.federation.peers[peer.peer_id] = peer
    service._library_cache = ([G(f"Game {i}", "Nintendo 3DS") for i in range(7)], 0, "")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}/api/v1/peer/shelf"
    headers = {"X-Peer-Id": "bob", "X-Peer-Token": "s3cret"}
    try:
        status, body = _call(base, headers)
        assert status == 200
        assert body["total"] == 7 and body["offset"] == 0 and len(body["items"]) == 7
        assert {r["platform"] for r in body["items"]} == {"3ds"}

        status, body = _call(base + "?offset=5&limit=10", headers)
        assert status == 200 and [r["title"] for r in body["items"]] == ["Game 5", "Game 6"]

        status, body = _call(base + "?offset=x", headers)
        assert status == 400
    finally:
        httpd.shutdown()
        httpd.server_close()


# -- the projection cache -------------------------------------------------------

def _shelf_service(tmp_path):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "alice.json"),
                      "ROMARR_API_KEY": "alicekey", "ROMARR_PEER_NAME": "Alice"})
    peer = Peer(peer_id="bob", name="Bob", token="s3cret", confirmed=True,
                scope="platforms", platforms=("snes",))
    service.federation.peers[peer.peer_id] = peer
    service._library_cache = ([G("Contra", "nes"), G("Zelda", "snes")], 0, "")
    return service, peer


def test_the_cached_projection_follows_a_policy_change(tmp_path):
    service, peer = _shelf_service(tmp_path)
    assert [r["title"] for r in service.peer_shelf(peer)[0]] == ["Zelda"]
    peer.platforms = ("nes",)
    assert [r["title"] for r in service.peer_shelf(peer)[0]] == ["Contra"]
    peer.platforms = ("snes",)
    assert [r["title"] for r in service.peer_shelf(peer)[0]] == ["Zelda"]


def test_a_revoked_peer_leaves_no_cached_shelf(tmp_path):
    service, peer = _shelf_service(tmp_path)
    service.peer_shelf(peer)
    assert "bob" in service._peer_projections
    service.federation.revoke("bob")
    service.forget_peer_projection("bob")
    assert "bob" not in service._peer_projections
    service.peer_shelf(peer)  # a build that was already in flight
    assert "bob" not in service._peer_projections
