"""Tests for the unified multi-downloader progress monitor and client progress adapters."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from romarr import download_monitor as dm
from romarr import downloaders, nntp, ui
from romarr.app import ROMarr, make_handler
from romarr.clients import QBittorrent, QbitConfig
from romarr.downloaders import (
    Aria2,
    Aria2Config,
    Flood,
    FloodConfig,
    FreeboxDownload,
    FreeboxConfig,
    Hadouken,
    HadoukenConfig,
    NZBVortex,
    NzbVortexConfig,
    Porla,
    PorlaConfig,
    Rtorrent,
    RtorrentConfig,
    SynologyDownloadStation,
    SynologyConfig,
    TorBox,
    TorBoxConfig,
    UTorrent,
    UTorrentConfig,
)
from romarr.mdm import MdmTorrentClient, MdmTorrentConfig
from romarr.store import QueueItem


def test_state_normalization_covers_all_client_vocabularies():
    assert dm.normalize_state("downloading") == "downloading"
    assert dm.normalize_state("forcedDL") == "downloading"
    assert dm.normalize_state("stalledDL") == "stalled"
    assert dm.normalize_state("queuedDL") == "queued"
    assert dm.normalize_state("pausedDL") == "paused"
    assert dm.normalize_state("checkingResumeData") == "checking"
    assert dm.normalize_state("queuedPP") == "unpacking"
    assert dm.normalize_state("extracting") == "unpacking"
    assert dm.normalize_state("seeding") == "completed"
    assert dm.normalize_state("downloaded") == "completed"
    assert dm.normalize_state("missingFiles") == "error"
    assert dm.normalize_state("", progress=100.0) == "completed"
    assert dm.normalize_state("", speed=50000) == "downloading"


def test_new_client_progress_adapters_parse_all_protocols(tmp_path, monkeypatch):
    # 1. rTorrent
    rt = Rtorrent(RtorrentConfig(base_url="http://rt.local", category="romarr"))
    fake_srv = SimpleNamespace(
        d=SimpleNamespace(
            multicall2=lambda *a: [
                ["A" * 40, "Super Metroid (USA).sfc", 0, 4_000_000, 2_000_000, 500_000, 1, "romarr", ""],
                ["B" * 40, "Other Category", 0, 1_000, 500, 100, 1, "other", ""],
            ]
        )
    )
    monkeypatch.setattr(rt, "_server", lambda timeout=None: fake_srv)
    rt_prog = rt.progress()
    assert list(rt_prog) == ["a" * 40]
    assert rt_prog["a" * 40]["progress"] == 50.0
    assert rt_prog["a" * 40]["speed"] == 500_000
    assert rt_prog["a" * 40]["eta"] == 4
    assert rt_prog["a" * 40]["dl_state"] == "downloading"

    # 2. Aria2
    aria = Aria2(Aria2Config(base_url="http://aria.local:6800/jsonrpc"))
    monkeypatch.setattr(
        aria,
        "_rpc",
        lambda method, params, _timeout=None: (
            [{
                "gid": "g1",
                "infoHash": "c" * 40,
                "status": "active",
                "totalLength": "10000000",
                "completedLength": "2500000",
                "downloadSpeed": "1000000",
                "bittorrent": {"info": {"name": "Chrono Trigger.zip"}},
            }] if method == "aria2.tellActive" else [{
                "gid": "g2",
                "status": "waiting",
                "totalLength": "5000",
                "completedLength": "0",
                "downloadSpeed": "0",
                "files": [{"path": "/downloads/EarthBound.sfc"}],
            }]
        ),
    )
    aria_prog = aria.progress()
    assert aria_prog["c" * 40]["progress"] == 25.0
    assert aria_prog["c" * 40]["dl_state"] == "downloading"
    assert aria_prog["g2"]["name"] == "EarthBound.sfc"
    assert aria_prog["g2"]["dl_state"] == "queuedDL"

    # 3. Flood
    fl = Flood(FloodConfig(base_url="http://flood.local", username="admin", category="romarr"))
    monkeypatch.setattr(fl, "_call", lambda method, path, _deadline=None: {
        "torrents": {
            "d" * 40: {
                "hash": "d" * 40,
                "name": "Zelda.gba",
                "tags": ["romarr"],
                "status": ["downloading"],
                "percentComplete": 62.5,
                "sizeBytes": 16_000_000,
                "bytesDone": 10_000_000,
                "downRate": 2_000_000,
                "eta": 3,
            }
        }
    })
    fl_prog = fl.progress()
    assert fl_prog["d" * 40]["progress"] == 62.5
    assert fl_prog["d" * 40]["speed"] == 2_000_000

    # 4. Synology Download Station
    syn = SynologyDownloadStation(SynologyConfig(base_url="http://nas.local:5000", username="admin"))
    monkeypatch.setattr(syn, "_call", lambda method, params, _deadline=None: {
        "data": {"tasks": [{
            "id": "dbid_1",
            "title": "Mario64.z64",
            "size": 8_000_000,
            "status": "downloading",
            "additional": {"transfer": {"size_downloaded": 6_000_000, "speed_download": 1_000_000}},
        }]}
    })
    syn_prog = syn.progress()
    assert syn_prog["dbid_1"]["progress"] == 75.0
    assert syn_prog["dbid_1"]["eta"] == 2

    # 5. Freebox Download
    fb = FreeboxDownload(FreeboxConfig(base_url="http://mafreebox.freebox.fr", app_id="romarr", app_token="tok"))
    monkeypatch.setattr(fb, "_call", lambda method, path, _deadline=None: {
        "result": [{
            "id": 42,
            "name": "Castlevania.chd",
            "status": "downloading",
            "size": 500_000_000,
            "rx_bytes": 125_000_000,
            "rx_pct": 2500,
            "rx_rate": 5_000_000,
            "eta": 75,
        }]
    })
    fb_prog = fb.progress()
    assert fb_prog["42"]["progress"] == 25.0
    assert fb_prog["42"]["speed"] == 5_000_000

    # 6. Hadouken & uTorrent
    ut_rows = [["e" * 40, 1, "Metroid.iso", 1000, 450, 450, 0, 0, 0, 100, 5, "romarr"]]
    hk = Hadouken(HadoukenConfig(base_url="http://hk.local", category="romarr"))
    monkeypatch.setattr(hk, "_rpc", lambda method, _timeout=None: {"torrents": ut_rows})
    assert hk.progress()["e" * 40]["progress"] == 45.0

    ut = UTorrent(UTorrentConfig(base_url="http://ut.local", category="romarr"))
    monkeypatch.setattr(ut, "_call", lambda params, _deadline=None: {"torrents": ut_rows})
    assert ut.progress()["e" * 40]["dl_state"] == "downloading"

    # 7. Porla
    po = Porla(PorlaConfig(base_url="http://porla.local", api_token="tok", category="romarr"))
    monkeypatch.setattr(po, "_rpc", lambda method, params, _timeout=None: {
        "torrents": [{
            "info_hash": ["f" * 40, ""],
            "name": "Final Fantasy VII.chd",
            "progress": 0.8,
            "download_rate": 4_000_000,
            "size": 1_000_000_000,
            "total_done": 800_000_000,
            "eta": 50,
            "flags": [],
        }]
    })
    assert po.progress()["f" * 40]["progress"] == 80.0

    # 8. NZBVortex
    nv = NZBVortex(NzbVortexConfig(base_url="https://nv.local:4321", api_key="k"))
    monkeypatch.setattr(nv, "_call", lambda path, params=None, _deadline=None: {
        "nzbs": [{"id": 9, "uiTitle": "Metal Gear.zip", "state": 2, "totalFileSize": 200, "downloadedSize": 100, "progress": 50}]
    })
    assert nv.progress()["9"]["progress"] == 50.0
    assert nv.progress()["9"]["dl_state"] == "downloading"

    # 9. TorBox
    tb = TorBox(TorBoxConfig(api_token="tok", save_path=str(tmp_path)))
    monkeypatch.setattr(tb, "_owned_torrents", lambda: [
        ("77", {
            "name": "Persona 3.chd",
            "hash": "9" * 40,
            "download_state": "downloading",
            "download_finished": False,
            "download_present": False,
            "progress": 0.42,
            "download_speed": 8_000_000,
            "size": 1_000_000_000,
            "eta": 72,
        }, {})
    ])
    tb_prog = tb.progress()
    assert tb_prog["torbox:77"]["progress"] == 42.0
    assert tb_prog["torbox:77"]["speed"] == 8_000_000

    # 10. BuiltinNzbClient
    nzb_cfg = nntp.BuiltinNzbConfig(host="news.example", save_path=str(tmp_path))
    nzb = nntp.BuiltinNzbClient(nzb_cfg)
    nzb._ledger.upsert("nntp-1", {
        "id": "nntp-1",
        "name": "Golden Sun.gba",
        "status": "downloading",
        "size": 16_000_000,
        "downloaded": 12_000_000,
    })
    nzb_prog = nzb.progress()
    assert nzb_prog["nntp-1"]["progress"] == 75.0
    assert nzb_prog["nntp-1"]["dl_state"] == "downloading"

    # 11. MDM Torrent client
    mdm = MdmTorrentClient(MdmTorrentConfig(mode="cli", save_path=str(tmp_path), data_dir=str(tmp_path)))
    mdm._ledger.upsert("mdm-1", {
        "id": "mdm-1",
        "name": "Advance Wars.gba",
        "hash": "8" * 40,
        "status": "downloading",
        "size": 8_000_000,
        "downloaded": 4_000_000,
    })
    mdm_prog = mdm.progress()
    assert mdm_prog["mdm-1"]["progress"] == 50.0


def test_qbittorrent_monitor_jobs_includes_name_and_bytes(monkeypatch):
    qb = QBittorrent(QbitConfig(base_url="http://qbit.local:8080", category="romarr"))
    qb._authed = True
    fake_resp = SimpleNamespace(
        raise_for_status=lambda: None,
        json=lambda: [{
            "hash": "1" * 40,
            "name": "Super Mario World (USA).sfc",
            "tags": "romarr-job-1",
            "progress": 0.65,
            "eta": 30,
            "dlspeed": 1_500_000,
            "size": 2_000_000,
            "completed": 1_300_000,
            "state": "downloading",
        }],
    )
    monkeypatch.setattr(qb, "_get", lambda *a, **kw: fake_resp)
    jobs = qb.monitor_jobs()
    assert jobs["1" * 40]["name"] == "Super Mario World (USA).sfc"
    assert jobs["1" * 40]["size"] == 2_000_000
    assert jobs["1" * 40]["downloaded"] == 1_300_000
    assert jobs["1" * 40]["progress"] == 65.0


def test_monitor_snapshot_aggregates_parallel_clients_and_correlates_queue(tmp_path):
    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"), "ROMARR_API_KEY": "k"})

    class _FakeQbit:
        romarr_id = "qbit-1"
        romarr_name = "qBittorrent"
        romarr_type = "qbittorrent"
        protocol = "torrent"
        configured = True

        def monitor_jobs(self, *, deadline=None):
            return {
                "a" * 40: {
                    "name": "Super Metroid (USA).sfc",
                    "hash": "a" * 40,
                    "tags": ["job-1"],
                    "progress": 50.0,
                    "speed": 4_000_000,
                    "eta": 20,
                    "size": 4_000_000,
                    "downloaded": 2_000_000,
                    "dl_state": "downloading",
                },
                "b" * 40: {
                    "name": "External Linux ISO",
                    "hash": "b" * 40,
                    "tags": [],
                    "progress": 20.0,
                    "speed": 1_000_000,
                    "eta": 100,
                    "size": 1_000_000,
                    "downloaded": 200_000,
                    "dl_state": "downloading",
                },
            }

    class _FakeSab:
        romarr_id = "sab-1"
        romarr_name = "SABnzbd"
        romarr_type = "sabnzbd"
        protocol = "usenet"
        configured = True

        def monitor_jobs(self, *, deadline=None):
            return {
                "SABnzbd_nzo_1": {
                    "name": "Zelda Minish Cap.gba",
                    "progress": 80.0,
                    "speed": 2_000_000,
                    "eta": 10,
                    "dl_state": "downloading",
                    "dl_detail": "",
                }
            }

    class _BrokenClient:
        romarr_id = "jd-1"
        romarr_name = "JDownloader 2"
        romarr_type = "jdownloader"
        protocol = "direct"
        configured = True

        def progress(self, *, deadline=None):
            raise RuntimeError("GET http://jd.local:3128?apikey=SUPERSECRET failed")

    class _BlackholeClient:
        romarr_id = "bh-1"
        romarr_name = "Torrent Blackhole"
        romarr_type = "torrentblackhole"
        protocol = "torrent"
        configured = True

    svc.clients = [_FakeQbit(), _FakeSab(), _BrokenClient(), _BlackholeClient()]
    svc.store.queue = [
        QueueItem(id="q1", game="Super Metroid", platform="snes", release="Super Metroid (USA).sfc",
                  seeders=5, state="downloading", download_client="qbit-1", download_id="qbit-tag:job-1"),
        QueueItem(id="q2", game="The Legend of Zelda: The Minish Cap", platform="gba",
                  release="Zelda Minish Cap.gba", seeders=0, state="downloading",
                  download_client="sab-1", download_id="SABnzbd_nzo_1"),
        QueueItem(id="q3", game="EarthBound", platform="snes", release="EarthBound.sfc",
                  seeders=2, state="grabbed", download_client="bh-1"),
    ]

    snap = dm.monitor_snapshot(svc, force=True)
    assert snap["enabled"] is True
    assert snap["summary"]["clients_total"] == 4
    assert snap["summary"]["clients_online"] == 3
    assert snap["summary"]["clients_active"] == 3
    assert snap["summary"]["active_count"] == 4
    assert snap["summary"]["total_speed"] == 7_000_000
    assert snap["summary"]["overall_progress"] == 50.0

    # Secret in broken client error must be redacted!
    jd_client = next(c for c in snap["clients"] if c["id"] == "jd-1")
    assert jd_client["ok"] is False
    assert "SUPERSECRET" not in jd_client["error"]

    # Matched ROMarr queue rows carry game/platform/managed=True; external transfer has managed=False.
    by_name = {d["name"]: d for d in snap["downloads"]}
    assert by_name["Super Metroid (USA).sfc"]["game"] == "Super Metroid"
    assert by_name["Super Metroid (USA).sfc"]["managed"] is True
    assert by_name["Zelda Minish Cap.gba"]["platform"] == "gba"
    assert by_name["External Linux ISO"]["managed"] is False
    assert by_name["EarthBound.sfc"]["client_id"] == "bh-1"
    assert by_name["EarthBound.sfc"]["state"] == "queued"

    # Filtering by client_id filters downloads while preserving all clients for filter pills.
    filtered = dm.monitor_snapshot(svc, client_filter="sab-1")
    assert len(filtered["downloads"]) == 1
    assert filtered["downloads"][0]["client_id"] == "sab-1"
    assert len(filtered["clients"]) == 4


def test_monitor_respects_downloads_allowed_and_http_endpoint(tmp_path, monkeypatch):
    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"), "ROMARR_API_KEY": "secret-k"})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        # Unauthenticated request is rejected (401).
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(base + "/api/v1/downloads/monitor", timeout=5)
        assert exc.value.code == 401

        # Authenticated request succeeds.
        req = urllib.request.Request(base + "/api/v1/downloads/monitor?refresh=1")
        req.add_header("X-Api-Key", "secret-k")
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
            data = json.loads(resp.read())
        assert data["enabled"] is True
        assert "summary" in data and "clients" in data and "downloads" in data

        # App Store / plugin-only mode disables monitor cleanly without probing clients.
        monkeypatch.setattr(svc, "downloads_allowed", lambda: False)
        req2 = urllib.request.Request(base + "/api/v1/downloads/monitor")
        req2.add_header("X-Api-Key", "secret-k")
        with urllib.request.urlopen(req2, timeout=5) as resp:
            data2 = json.loads(resp.read())
        assert data2["enabled"] is False
        assert data2["clients"] == [] and data2["downloads"] == []
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


def test_dashboard_and_queue_ui_include_download_monitor_hooks():
    assert 'id="status-dl-monitor"' in ui.JS
    assert 'id="q-dlm-strip"' in ui.JS
    assert 'id="top-dl-pill"' in ui.page()
    assert "mountDownloadMonitor" in ui.JS
    assert "dlmProgressBar" in ui.JS
    assert "/api/v1/downloads/monitor" in ui.JS
    assert "RENDER._dlMonitorTimer" in ui.JS
    assert "Stale \\u00b7 Reconnecting" in ui.JS
    assert "restoreFocus" in ui.JS


def test_monitor_hardening_rate_limit_stoppedup_cap_states_and_timeouts(tmp_path, monkeypatch):
    import threading as _th
    import time as _time
    from romarr.ops import DEFAULT_LIMITS, RateLimiter
    from romarr.downloaders import SABnzbd, SabConfig

    # 1. Monitor polling uses its own bucket, separate from the 60/min download mutation bucket.
    assert RateLimiter.category_for("/api/v1/downloads/monitor") == "monitor"
    assert DEFAULT_LIMITS["monitor"][0] > DEFAULT_LIMITS["download"][0]
    assert RateLimiter.category_for("/api/v1/queue") == "download"

    # 2. stoppedUP maps to completed (excluded when unmanaged) while stoppedDL stays paused.
    assert dm.normalize_state("stoppedUP") == "completed"
    assert dm.normalize_state("stoppedDL") == "paused"

    # 3. 500-item per-client cap prioritizes live transfers over retained completed seeds.
    raw_map = {f"{i:040x}": {"name": f"Seed {i}", "progress": 100.0, "dl_state": "stoppedUP"}
               for i in range(520)}
    raw_map["f" * 40] = {"name": "Live Active Transfer", "progress": 12.5, "speed": 500_000, "dl_state": "downloading"}
    normalized = dm._normalize_progress_map(raw_map)
    assert len(normalized) == dm._MAX_ITEMS_PER_CLIENT
    assert any(item["name"] == "Live Active Transfer" for item in normalized)

    # 4. NZBVortex state mapping: 8 -> checkingDL, 21 -> error; Freebox add captures last_job_id.
    nv = NZBVortex(NzbVortexConfig(base_url="https://nv.local:4321", api_key="k"))
    monkeypatch.setattr(nv, "_call", lambda path, params=None, _deadline=None: {
        "nzbs": [
            {"id": 10, "uiTitle": "Checking.nzb", "state": 8, "totalFileSize": 100, "downloadedSize": 100},
            {"id": 11, "uiTitle": "Broken.nzb", "state": 21, "totalFileSize": 100, "downloadedSize": 50},
        ]
    })
    nv_prog = nv.progress()
    assert nv_prog["10"]["dl_state"] == "checkingDL"
    assert nv_prog["11"]["dl_state"] == "error"

    fb = FreeboxDownload(FreeboxConfig(base_url="http://mafreebox.freebox.fr", app_id="romarr", app_token="tok"))
    monkeypatch.setattr(fb, "_call", lambda method, path, data=None, _deadline=None: {
        "success": True, "result": {"id": 99}
    })
    assert fb.add("magnet:?xt=urn:btih:" + "a" * 40) is True
    assert fb.last_job_id == "99"

    # 5. TorBox consumes _owned_torrents() generator while probe deadline is active.
    tb = TorBox(TorBoxConfig(api_token="tok", save_path=str(tmp_path)))
    seen_deadlines = []

    def _gen_torrents():
        seen_deadlines.append(tb._get_probe_deadline())
        yield ("88", {"name": "Chrono.chd", "hash": "7" * 40, "download_state": "downloading",
                      "download_finished": False, "download_present": False, "progress": 0.5,
                      "download_speed": 1000, "size": 2000, "eta": 1}, {})

    monkeypatch.setattr(tb, "_owned_torrents", _gen_torrents)
    dl = _time.monotonic() + 1.5
    assert "torbox:88" in tb.progress(deadline=dl)
    assert seen_deadlines == [dl]

    # 6. MDM CLI preserves tag and speed, and correlates mdm-tag:<tag> queue rows.
    mdm = MdmTorrentClient(MdmTorrentConfig(mode="cli", save_path=str(tmp_path), data_dir=str(tmp_path)))
    mdm._ledger.upsert("mdm-tag:abc123", {
        "id": "mdm-tag:abc123", "tag": "abc123", "name": "Metroid Zero Mission.gba",
        "status": "downloading", "size": 10_000_000, "downloaded": 5_000_000, "speed": 1_234_567,
    })
    mdm_prog = mdm.progress()
    assert mdm_prog["mdm-tag:abc123"]["tags"] == ["abc123"]
    assert mdm_prog["mdm-tag:abc123"]["speed"] == 1_234_567

    # 7. BuiltinNzbClient reads worker status="error" and error message with secret redaction.
    nzb = nntp.BuiltinNzbClient(nntp.BuiltinNzbConfig(host="news.example", save_path=str(tmp_path)))
    nzb._ledger.upsert("nntp-err", {
        "id": "nntp-err", "name": "F-Zero.sfc", "status": "error",
        "error": "GET https://u:TOPSECRET@news.example/nzb?apikey=SECRET failed",
        "size": 1000, "downloaded": 100,
    })
    nzb_prog = nzb.progress()
    assert nzb_prog["nntp-err"]["dl_state"] == "error"
    assert "SECRET" not in nzb_prog["nntp-err"]["dl_detail"]

    # 8. _UsenetJobs and rich torrent monitor_jobs propagate failures while .progress() stays {}.
    from romarr.downloaders import Deluge, DelugeConfig, Transmission, TransmissionConfig

    sab = SABnzbd(SabConfig(base_url="http://sab.local", api_key="k"))
    monkeypatch.setattr(sab, "_jobs", lambda deadline: (_ for _ in ()).throw(RuntimeError("sab offline")))
    with pytest.raises(RuntimeError):
        sab.monitor_jobs()

    qb_bad = QBittorrent(QbitConfig(base_url="http://qbit.local:8080"))
    monkeypatch.setattr(qb_bad, "login", lambda _deadline=None: False)
    assert qb_bad.progress() == {}
    with pytest.raises(RuntimeError):
        qb_bad.monitor_jobs()

    tr_bad = Transmission(TransmissionConfig(base_url="http://tr.local:9091"))
    monkeypatch.setattr(tr_bad, "_call", lambda method, args, _deadline=None: {"result": "unauthorized"})
    assert tr_bad.progress() == {}
    with pytest.raises(RuntimeError):
        tr_bad.monitor_jobs()

    dl_bad = Deluge(DelugeConfig(base_url="http://dl.local:8112"))
    monkeypatch.setattr(dl_bad, "_call", lambda method, params, _deadline=None: {"result": None})
    monkeypatch.setattr(dl_bad, "_ready", lambda _deadline=None: False)
    assert dl_bad.progress() == {}
    with pytest.raises(RuntimeError):
        dl_bad.monitor_jobs()

    # 9. Single-client poll enforces outer deadline even if active_downloads() ignores deadline.
    release = _th.Event()

    class _SlowSingleClient:
        romarr_id = "qnap-1"
        romarr_name = "QNAP"
        romarr_type = "qnap"
        protocol = "torrent"
        configured = True

        def active_downloads(self):
            release.wait(timeout=5.0)
            return []

    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "slow.json"), "ROMARR_API_KEY": "k"})
    svc.clients = [_SlowSingleClient()]
    monkeypatch.setattr(dm, "_POLL_BUDGET_S", 0.15)
    t0 = _time.monotonic()
    try:
        snap = dm.monitor_snapshot(svc, force=True)
        elapsed = _time.monotonic() - t0
        assert elapsed < 1.0
        assert snap["clients"][0]["ok"] is False
        assert snap["clients"][0]["error"] == "timed out"
    finally:
        release.set()
