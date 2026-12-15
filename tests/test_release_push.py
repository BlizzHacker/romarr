"""Paste a link (#593): `POST /api/v1/release/push`.

Covers the routing table, every refusal (made before any download client is
called), the title defaults, and that a link with no client for it still
leaves a failed Queue row, like any grab.
"""

from __future__ import annotations

import pytest

from romarr import release_push
from romarr.release_push import PushError, check_size, check_url, default_title, parse, protocol_for


@pytest.mark.parametrize("url, protocol", [
    ("magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Game", "torrent"),
    ("https://example.org/files/Game%20(USA).nzb", "usenet"),
    ("https://example.org/get/Game.NZB?sig=abc", "usenet"),
    ("https://example.org/files/Game.torrent", "torrent"),
    ("https://example.org/files/Game.Torrent?token=x", "torrent"),
    ("https://bucket.s3.amazonaws.com/Game%20(USA).zip?X-Amz-Signature=abc", "direct"),
    ("https://example.org/roms/Game%20(USA).7z", "direct"),
    ("https://rapidgator.net/file/abcdef/Game.zip.html", "hoster"),
    ("https://example.org/forum/thread/123", "hoster"),
])
def test_links_route_by_kind(url, protocol):
    assert protocol_for(url) == protocol


@pytest.mark.parametrize("url, reason", [
    (None, "required"),
    ("", "required"),
    (42, "required"),
    ("ftp://example.org/Game.zip", "magnet: link or an http(s) URL"),
    ("javascript:alert(1)", "magnet: link or an http(s) URL"),
    ("file:///etc/passwd", "magnet: link or an http(s) URL"),
    ("https://example.org/Game .zip", "spaces or control characters"),
    ("https://example.org/Game.zip\n", "spaces or control characters"),
    ("https://example.org/\x00Game.zip", "spaces or control characters"),
    ("https://example.org/\tGame.zip", "spaces or control characters"),
    ("https://example.org/\x85Game.zip", "spaces or control characters"),
    ("https://" + "a" * 8200, "longer than 8192"),
    ("https:///Game.zip", "no host"),
    ("magnet:xt=urn:btih:abc", "magnet:?"),
])
def test_bad_links_are_refused(url, reason):
    with pytest.raises(PushError, match=reason.replace("(", r"\(").replace(")", r"\)")):
        check_url(url)


def test_a_link_of_exactly_the_limit_is_accepted():
    url = "https://example.org/" + "a" * (release_push.MAX_URL_LENGTH - len("https://example.org/"))
    assert len(url) == release_push.MAX_URL_LENGTH
    assert check_url(url) == url


@pytest.mark.parametrize("size, expected", [(None, 0), (0, 0), (24703583554, 24703583554),
                                            (release_push.MAX_SIZE, release_push.MAX_SIZE)])
def test_sizes_accepted(size, expected):
    assert check_size(size) == expected


@pytest.mark.parametrize("size", [True, False, -1, release_push.MAX_SIZE + 1, 1.5, "100", [1]])
def test_sizes_refused(size):
    with pytest.raises(PushError):
        check_size(size)


def test_default_title_is_the_file_name_with_its_case_kept():
    assert default_title("https://example.org/a/Phantasy%20Star%20IV%20(USA).zip?sig=Q") == \
        "Phantasy Star IV (USA).zip"


def test_default_title_of_a_magnet_is_its_dn():
    assert default_title("magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Super%20Metroid%20(Japan, USA)") == \
        "Super Metroid (Japan, USA)"


def test_default_title_without_a_file_name_falls_back_to_the_host():
    assert default_title("https://example.org/") == "example.org"
    assert default_title("magnet:?xt=urn:btih:" + "a" * 40) == "Pasted magnet"


def test_parse_keeps_the_title_case_and_defaults_the_game_to_it():
    push = parse({"download_url": "https://example.org/x.zip", "platform": "snes",
                  "title": "Chrono Trigger (USA)", "size": 4194304})
    assert (push.title, push.game, push.size, push.protocol) == (
        "Chrono Trigger (USA)", "Chrono Trigger (USA)", 4194304, "direct")
    release = push.release()
    assert release.indexer == "pasted link"
    assert release.download_url == "https://example.org/x.zip"
    assert release.protocol == "direct"


@pytest.mark.parametrize("body, reason", [
    ([], "JSON object"),
    ({"download_url": "https://example.org/x.zip"}, "platform is required"),
    ({"download_url": "https://example.org/x.zip", "platform": "  "}, "platform is required"),
    ({"download_url": "https://example.org/x.zip", "platform": "snes", "title": 7}, "title must be"),
    ({"download_url": "https://example.org/x.zip", "platform": "snes", "game": "a\x07b"}, "control"),
    ({"download_url": "https://example.org/x.zip", "platform": "snes", "size": True}, "whole number"),
])
def test_parse_refuses_bad_bodies(body, reason):
    with pytest.raises(PushError, match=reason):
        parse(body)


class _Service:
    """Just enough of `ROMarr` to run `push_release` without a server."""

    def __init__(self):
        self.grabs = []

    def grab(self, pick, game, platform_slug, *, manual=False, **_):
        self.grabs.append((pick, game, platform_slug, manual))
        return {"ok": True, "client": "qBittorrent"}


def _push(body):
    from romarr.app import ROMarr
    service = _Service()
    code, result = ROMarr.push_release(service, body)
    return service, code, result


@pytest.mark.parametrize("body", [
    {"download_url": "ftp://example.org/x.zip", "platform": "snes"},
    {"download_url": "https://example.org/x .zip", "platform": "snes"},
    {"download_url": "https://example.org/x.zip", "platform": "snes", "size": -5},
    {"download_url": "https://example.org/x.zip", "platform": "not-a-platform"},
    {"download_url": "https://example.org/x.zip"},
])
def test_refusals_happen_before_any_client_is_called(body):
    service, code, result = _push(body)
    assert code == 400 and result["ok"] is False and result["error"]
    assert service.grabs == []


def test_a_good_link_is_grabbed_by_hand_through_the_normal_grab():
    service, code, result = _push({"download_url": "magnet:?xt=urn:btih:" + "b" * 40 + "&dn=Game%20(USA)",
                                   "platform": "snes", "size": 123})
    assert code == 200 and result["ok"] is True
    (pick, game, platform, manual), = service.grabs
    assert (pick.title, pick.protocol, pick.indexer, pick.size) == ("Game (USA)", "torrent", "pasted link", 123)
    assert (game, platform, manual) == ("Game (USA)", "snes", True)
    assert result["protocol"] == "torrent" and result["platform"] == "snes"


def test_no_client_for_the_link_leaves_a_failed_queue_row(tmp_path, monkeypatch):
    """The real grab path: with no torrent client, the row is queued as failed."""
    from romarr.app import ROMarr
    from romarr.store import Store
    monkeypatch.setenv("ROMARR_DATA", str(tmp_path))
    service = ROMarr.__new__(ROMarr)
    service.downloads_disabled_by_policy = False
    service.store = Store(tmp_path / "state.json")
    service.clients = []
    service._collection_lock = __import__("threading").RLock()
    service._collection_source_lock = __import__("threading").RLock()
    service._request_parts = lambda game, platform, parts: None
    code, result = service.push_release({"download_url": "magnet:?xt=urn:btih:" + "c" * 40 + "&dn=Lost",
                                         "platform": "snes"})
    assert code == 400 and result["ok"] is False
    assert "no download client configured for torrent" in result["error"]
    rows = [item for item in service.store.queue if item.release == "Lost"]
    assert rows and rows[0].state == "failed"


@pytest.mark.parametrize("url", [
    "magnet:?xt=urn:btih:" + "d" * 40 + "&dn=Fixture",
    "https://example.org/Fixture.torrent",
])
def test_pasted_torrent_does_not_claim_a_public_tracker(url):
    pick = parse({"download_url": url, "platform": "snes", "private": False}).release()
    assert pick.torrent_privacy_unknown is True
    assert parse({"download_url": "https://example.org/Fixture.zip",
                  "platform": "snes"}).release().torrent_privacy_unknown is False


@pytest.fixture
def privacy_routes(tmp_path, monkeypatch):
    from romarr.app import ROMarr
    from romarr.downloaders import build_client

    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"), "ROMARR_API_KEY": "fixture"})
    received = []

    def submit(client, pick, game, platform, manual, external_request_id, asked):
        received.append((client, pick))
        return {"ok": True}

    monkeypatch.setattr(service, "_submit_grab", submit)
    torbox = build_client({"type": "torbox", "api_token": "fixture", "save_path": str(tmp_path), "enable": True})
    torbox_opted_in = build_client({"type": "torbox", "api_token": "fixture", "save_path": str(tmp_path), "allow_private": True,
                                   "enable": True})
    local = build_client({"type": "qbittorrent", "host": "https://client.example.org", "enable": True})
    return service, received, torbox, torbox_opted_in, local


def test_unknown_torrent_skips_torbox_when_a_managed_client_is_available(privacy_routes):
    service, received, torbox, _, local = privacy_routes
    assert torbox.configured and local.configured
    service.clients = [torbox, local]
    code, _ = service.push_release({"download_url": "https://example.org/Fixture.torrent",
                                    "platform": "snes"})
    assert code == 200
    assert [row[0] for row in received] == [local]


def test_unknown_torrent_refusal_does_not_queue_or_retry(privacy_routes):
    service, received, torbox, _, _ = privacy_routes
    service.clients = [torbox]
    code, result = service.push_release({"download_url": "magnet:?xt=urn:btih:" + "e" * 40,
                                         "platform": "snes", "private": False})
    assert code == 400 and "privacy is unknown" in result["error"]
    assert received == [] and service.store.queue == [] and service.store.wanted == []


def test_unknown_torrent_keeps_explicit_operator_opt_in(privacy_routes):
    service, received, _, torbox_opted_in, _ = privacy_routes
    assert torbox_opted_in.allows_private_torrents
    service.clients = [torbox_opted_in]
    code, _ = service.push_release({"download_url": "magnet:?xt=urn:btih:" + "f" * 40,
                                    "platform": "snes"})
    assert code == 200 and [row[0] for row in received] == [torbox_opted_in]


def test_opaque_client_is_not_assumed_to_be_operator_managed(privacy_routes):
    service, received, _, _, _ = privacy_routes
    service.clients = [type("Opaque", (), {"protocol": "torrent", "configured": True})()]
    code, result = service.push_release({"download_url": "https://example.org/Fixture.torrent",
                                         "platform": "snes"})
    assert code == 400 and "privacy is unknown" in result["error"]
    assert not received


def test_known_public_indexer_result_keeps_existing_client_route(privacy_routes):
    from romarr.selection import Release
    service, received, torbox, _, _ = privacy_routes
    service.clients = [torbox]
    public = Release("Fixture", 4, 1, (), "magnet:?xt=urn:btih:" + "1" * 40,
                     "torrent", indexer="Fixture indexer")
    assert service.grab(public, "Fixture", "snes")["ok"] is True
    assert [row[0] for row in received] == [torbox]


def test_signed_s3_url_with_response_content_disposition_routes_direct_and_names_title():
    url = (
        "https://bucket.s3.bhs.io.cloud.ovh.net/f4Zr3Rbb2v"
        "?response-content-disposition=attachment%3B%20filename%3D%22"
        "Onimusha%20Way%20of%20the%20Sword%20v01.000.001%20PPSA27836%2012.xx.pkg%22"
        "&X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=abc123"
    )
    assert protocol_for(url) == "direct"
    assert default_title(url) == "Onimusha Way of the Sword v01.000.001 PPSA27836 12.xx.pkg"
    push = parse({"download_url": url, "platform": "ps5"})
    assert push.protocol == "direct"
    assert push.title == "Onimusha Way of the Sword v01.000.001 PPSA27836 12.xx.pkg"


def test_signed_url_with_rfc5987_filename_star_routes_direct():
    url = (
        "https://r2.example.org/opaque-id-99"
        "?response-content-disposition=attachment%3B%20filename*%3DUTF-8''"
        "Metroid%20Prime%20%28USA%29.rvz&X-Amz-Signature=xyz"
    )
    assert protocol_for(url) == "direct"
    assert default_title(url) == "Metroid Prime (USA).rvz"


def test_signed_url_with_non_file_disposition_stays_hoster():
    url = (
        "https://bucket.s3.example.org/opaque-id"
        "?response-content-disposition=attachment%3B%20filename%3D%22readme.html%22"
    )
    assert protocol_for(url) == "hoster"


def test_signed_url_with_nzb_or_torrent_disposition_routes_accordingly():
    nzb = "https://cdn.example.org/obj1?response-content-disposition=attachment%3B%20filename%3DGame.nzb"
    tor = "https://cdn.example.org/obj2?response-content-disposition=attachment%3B%20filename%3DGame.torrent"
    assert protocol_for(nzb) == "usenet"
    assert protocol_for(tor) == "torrent"


def test_explicit_protocol_override_is_respected_and_validated():
    opaque = "https://cdn.example.org/f4Zr3Rbb2v?X-Amz-Signature=abc"
    assert protocol_for(opaque) == "hoster"
    push = parse({"download_url": opaque, "platform": "ps5", "protocol": "direct",
                  "title": "Onimusha.pkg"})
    assert push.protocol == "direct"
    assert push.release().torrent_privacy_unknown is False

    tor_push = parse({"download_url": opaque, "platform": "snes", "protocol": "TORRENT"})
    assert tor_push.protocol == "torrent"
    assert tor_push.release().torrent_privacy_unknown is True

    with pytest.raises(PushError, match="protocol must be one of"):
        parse({"download_url": opaque, "platform": "ps5", "protocol": "ftp"})
    with pytest.raises(PushError, match="protocol must be one of"):
        parse({"download_url": opaque, "platform": "ps5", "protocol": 123})
