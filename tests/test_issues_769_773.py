"""Regression tests for Issue #769 (NZBGet Prowlarr redirect) and Issue #773 (Hydra 403)."""
from __future__ import annotations

import base64
from unittest.mock import MagicMock

import pytest

from romarr import downloaders
from romarr.downloaders import NZBGet, NzbgetConfig
from romarr.hydra import HydraSourceConfig, HydraSource, SourceError


def test_nzbget_follows_prowlarr_redirect_to_public_indexer_and_uploads_bytes(monkeypatch):
    """Issue #769: Prowlarr /download redirects to a public upstream indexer; NZBGet must get NZB bytes, not Prowlarr's LAN URL."""
    nzb_xml = b'<?xml version="1.0" encoding="UTF-8"?><nzb xmlns="http://www.newzbin.com/DTD/2003/nzb"><file subject="Game"></file></nzb>'

    r1 = MagicMock()
    r1.status_code = 302
    r1.headers = {"Location": "https://api.nzbgeek.info/api?t=get&id=123"}

    r2 = MagicMock()
    r2.status_code = 200
    r2.headers = {"Content-Type": "application/x-nzb"}
    r2.iter_content.return_value = [nzb_xml]
    r2.raise_for_status.return_value = None

    sess = MagicMock()
    sess.get.side_effect = [r1, r2]
    rpc_resp = MagicMock()
    rpc_resp.raise_for_status.return_value = None
    rpc_resp.json.return_value = {"result": 77}
    sess.post.return_value = rpc_resp

    monkeypatch.setattr(
        downloaders.socket,
        "getaddrinfo",
        lambda host, port: [(downloaders.socket.AF_INET, 1, 6, "", ("93.184.216.34", 0))],
    )

    client = NZBGet(NzbgetConfig(base_url="http://127.0.0.1:6789"), session=sess)
    client.allowed_origins_provider = lambda: ["http://192.168.1.228:9696"]

    ok = client.add("http://192.168.1.228:9696/9/download?apikey=abc&file=Persona2", name="Persona 2")
    assert ok is True
    assert client.last_fetched_nzb is True
    assert client.last_job_id == "77"
    sent_payload = sess.post.call_args.kwargs["json"]["params"][1]
    assert sent_payload == base64.b64encode(nzb_xml).decode("ascii")


def test_nzbget_still_blocks_redirect_to_private_metadata_ip():
    client = NZBGet(NzbgetConfig(base_url="http://127.0.0.1:6789"))
    client.allowed_origins_provider = lambda: ["http://192.168.1.228:9696"]
    assert client._redirect_allowed("http://192.168.1.228:9696/other") is True
    assert client._redirect_allowed("http://169.254.169.254/latest/meta-data/") is False
    assert client._redirect_allowed("http://127.0.0.1:8080/secret") is False


def test_hydra_retries_with_browser_headers_on_403():
    """Issue #773: Hydra sources behind Cloudflare WAF retry with browser headers on HTTP 403."""
    r403 = MagicMock()
    r403.status_code = 403
    r200 = MagicMock()
    r200.status_code = 200
    r200.headers = {"Content-Length": "64"}
    r200.iter_content.return_value = [b'{"name":"FitGirl","downloads":[]}']
    r200.raise_for_status.return_value = None

    sess = MagicMock()
    sess.get.side_effect = [r403, r200]
    src = HydraSource(HydraSourceConfig(name="FitGirl", url="https://hydralinks.cloud/sources/fitgirl.json"), session=sess)
    doc = src._download("https://hydralinks.cloud/sources/fitgirl.json")
    assert doc["name"] == "FitGirl"
    assert sess.get.call_count == 2
    second_ua = sess.get.call_args_list[1].kwargs["headers"]["User-Agent"]
    assert "Mozilla/5.0" in second_ua


def test_hydra_raises_clear_source_error_when_403_persists():
    r403 = MagicMock()
    r403.status_code = 403
    sess = MagicMock()
    sess.get.return_value = r403
    src = HydraSource(HydraSourceConfig(name="FitGirl", url="https://hydralinks.cloud/sources/fitgirl.json"), session=sess)
    with pytest.raises(SourceError, match="HTTP 403"):
        src._download("https://hydralinks.cloud/sources/fitgirl.json")
