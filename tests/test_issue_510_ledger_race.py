"""A grab accepted while a sweep is fetching must survive the sweep (#510)."""

import threading
from pathlib import Path

from romarr.downloaders import HubConfig, HubDownloader, SiteConfig, SiteDownloader


def _race(dl, tmp: Path, first: str, second: str, run_done):
    """Start a sweep that blocks mid-fetch, add a job, then let it finish."""
    assert dl.add(first, name="A")
    started, resume = threading.Event(), threading.Event()

    def slow_run(row):
        """Stand in for the network fetch and pause until released."""
        started.set()
        resume.wait(5)
        run_done(row)

    dl._run = slow_run
    sweep = threading.Thread(target=dl.completed)
    sweep.start()
    assert started.wait(5)
    assert dl.add(second, name="B")
    resume.set()
    sweep.join(5)
    return {r["name"]: r for r in dl._read()}


def test_site_grab_during_sweep_is_kept(tmp_path):
    (tmp_path / "a.zip").write_bytes(b"x")
    dl = SiteDownloader(SiteConfig(save_path=str(tmp_path), delay=0))
    rows = _race(dl, tmp_path, "http://example.invalid/a.zip",
                 "http://example.invalid/b.zip",
                 lambda row: row.update(state="done", file=str(tmp_path / "a.zip")))
    assert set(rows) == {"A", "B"}
    assert rows["A"]["state"] == "done"
    assert rows["B"]["state"] == "pending"
    assert [d["name"] for d in dl.active_downloads()] == ["B"]


def test_hub_grab_during_sweep_is_kept(tmp_path, monkeypatch):
    from romarr import hub
    monkeypatch.setattr(hub, "decode_result", lambda url: {"url": url})
    (tmp_path / "a.bin").write_bytes(b"x")
    dl = HubDownloader(HubConfig(save_path=str(tmp_path)))
    rows = _race(dl, tmp_path, "hub://a", "hub://b",
                 lambda row: row.update(state="done", file=str(tmp_path / "a.bin")))
    assert set(rows) == {"A", "B"}
    assert rows["B"]["state"] == "pending"


def test_failed_ledger_write_fails_the_grab(tmp_path, monkeypatch):
    dl = SiteDownloader(SiteConfig(save_path=str(tmp_path), delay=0))
    monkeypatch.setattr(dl, "_write", lambda rows: False)
    assert dl.add("http://example.invalid/a.zip", name="A") is False


def test_preview_never_writes_and_does_not_fetch(tmp_path):
    dl = SiteDownloader(SiteConfig(save_path=str(tmp_path), delay=0))
    dl.add("http://example.invalid/a.zip", name="A")
    dl._run = lambda row: (_ for _ in ()).throw(AssertionError("fetched"))
    before = (tmp_path / dl.LEDGER).read_text()
    assert dl.completed(fetch=False) == []
    assert (tmp_path / dl.LEDGER).read_text() == before
