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


def test_bundle_removes_encoded_overlapping_and_nested_secrets(service):
    """Inspect every member, including literal and URL-encoded credentials."""
    from urllib.parse import quote, quote_plus

    short = "testing-credential"
    long = short + " / extra"
    nested = "value in nested credential"
    service.store.settings["api_key"] = short
    service.store.settings["password"] = long
    service.store.settings["credentials"] = {"arbitrary": [nested]}
    service.logring.add("WARNING", "romarr.test",
                        f"unexpected {long} {short} {quote(long, safe='')} "
                        f"{quote_plus(long)} {quote_plus(nested)}")
    service.logring.add("WARNING", "romarr.test",
                        'Cookie: SID=unknown-cookie-one; session=unknown-cookie-two')
    service.logring.add("WARNING", "romarr.test",
                        'password="unknown secret with spaces"')
    members = _members(sb.build_bundle(service))
    for name, text in members.items():
        for secret in (short, long, nested, quote(long, safe=""), quote_plus(long),
                       quote_plus(nested), "unknown-cookie-one", "unknown-cookie-two",
                       "unknown secret with spaces", " / extra"):
            assert secret not in text, name


def test_bundle_logs_failed_section_before_collected_logs(service, monkeypatch, caplog):
    """A collection error leaves a sanitized warning in the same ZIP."""
    def broken():
        raise RuntimeError("private /custom/folder password=private-password")

    monkeypatch.setattr(service, "safe_settings", broken)
    with caplog.at_level("WARNING"):
        members = _members(sb.build_bundle(service))
    assert json.loads(members["settings.json"])["error"] == "RuntimeError: could not be collected"
    assert "Health support bundle settings unavailable (RuntimeError)" in members["logs.txt"]
    assert "private-password" not in members["logs.txt"]


def test_hung_settings_section_does_not_stack_workers(service, monkeypatch):
    """Other sections have the same bounded collection protection as status."""
    import threading

    release = threading.Event()
    calls = []
    monkeypatch.setattr(sb, "STATUS_BUDGET_SECONDS", .15)
    monkeypatch.setattr(service, "safe_settings", lambda: calls.append(1) or release.wait(5))
    try:
        first = _members(sb.build_bundle(service))
        second = _members(sb.build_bundle(service))
        assert len(calls) == 1
        assert "TimeoutError" in first["settings.json"]
        assert "TimeoutError" in second["settings.json"]
    finally:
        release.set()
        for thread in service._bundle_inflight.values():
            thread.join(2)


def test_url_credentials_with_multiple_at_signs_are_removed():
    """The userinfo boundary is the final at-sign before the host."""
    assert sb.scrub_text("https://user:private@more@host.example/path") == (
        "https://<redacted>@host.example/path")


@pytest.mark.parametrize("suffix", ["?contact=alice@example.org", "#contact=alice@example.org"])
def test_url_credentials_preserve_host_at_query_or_fragment(suffix):
    """An at-sign beyond the authority is not part of URL userinfo."""
    assert sb.scrub_text("https://user:fixture@host.example" + suffix) == (
        "https://<redacted>@host.example" + suffix.replace("alice@example.org", "<email>"))


@pytest.mark.parametrize("encoded", ["aa%2Bbb%2fcc", "aa%2bbb%2Fcc", "aa%2Bbb%2Fcc"])
def test_mixed_case_percent_escaped_credentials(encoded):
    """Percent-escape hex digits are case-insensitive, unlike the secret itself."""
    assert sb.scrub_text(encoded, literals=["aa+bb/cc"]) == sb.REDACTED
    assert sb.scrub_text("AA%2Bbb%2fcc", literals=["aa+bb/cc"]) == "AA%2Bbb%2fcc"


@pytest.mark.parametrize("encoded", [
    "alpha+beta%20gamma", "alpha%20beta+gamma",
    "alpha+beta+gamma", "alpha%20beta%20gamma",
])
def test_mixed_space_encoded_credentials(encoded):
    """Each encoded space may independently use a plus or percent escape."""
    assert sb.scrub_text(encoded, literals=["alpha beta gamma"]) == sb.REDACTED
    assert sb.scrub_text("Alpha+beta%20gamma", literals=["alpha beta gamma"]) == "Alpha+beta%20gamma"


def test_space_encoding_preserves_longer_overlapping_secrets():
    """Variable-length space matches cannot hide a longer literal match."""
    assert sb.scrub_text("a+b+cD", literals=["a b c", "a+b+cD"]) == sb.REDACTED
    assert sb.scrub_text("a%2Bb+c%20d", literals=["a+b c d"]) == sb.REDACTED
    assert sb.scrub_text("a+b+c%20d", literals=["a+b c d"]) == "a+b+c%20d"


@pytest.mark.parametrize("encoded", [
    "alpha/beta%2Bgamma%20delta%20echo",
    "alpha/beta%2Bgamma+delta%20echo",
    "alpha%2fbeta%2bgamma+delta%20echo",
    "alpha/beta%2bgamma%20delta+echo",
])
def test_slash_preserving_encoded_credentials(encoded):
    """Path quoting can retain slashes and independently encode spaces."""
    assert sb.scrub_text(encoded, literals=["alpha/beta+gamma delta echo"]) == sb.REDACTED


def test_slash_encoding_preserves_longer_overlapping_secrets():
    """A slash-preserving form cannot hide a longer matching credential."""
    assert sb.scrub_text("a/b%2BcD", literals=["a/b+c", "a/b%2BcD"]) == sb.REDACTED
    assert sb.scrub_text("a/b%2Fc", literals=["a/b/c"]) == sb.REDACTED


def test_quoted_credential_escaped_backslashes():
    """Quoted field scrubbing accepts escaped characters without leaking suffixes."""
    raw = r'password="very\\private \"quoted\" value"'
    assert sb.scrub_text(raw) == 'password="<redacted>"'


def test_overlapping_literals_and_root_are_masked_as_original_ranges():
    """No unmatched suffix survives a secret overlap or a secret within a root."""
    assert sb.scrub_text("abcde", literals=["abc", "cde"]) == sb.REDACTED
    assert sb.scrub_text("/mnt/private-ABCD/library/file", literals=["ABCD"],
                         roots={"/mnt/private-ABCD/library": "<library>"}) == "<library>/file"
    assert sb.scrub_text("/mnt/library-archive/file",
                         roots={"/mnt/library": "<library>"}) == "/mnt/library-archive/file"


def test_exact_numeric_credentials_are_removed_but_counts_remain_numeric():
    """Known scalar credential values cannot survive under innocent names."""
    result = sb.redact_value({"count": 42, "code": 123456, "other": 123456.0,
                              "items": [123456, 1234567, True]},
                             literals=["123456"])
    assert result == {"count": 42, "code": sb.REDACTED, "other": sb.REDACTED,
                      "items": [sb.REDACTED, 1234567, True]}


def test_bundle_fails_closed_on_unavailable_redaction_context(service, monkeypatch):
    """No diagnostics are exported if root/secret discovery fails or hangs."""
    import threading

    release = threading.Event()
    calls = []
    monkeypatch.setattr(sb, "STATUS_BUDGET_SECONDS", .1)
    monkeypatch.setattr(sb, "known_roots", lambda *_: calls.append(1) or release.wait(5))
    partial = []
    service.logring.add("WARNING", "romarr.test", f"private diagnostic {FAKE_API}")
    try:
        for _ in range(2):
            members = _members(sb.build_bundle(service, on_partial=lambda: partial.append(True)))
            for name, text in members.items():
                if name != "README.txt":
                    assert "Redaction context unavailable; section omitted" in text
                assert FAKE_API not in text
        assert len(calls) == 1 and partial == [True, True]
    finally:
        release.set()
        service._bundle_inflight["redaction"].join(2)


def test_numeric_and_overlapping_secrets_are_removed_from_zip(service, monkeypatch):
    """Inspect real ZIP members for numeric credentials and embedded-root fragments."""
    service.store.settings.update({"password": "abc", "api_key": "cde", "client_secret": 123456})
    service.store.settings["download_path"] = "/mnt/private-abc/library"
    monkeypatch.setattr(service, "status", lambda: {"counter": 42, "value": 123456})
    service.logring.add("WARNING", "romarr.test", "abcde /mnt/private-abc/library/x")
    members = _members(sb.build_bundle(service))
    for name, text in members.items():
        assert "abcde" not in text and "/mnt/private-" not in text, name
        assert "123456" not in text, name
    status = json.loads(members["status.json"])
    assert status == {"counter": 42, "value": sb.REDACTED}


def test_short_known_literal_cannot_hide_an_unrelated_credential():
    """All credential shape matches operate on the original input."""
    for label, literal, expected in (("token", "t", "<redacted>oken"),
                                     ("apikey", "k", "api<redacted>ey")):
        assert sb.scrub_text(f"{label}=external-credential", literals=[literal]) == (
            f"{expected}=<redacted>")


def test_bundle_masks_literal_plus_and_encoded_plus_in_nested_password(service):
    """Both original and encoded nested passwords disappear from all ZIP files."""
    sample = "nested+credential"
    encoded = "nested%2Bcredential"
    service.store.settings["credentials"] = {"provider": {"password": sample}}
    service.logring.add("WARNING", "romarr.test", f"private diagnostic {sample} {encoded}")
    for name, text in _members(sb.build_bundle(service)).items():
        assert sample not in text and encoded not in text, name
