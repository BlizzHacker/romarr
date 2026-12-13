"""The clock's jobs, exercised through the service."""

from datetime import datetime, timedelta, timezone

from romarr.app import QueueItem, ROMarr
from romarr.selection import Release


def svc(tmp_path, **env):
    return ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), **env})


def rel(title, **kw):
    defaults = dict(size=512 * 1024, seeders=25, categories=(1030,),
                    download_url="magnet:?xt=urn:btih:abc", protocol="torrent")
    defaults.update(kw)
    return Release(title=title, **defaults)


def test_the_service_registers_its_jobs(tmp_path, monkeypatch):
    monkeypatch.setattr("romarr.scheduler.Scheduler.start", lambda self: None)
    s = svc(tmp_path)
    jobs = {j["name"]: j for j in s.scheduler.status()}
    assert set(jobs) == {"ImportCompleted", "MissingGameSearch", "RssSync",
                         "ListSync", "UpdateCheck", "PluginUpdateCheck", "PluginUpdate", "HashIndex",
                         "FailedDownloads", "PlayTimeLeases", "SoundtrackTorrents", "CloudJobs",
                         "CollectionSets", "SwitchCompression", "FreeGameCollector", "LanCachePrefill",
                         "SaveSync", "ManualUploadCleanup", "LaunchBoxMetadata"}
    assert not jobs["LaunchBoxMetadata"]["enabled"]
    assert not jobs["SwitchCompression"]["enabled"]
    assert not jobs["SaveSync"]["enabled"], "save sync is off until it is switched on"
    assert jobs["FreeGameCollector"]["interval_seconds"] == 1800
    assert not jobs["PlayTimeLeases"]["enabled"]


def test_play_time_lease_job_arms_and_expires_an_abandoned_session(tmp_path, monkeypatch):
    from romarr.play_time import BROWSER_LEASE

    monkeypatch.setattr("romarr.scheduler.Scheduler.start", lambda self: None)
    s = svc(tmp_path)
    now = [0.0]
    s.play_time.clock = lambda: now[0]

    def job():
        return next(j for j in s.scheduler.status() if j["name"] == "PlayTimeLeases")

    assert not s.play_time.open_browser("Synthetic playtime fixture", "snes")
    assert job()["interval_seconds"] == 0
    s.store.update_settings({"auto_play_time": True})
    assert job()["interval_seconds"] == 0
    title = "Synthetic playtime fixture"
    token = s.play_time.open_browser(title, "snes")
    assert token and job()["interval_seconds"] == 15
    now[0] += 5
    assert s.play_time.browser_event(token, closed=False, credit=True)
    now[0] += BROWSER_LEASE + 1
    result = s.scheduler.run_now("PlayTimeLeases")
    assert result["last_result"] == "Closed 1 expired browser play session(s)"
    assert job()["interval_seconds"] == 0
    journal = s.play_journal()
    [row] = journal.entries(journal.key(title=title, platform="snes"))
    assert row["source"] == "browser" and row["seconds"] == 5


def test_launchbox_schedule_tracks_provider_opt_in(tmp_path, monkeypatch):
    """A saved provider enables refresh, and disabling it prevents further refreshes."""
    s = svc(tmp_path)
    scheduled = []
    monkeypatch.setattr(s.launchbox_catalog, "schedule",
                        lambda: scheduled.append(True) or "Fixture refresh")
    job = next(job for job in s.scheduler._jobs if job.name == "LaunchBoxMetadata")
    assert job.interval() == 0
    assert s.scheduler.run_now("LaunchBoxMetadata")["last_result"] == "LaunchBox metadata is disabled"
    assert not scheduled
    saved = s.save_metadata_provider({"type": "launchbox", "enable": True})
    assert job.interval() == 3600
    assert s.scheduler.run_now("LaunchBoxMetadata")["last_result"] == "Fixture refresh"
    assert scheduled == [True, True]  # first save, then the explicit clock command
    s.save_metadata_provider({**saved, "enable": False})
    assert job.interval() == 0
    assert s.scheduler.run_now("LaunchBoxMetadata")["last_result"] == "LaunchBox metadata is disabled"
    assert scheduled == [True, True]


def test_collection_sets_job_is_off_until_a_set_is_queued(tmp_path):
    s = svc(tmp_path)
    jobs = {j["name"]: j for j in s.scheduler.status()}
    assert not jobs["CollectionSets"]["enabled"]
    s.store.put_item("batches", {"id": "b", "platform": "snes", "status": "pending",
                                 "queue": ["A"], "done": [], "failed": {}, "per_pass": 5})
    jobs = {j["name"]: j for j in s.scheduler.status()}
    assert jobs["CollectionSets"]["enabled"]
    assert jobs["CollectionSets"]["interval_seconds"] == 600


def test_plugin_update_job_is_off_until_asked_and_toggles_live(tmp_path, monkeypatch):
    """Plugin scheduling is independent from ROMarr checks and manual runs."""
    monkeypatch.setattr("romarr.scheduler.Scheduler.start", lambda self: None)
    s = svc(tmp_path)
    runs = []
    monkeypatch.setattr(s, "update_plugins", lambda: runs.append(True) or {"message": "updated"})
    jobs = {j["name"]: j for j in s.scheduler.status()}
    assert not jobs["PluginUpdate"]["enabled"]
    assert jobs["UpdateCheck"]["enabled"]

    s.store.update_settings({"auto_update_plugins": True, "update_check": False})
    jobs = {j["name"]: j for j in s.scheduler.status()}
    assert jobs["PluginUpdate"]["enabled"]
    assert jobs["PluginUpdate"]["interval_seconds"] == 86400
    assert not jobs["UpdateCheck"]["enabled"]
    assert s.scheduler.run_now("PluginUpdate")["last_result"] == "updated"

    s.store.update_settings({"auto_update_plugins": False})
    assert s.scheduler.run_now("PluginUpdate")["last_result"] == "Automatic plugin updates are off"
    assert runs == [True]
    assert s.run_command("PluginUpdate")["message"] == "updated"
    assert runs == [True, True]


def test_scheduled_plugin_check_retries_after_contention(tmp_path, monkeypatch):
    """A busy plugin lock does not consume the daily interval."""
    monkeypatch.setattr("romarr.scheduler.Scheduler.start", lambda self: None)
    busy = {"ok": False, "busy": True, "message": "Another plugin operation is already running."}
    results = iter([busy, busy, {"ok": True, "message": "Plugin update check complete."}])
    monkeypatch.setattr("romarr.app.hub.check_plugin_updates", lambda: next(results))
    scheduler = svc(tmp_path).scheduler
    job = next(job for job in scheduler._jobs if job.name == "PluginUpdateCheck")

    monkeypatch.setattr(scheduler, "_due", lambda candidate: candidate is job)
    scheduler._run_scheduled(job)
    assert job.last_result == busy["message"]
    assert job._last_started is None

    blocked = scheduler.run_now("PluginUpdateCheck")
    assert blocked["last_result"] == "Another plugin operation is already running."
    assert job._last_started is None

    completed = scheduler.run_now("PluginUpdateCheck")
    assert completed["last_result"] == "Plugin update check complete."
    assert job._last_started is not None


def test_turning_off_failed_download_handling_disables_its_job_live(tmp_path):
    s = svc(tmp_path)
    jobs = {j["name"]: j for j in s.scheduler.status()}
    assert jobs["FailedDownloads"]["enabled"]
    s.store.update_settings({"blocklist_failed_downloads": False})
    jobs = {j["name"]: j for j in s.scheduler.status()}
    assert not jobs["FailedDownloads"]["enabled"]


def test_turning_off_auto_import_disables_the_job_live(tmp_path):
    s = svc(tmp_path)
    jobs = {j["name"]: j for j in s.scheduler.status()}
    assert jobs["ImportCompleted"]["enabled"]
    s.store.update_settings({"auto_import": False})
    jobs = {j["name"]: j for j in s.scheduler.status()}
    assert not jobs["ImportCompleted"]["enabled"]


def test_auto_search_honours_backoff_and_stamps(tmp_path, monkeypatch):
    s = svc(tmp_path)
    monkeypatch.setattr(s, "request", lambda g, p: {"ok": False})
    s.store.want("Chrono Trigger", "snes")          # never searched: due
    fresh = s.store.want("Earthbound", "snes")      # just searched: waiting
    fresh.attempts = 2
    fresh.searched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    out = s.search_missing(auto=True)
    assert out["searched"] == 1
    assert out["skipped"] == 1
    rows = {w["game"]: w for w in s.store.missing()}
    assert rows["Chrono Trigger"]["searched_at"], "the sweep stamps what it searched"


def test_auto_search_skips_a_game_already_downloading(tmp_path, monkeypatch):
    s = svc(tmp_path)
    s.store.want("Earthbound", "snes")
    s.store.enqueue(QueueItem("Earthbound", "snes", "Earthbound (USA)", 5,
                               "grabbed", release_id="btih:already-downloading"))
    monkeypatch.setattr(
        s, "request",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not search")))
    out = s.search_missing(auto=True)
    assert out["searched"] == 0
    assert out["grabbed"] == 0
    assert out["skipped_in_flight"] == 1


def test_overlapping_automatic_sweeps_reserve_the_game(tmp_path):
    import threading

    s = svc(tmp_path)
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def slow_request(game, platform):
        calls.append((game, platform))
        entered.set()
        assert release.wait(3)
        s.store.enqueue(QueueItem(game, platform, "Earthbound (USA)", 5,
                                   "grabbed", release_id="btih:reserved"))
        return {"ok": True}

    s.request = slow_request
    results = []
    worker = threading.Thread(
        target=lambda: results.append(s._automatic_request("Earthbound", "snes")))
    worker.start()
    assert entered.wait(3)
    duplicate = s._automatic_request("Earthbound", "snes")
    release.set()
    worker.join(3)

    assert not worker.is_alive()
    assert duplicate["skipped"] is True
    assert calls == [("Earthbound", "snes")]
    assert results == [{"ok": True}]


def test_manual_search_ignores_backoff(tmp_path, monkeypatch):
    s = svc(tmp_path)
    monkeypatch.setattr(s, "request", lambda g, p: {"ok": True})
    item = s.store.want("Earthbound", "snes")
    item.attempts = 5
    item.searched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    assert s.search_missing()["searched"] == 1, "pressing the button is consent"


def test_rss_sync_grabs_a_wanted_match_through_the_scorer(tmp_path, monkeypatch):
    s = svc(tmp_path, PROWLARR_URL="http://prowlarr:9696",
            QBITTORRENT_URL="http://qbit:8090")
    s.store.want("Super Metroid", "snes")
    feed = [rel("Super Metroid (USA).smc"), rel("Some Other Game (Europe)")]
    monkeypatch.setattr(s.prowlarr, "search", lambda term, **kw: feed)
    sent = []
    for c in s.clients:
        monkeypatch.setattr(c, "add", lambda url, **kw: sent.append(url) or True)

    out = s.rss_sync()
    assert "grabbed 1" in out
    assert sent == ["magnet:?xt=urn:btih:abc"]


def test_rss_sync_skips_a_game_already_downloading(tmp_path, monkeypatch):
    s = svc(tmp_path, PROWLARR_URL="http://prowlarr:9696")
    s.store.want("Super Metroid", "snes")
    s.store.enqueue(QueueItem("Super Metroid", "snes",
                              "Super Metroid (USA).smc", 20, "grabbed",
                              release_id="btih:already-downloading"))
    monkeypatch.setattr(
        s.prowlarr, "search",
        lambda term, **kw: [rel("Super Metroid (USA).smc")])

    out = s.rss_sync()

    assert "grabbed 0" in out
    assert "skipped 1 already downloading" in out
    assert len(s.queue) == 1


def test_rss_sync_with_nothing_wanted_reads_no_feeds(tmp_path, monkeypatch):
    s = svc(tmp_path, PROWLARR_URL="http://prowlarr:9696")

    def explode(term, **kw):
        raise AssertionError("feed must not be read when nothing is wanted")

    monkeypatch.setattr(s.prowlarr, "search", explode)
    assert "nothing wanted" in s.rss_sync()


def test_list_sync_adds_once_and_never_resurrects(tmp_path):
    s = svc(tmp_path)
    s.store.put_item("import_lists", {
        "name": "classics", "type": "paste", "platform": "snes",
        "content": "1. Super Metroid\n2. Earthbound",
    })
    out = s.list_sync()
    assert out["added"] == 2
    assert {w["game"] for w in s.store.missing()} == \
        {"Super Metroid", "Earthbound"}

    # Acquired and fulfilled -- a later sync must not bring it back.
    s.store.fulfil("Super Metroid", "snes")
    again = s.list_sync()
    assert again["added"] == 0
    assert again["known"] == 2
    assert {w["game"] for w in s.store.missing()} == {"Earthbound"}


def test_list_sync_reports_unresolvable_platforms(tmp_path):
    s = svc(tmp_path)
    s.store.put_item("import_lists", {
        "name": "mixed", "type": "paste",
        "content": "Super Metroid\tsnes\nHalo\tplaystation 6",
    })
    out = s.list_sync()
    assert out["added"] == 1
    assert out["unknown"] == 1


def test_a_disabled_list_is_left_alone(tmp_path):
    s = svc(tmp_path)
    s.store.put_item("import_lists", {
        "name": "off", "type": "paste", "platform": "snes",
        "content": "Super Metroid", "enable": False,
    })
    assert s.list_sync()["added"] == 0
    assert s.store.missing() == []


def test_update_check_notices_a_newer_release(tmp_path, monkeypatch, unmanaged_update_channel):
    s = svc(tmp_path)
    monkeypatch.setattr("romarr.app.VERSION", "1.6.0")
    told = []
    monkeypatch.setattr(s, "notify", lambda m: told.append(m) or [])

    class FakeResponse:
        status_code = 200
        headers = {}

        def raise_for_status(self):
            pass

        def json(self):
            return {"tag_name": "v99.0.0",
                    "html_url": "https://github.com/BlizzHacker/romarr/releases/v99.0.0"}

    import requests as _requests
    monkeypatch.setattr(_requests, "get", lambda *a, **kw: FakeResponse())

    out = s.check_update()
    assert out["update_available"]
    assert s.store.settings["_latest_version"] == "99.0.0"
    assert len(told) == 1 and "99.0.0" in told[0].title

    # The daily check repeating the same news is an alarm everybody learns
    # to ignore: once per version, not once per day.
    s.check_update()
    assert len(told) == 1


def test_update_check_survives_github_being_down(tmp_path, monkeypatch, caplog, unmanaged_update_channel):
    s = svc(tmp_path)
    import requests as _requests

    def down(*a, **kw):
        raise _requests.ConnectionError("no route")

    monkeypatch.setattr(_requests, "get", down)
    out = s.check_update()
    assert not out["ok"]
    assert out["message"] == "Update check failed"
    assert "operation=/releases/latest" in caplog.text
    assert "reason=ConnectionError" in caplog.text


def test_grab_notifies_with_the_scorers_reasons(tmp_path, monkeypatch):
    s = svc(tmp_path, QBITTORRENT_URL="http://qbit:8090")
    told = []
    monkeypatch.setattr(s, "notify", lambda m: told.append(m) or [])
    monkeypatch.setattr(s.prowlarr, "search",
                        lambda *a, **kw: [rel("Super Metroid (USA).smc")])
    for c in s.clients:
        monkeypatch.setattr(c, "add", lambda url, **kw: True)

    assert s.request("Super Metroid", "snes")["ok"]
    assert len(told) == 1
    assert told[0].event == "grab"
    assert told[0].reasons, "the grab message carries the scorer's reasoning"


def test_update_check_reports_a_rate_limit_without_exposing_credentials(tmp_path, monkeypatch, caplog):
    """Keep rate details in the log and return an actionable cooldown."""
    s = svc(tmp_path)

    class Limited:
        status_code = 403
        headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1791912049"}

        def raise_for_status(self):
            raise AssertionError("must not be reached on a 403")

        def json(self):
            return {}

    import requests as _requests
    monkeypatch.setattr(_requests, "get", lambda *a, **kw: Limited())
    out = s.check_update()
    assert out["ok"] is False
    assert out["reason"] == "rate_limited"
    assert out["retry_after"] > 0
    assert out["message"].startswith("GitHub rate limit · Retry in ")
    assert "status=403 reason=rate_limited" in caplog.text
    assert "rate_limit_reset=1791912049" in caplog.text


def test_update_check_sends_a_token_when_one_is_configured(tmp_path, monkeypatch):
    s = svc(tmp_path)
    seen = {}

    class Ok:
        status_code = 200
        headers = {}

        def raise_for_status(self):
            pass

        def json(self):
            return {"tag_name": "v99.0.0", "html_url": "https://x"}

    def fake_get(url, **kw):
        seen.update(kw.get("headers") or {})
        return Ok()

    import requests as _requests
    monkeypatch.setattr(_requests, "get", fake_get)
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test123")
    monkeypatch.setattr(s, "notify", lambda m: [])
    out = s.check_update()
    assert out["ok"] is True
    assert seen.get("Authorization") == "Bearer ghp_test123"
