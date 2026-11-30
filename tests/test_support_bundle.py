"""The support bundle must never carry a credential or a personal path.

Every secret below is a made-up string. The tests plant them in the places a
real install keeps them -- settings, URLs, log lines, headers -- and then prove
none of them survives into any file of the downloadable archive.
"""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from romarr import support_bundle as sb
from romarr.app import ROMarr

FAKE_API = "FAKEAPIKEY00112233445566778899aa"          # 32 hex-ish, *arr style
FAKE_QBIT_PASS = "hunter2-fake-qbit-password"
FAKE_TOKEN = "fake-metadata-token-ZZZ999"
FAKE_URL_PASS = "urlpass-FAKE-1234"
FAKE_BEARER = "FAKEBEARERTOKENabcdef123456"
FAKE_JWT = "eyJFAKEHEADER12345.eyJFAKEPAYLOAD6789.FAKESIGNATURE_abc"
FAKE_EMAIL = "someone.fake@example.invalid"
FAKE_USER = "Fakeperson"


# --- text scrubbing ---------------------------------------------------------

@pytest.mark.parametrize("raw, leaked", [
    (f"http://admin:{FAKE_URL_PASS}@127.0.0.1:9/api", FAKE_URL_PASS),
    (f"https://{FAKE_USER}:{FAKE_URL_PASS}@host.example/x", FAKE_URL_PASS),
    (f"GET /api?apikey={FAKE_API}&t=search", FAKE_API),
    (f"GET /dl?passkey={FAKE_API}", FAKE_API),
    (f"Authorization: Bearer {FAKE_BEARER}", FAKE_BEARER),
    (f"Authorization: Basic {FAKE_BEARER}==", FAKE_BEARER),
    (f"X-Api-Key: {FAKE_API}", FAKE_API),
    (f'{{"password": "{FAKE_QBIT_PASS}"}}', FAKE_QBIT_PASS),
    (f"password={FAKE_QBIT_PASS} user=a", FAKE_QBIT_PASS),
    (f"token {FAKE_JWT} trailing", FAKE_JWT),
    (f"contact {FAKE_EMAIL} please", FAKE_EMAIL),
    ("ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8", "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"),
])
def test_scrub_text_removes_secrets(raw, leaked):
    out = sb.scrub_text(raw)
    assert leaked not in out
    assert sb.REDACTED in out or "<email>" in out


def test_scrub_text_keeps_url_shape_and_hashes():
    out = sb.scrub_text("http://u:p@127.0.0.1:9/api/v2/info")
    assert out == f"http://{sb.REDACTED}@127.0.0.1:9/api/v2/info"
    sha1 = "da39a3ee5e6b4b0d3255bfef95601890afd80709"
    assert sb.scrub_text(f"torrent {sha1} done") == f"torrent {sha1} done"


def test_scrub_text_is_idempotent():
    once = sb.scrub_text(f"apikey={FAKE_API}")
    assert sb.scrub_text(once) == once


@pytest.mark.parametrize("raw, leaked", [
    (r"C:\Users\Fakeperson\Documents\roms\mario.zip", "Fakeperson"),
    ("/home/fakeperson/Downloads/mario.zip", "fakeperson"),
    ("/Users/fakeperson/Library/x", "fakeperson"),
    ("\\\\NAS-fake\\private-share\\roms", "private-share"),
])
def test_scrub_text_replaces_personal_paths(raw, leaked):
    out = sb.scrub_text(raw)
    assert leaked not in out
    assert "<" in out


def test_known_roots_become_placeholders():
    out = sb.scrub_text("scan of /srv/media/roms/snes/Mario.sfc failed",
                        roots={"/srv/media/roms": "<library-1>"})
    assert out == "scan of <library-1>/snes/Mario.sfc failed"


def test_known_secret_literals_are_replaced_even_without_context():
    out = sb.scrub_text(f"the value {FAKE_TOKEN} appeared bare",
                        literals=[FAKE_TOKEN])
    assert FAKE_TOKEN not in out


# --- structured redaction ---------------------------------------------------

def test_redact_value_masks_secret_keys_at_any_depth():
    data = {
        "name": "qBittorrent",
        "password": FAKE_QBIT_PASS,
        "nested": {"api_key": FAKE_API, "_api_key": FAKE_API, "ok": True},
        "list": [{"client_secret": FAKE_TOKEN}, {"title": "fine"}],
        "empty_password": "",
        "Authorization": f"Bearer {FAKE_BEARER}",
        "cookie": "SID=fake",
    }
    out = sb.redact_value(data)
    blob = json.dumps(out)
    for leaked in (FAKE_QBIT_PASS, FAKE_API, FAKE_TOKEN, FAKE_BEARER, "SID=fake"):
        assert leaked not in blob
    assert out["name"] == "qBittorrent"
    assert out["nested"]["ok"] is True
    assert out["list"][1]["title"] == "fine"
    # An unset secret stays visibly unset: "you never entered a key" is a
    # diagnosis, and masking it would hide it.
    assert out["empty_password"] == ""


def test_secret_key_detection_is_not_fooled_by_lookalikes():
    assert sb.is_secret_key("api_key") and sb.is_secret_key("apiKey")
    assert sb.is_secret_key("_password_hash") and sb.is_secret_key("X-Api-Key")
    assert sb.is_secret_key("key")
    assert not sb.is_secret_key("keyboard")
    assert not sb.is_secret_key("author_name")
    assert not sb.is_secret_key("platform")


# --- the whole bundle -------------------------------------------------------

@pytest.fixture
def service(tmp_path):
    lib = tmp_path / "roms"
    lib.mkdir()
    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"),
                  "LIBRARY_PATH": str(lib)})
    svc.store.settings["download_clients"] = [{
        "id": "c1", "type": "qbittorrent", "enable": True,
        "url": f"http://admin:{FAKE_URL_PASS}@127.0.0.1:9",
        "username": "admin", "password": FAKE_QBIT_PASS,
        "save_path": rf"C:\Users\{FAKE_USER}\Downloads"}]
    svc.store.settings["indexers"] = [{
        "id": "i1", "type": "torznab", "enable": True,
        "url": f"http://127.0.0.1:9/1/api?apikey={FAKE_API}",
        "api_key": FAKE_API}]
    svc.store.settings["metadata_providers"] = [{
        "id": "m1", "type": "igdb", "enable": True,
        "client_id": "fake-client-id", "token": FAKE_TOKEN}]
    svc.store.settings["_api_key"] = FAKE_API
    svc.logring.add("WARNING", "romarr.test",
                    f"request failed http://u:{FAKE_URL_PASS}@h/x?token={FAKE_BEARER} "
                    rf"for {FAKE_EMAIL} at C:\Users\{FAKE_USER}\x")
    return svc


def _members(blob: bytes) -> dict[str, str]:
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        return {n: z.read(n).decode("utf-8", "replace") for n in z.namelist()}


def test_bundle_contains_no_fake_secret_in_any_member(service):
    blob = sb.build_bundle(service)
    members = _members(blob)
    assert {"README.txt", "report.json", "status.json", "settings.json",
            "tasks.json", "logs.txt", "environment.json"} <= set(members)
    for name, text in members.items():
        for leaked in (FAKE_API, FAKE_QBIT_PASS, FAKE_TOKEN, FAKE_URL_PASS,
                       FAKE_BEARER, FAKE_EMAIL, FAKE_USER):
            assert leaked not in text, f"{leaked!r} leaked into {name}"
    # The raw archive bytes must not hide it either (stored, not deflated).
    for leaked in (FAKE_API.encode(), FAKE_QBIT_PASS.encode()):
        assert leaked not in blob


def test_bundle_keeps_the_diagnostic_value(service):
    members = _members(sb.build_bundle(service))
    settings = json.loads(members["settings.json"])
    client = settings["download_clients"][0]
    assert client["type"] == "qbittorrent"
    assert client["enable"] is True
    assert "127.0.0.1:9" in client["url"]
    assert "ROMarr" in members["README.txt"]
    env = json.loads(members["environment.json"])
    assert "version" in env and "python" in env


def test_bundle_survives_a_section_that_raises(service, monkeypatch):
    monkeypatch.setattr(service, "status",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    members = _members(sb.build_bundle(service))
    assert "RuntimeError" in members["status.json"]
    assert "settings.json" in members


def test_bundle_never_includes_the_raw_store_file(service):
    members = _members(sb.build_bundle(service))
    assert not any(n.endswith(".json") and n.startswith("romarr.") for n in members)
    assert "romarr.json" not in members


def test_declared_credential_fields_are_removed_even_when_bare_in_a_log(service):
    npsso = "a1" * 32
    service.store.settings["import_lists"] = [
        {"id": "p1", "type": "psn", "enable": True, "npsso": npsso}]
    service.logring.add("WARNING", "romarr.lists", f"sync failed for token value {npsso} twice")
    members = _members(sb.build_bundle(service))
    for name, text in members.items():
        assert npsso not in text, f"npsso leaked into {name}"


def test_global_download_folders_become_placeholders(service, tmp_path):
    private = tmp_path / "private-downloads"
    private.mkdir()
    service.store.settings["download_path"] = str(private)
    service.logring.add("INFO", "romarr.import", f"scanning {private}/Game.zip")
    members = _members(sb.build_bundle(service))
    for name, text in members.items():
        assert "private-downloads" not in text, f"folder leaked into {name}"


def test_a_hung_status_cannot_stop_the_bundle_downloading(service, monkeypatch):
    import threading
    release = threading.Event()
    monkeypatch.setattr(sb, "STATUS_BUDGET_SECONDS", 0.2)
    monkeypatch.setattr(service, "status", lambda: release.wait(5) or {})
    members = _members(sb.build_bundle(service))
    release.set()
    assert "TimeoutError" in members["status.json"]
    assert "settings.json" in members


def test_repeated_bundles_do_not_stack_status_workers(service, monkeypatch):
    import threading
    release = threading.Event()
    calls = []
    monkeypatch.setattr(sb, "STATUS_BUDGET_SECONDS", 0.2)
    monkeypatch.setattr(service, "status", lambda: calls.append(1) or release.wait(5) or {})
    sb.build_bundle(service)
    members = _members(sb.build_bundle(service))
    release.set()
    assert len(calls) == 1
    assert "TimeoutError" in members["status.json"]
