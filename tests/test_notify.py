"""Notifications, and the one thing they say that others cannot.

Nine providers is a table, not nine clients -- almost every one is an HTTP
POST with a differently-shaped body. The tests that matter are the ones about
the *message*: Radarr tells you it grabbed something, and ROMarr can tell you
what it weighed, because the scorer already explained itself.
"""

from __future__ import annotations

import json

import pytest

from romarr import notify
from romarr.notify import (
    NOTIFIERS, Message, Notifier, ON_BAD_DUMP, ON_FAILURE, ON_GRAB, ON_IMPORT,
    failed, grabbed, imported)


@pytest.fixture
def sent(monkeypatch):
    """Capture every outbound request instead of making one."""
    calls = []

    def fake(url, *, data=None, headers=None, method="POST"):
        calls.append({"url": url, "data": data, "headers": headers or {},
                      "method": method})
        return True

    monkeypatch.setattr(notify, "_post", fake)
    return calls


def conn(kind, **kw):
    return {"type": kind, "name": kind, "enable": True,
            "url": f"https://{kind}.test/hook", **kw}


# --- every provider is real ------------------------------------------------

@pytest.mark.parametrize("kind", sorted(NOTIFIERS))
def test_every_provider_sends_something(kind, sent):
    Notifier([conn(kind, token="t", chat_id="1", user="u", channel="1")]).send(
        Message(ON_GRAB, "Chrono Trigger (USA)"))
    assert len(sent) == 1, f"{kind} sent nothing"
    assert sent[0]["url"], kind


@pytest.mark.parametrize("kind", sorted(NOTIFIERS))
def test_every_provider_is_declared_completely(kind):
    spec = NOTIFIERS[kind]
    assert spec["label"] and callable(spec["send"])
    assert spec["fields"] and spec["help"]


def test_discord_sends_the_rendered_text(sent):
    Notifier([conn("discord")]).send(
        Message(ON_GRAB, "Grabbed X", body="SNES", reasons=("+50 good dump",)))
    payload = json.loads(sent[0]["data"])
    assert "Grabbed X" in payload["content"]
    assert "+50 good dump" in payload["content"]


def test_a_generic_webhook_gets_structure_not_prose(sent):
    """Anything consuming this is a program. Handing it a rendered string to
    parse back into fields is what makes generic webhooks useless."""
    Notifier([conn("webhook")]).send(
        Message(ON_GRAB, "Grabbed X", body="SNES", reasons=("+50 a", "-20 b")))
    payload = json.loads(sent[0]["data"])
    assert payload["event"] == ON_GRAB
    assert payload["title"] == "Grabbed X"
    assert payload["reasons"] == ["+50 a", "-20 b"]


def test_ntfy_puts_the_title_in_the_header_where_it_belongs(sent):
    Notifier([conn("ntfy")]).send(Message(ON_GRAB, "Grabbed X", body="SNES"))
    assert sent[0]["headers"]["Title"] == "Grabbed X"
    assert b"SNES" in sent[0]["data"]


def test_telegram_targets_the_bot_api_not_the_configured_url(sent):
    Notifier([{"type": "telegram", "name": "tg", "token": "123:abc",
               "chat_id": "42"}]).send(Message(ON_GRAB, "X"))
    assert "api.telegram.org/bot123:abc/sendMessage" in sent[0]["url"]
    assert json.loads(sent[0]["data"])["chat_id"] == "42"


def test_gotify_carries_the_token_in_the_query(sent):
    Notifier([conn("gotify", token="tok")]).send(Message(ON_GRAB, "X"))
    assert "token=tok" in sent[0]["url"]


# --- event filtering -------------------------------------------------------

def test_a_connection_with_no_event_list_gets_everything():
    """Somebody who just pasted a Discord webhook wants to be told things."""
    assert Notifier.wants({"type": "discord"}, ON_GRAB)
    assert Notifier.wants({"type": "discord"}, ON_FAILURE)


def test_an_empty_event_list_means_nothing():
    """It says exactly what it says. Reading it as "everything" would make
    muting a connection impossible."""
    assert not Notifier.wants({"type": "discord", "events": []}, ON_GRAB)


def test_only_subscribed_events_are_delivered(sent):
    notifier = Notifier([conn("discord", events=[ON_FAILURE])])
    notifier.send(Message(ON_GRAB, "grabbed"))
    assert sent == []
    notifier.send(Message(ON_FAILURE, "failed"))
    assert len(sent) == 1


def test_a_disabled_connection_is_skipped(sent):
    Notifier([conn("discord", enable=False)]).send(Message(ON_GRAB, "X"))
    assert sent == []


# --- failure is never allowed to matter ------------------------------------

def test_a_provider_that_raises_does_not_break_the_send(monkeypatch):
    def boom(url, **kw):
        raise OSError("connection refused")

    monkeypatch.setattr(notify, "_post", boom)
    results = Notifier([conn("discord"), conn("slack")]).send(
        Message(ON_GRAB, "X"))
    assert [r["ok"] for r in results] == [False, False]


def test_one_provider_failing_does_not_stop_the_others(monkeypatch):
    calls = []

    def flaky(url, **kw):
        calls.append(url)
        if "discord" in url:
            raise OSError("nope")
        return True

    monkeypatch.setattr(notify, "_post", flaky)
    results = Notifier([conn("discord"), conn("slack")]).send(
        Message(ON_GRAB, "X"))
    assert len(calls) == 2
    assert [r["ok"] for r in results] == [False, True]


def test_an_unknown_provider_type_is_skipped_not_fatal(sent):
    results = Notifier([{"type": "nonsense", "name": "x"}]).send(
        Message(ON_GRAB, "X"))
    assert results == [] and sent == []


def test_a_webhook_url_is_not_written_to_the_log_in_full(caplog, monkeypatch):
    """A Discord or Slack webhook path IS the credential -- anybody holding it
    can post to that channel. Logging a failure must not leak it."""
    def boom(url, **kw):
        raise OSError("refused")

    monkeypatch.setattr(notify.urllib.request, "urlopen", boom)
    with caplog.at_level("WARNING"):
        notify._post("https://discord.com/api/webhooks/123/SUPERSECRETTOKEN")
    assert "SUPERSECRETTOKEN" not in caplog.text
    assert any(record.getMessage() == "notification to https://discord.com/… failed: refused"
               for record in caplog.records)


# --- the message other tools cannot send -----------------------------------

def test_a_grab_notification_carries_the_reasons_it_was_chosen():
    """The whole point. Radarr says "Grabbed X"; this says what it weighed,
    which is the difference between trusting the automation and checking it."""
    message = grabbed("Chrono Trigger (USA) [!]", "Super Nintendo",
                      "RetroWithin",
                      ["+50 verified good dump [!]", "+40 region usa"])
    text = message.text()
    assert "Chrono Trigger (USA) [!]" in text
    assert "RetroWithin" in text
    assert "+50 verified good dump [!]" in text
    assert "+40 region usa" in text


def test_an_import_notification_reports_the_dat_verdict():
    from romarr.dat import Match

    good = imported("Super Metroid", "SNES",
                    Match("verified", game="Super Metroid (USA)"))
    assert good.event == ON_IMPORT
    assert "verified" in good.text() and "Super Metroid (USA)" in good.text()


def test_a_bad_dump_is_its_own_event_so_it_can_be_routed_separately():
    """Somebody who wants to be paged for a corrupt import and not for every
    successful one needs these to be different events."""
    from romarr.dat import Match

    message = imported("X", "SNES", Match("bad-dump", detail="checksum differs"))
    assert message.event == ON_BAD_DUMP
    assert "BAD DUMP" in message.text()


def test_an_unverified_import_is_still_an_import():
    from romarr.dat import Match

    message = imported("Homebrew", "SNES", Match("unknown"))
    assert message.event == ON_IMPORT
    assert "not in any loaded DAT" in message.text()


def test_a_failure_carries_the_reason():
    assert "no seeders" in failed("X", "no seeders on a public tracker").text()


# --- the editor's Test button (issue #33) -----------------------------------

def test_send_test_reports_delivery_for_an_unsaved_connection(monkeypatch):
    monkeypatch.setattr(notify, "_post", lambda *a, **k: True)
    ok, message = notify.send_test({"type": "discord",
                                    "url": "https://discord.com/api/webhooks/1/x"})
    assert ok and message == "Delivered"


def test_send_test_says_why_it_failed():
    # nothing listens on this port, so the failure is real and local
    ok, message = notify.send_test({"type": "webhook",
                                    "url": "http://127.0.0.1:9/hook"})
    assert not ok
    assert message.startswith("Not delivered: ")
    assert "reach" in message or "HTTP" in message


def test_send_test_asks_for_the_url_instead_of_guessing():
    ok, message = notify.send_test({"type": "discord", "url": ""})
    assert not ok and "URL" in message


def test_send_test_rejects_an_unknown_type():
    assert notify.send_test({"type": "carrier-pigeon"}) == (
        False, "unknown connection type")


def test_only_the_url_field_carries_the_provider_hint():
    """Discord's Username box used to repeat 'A Discord channel webhook URL.'"""
    assert notify.FIELD_HELP["username"] != NOTIFIERS["discord"]["help"]
    assert notify.FIELD_LABELS["url"] == "URL"


def test_discord_webhook_uses_wait_and_disables_implicit_mentions(sent):
    Notifier([conn("discord")]).send(Message(ON_GRAB, "@everyone hello"))
    assert "wait=true" in sent[0]["url"]
    payload = json.loads(sent[0]["data"])
    assert payload["allowed_mentions"] == {"parse": []}
    assert "User-Agent" in sent[0]["headers"]


def test_discord_wait_parameter_is_not_duplicated(sent):
    Notifier([conn("discord", url="https://discord.test/hook?wait=false")]).send(
        Message(ON_GRAB, "hello"))
    assert sent[0]["url"].count("wait=") == 1


def test_test_button_shows_json_reason_from_a_403(monkeypatch):
    import io
    import urllib.error

    def forbidden(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url, 403, "Forbidden", {},
            io.BytesIO(b'{"message":"Unknown Webhook","code":10015}'))
    monkeypatch.setattr(notify.urllib.request, "urlopen", forbidden)
    ok, message = notify.send_test({
        "type": "discord",
        "url": "https://discord.com/api/webhooks/1/secret"})
    assert not ok
    assert "HTTP 403" in message
    assert "Unknown Webhook" in message


@pytest.mark.parametrize("body, detail", [
    (b"Webhook blocked: unauthorized sender\nContact the administrator",
     "Webhook blocked: unauthorized sender Contact the administrator"),
    (b'{"error":"signature required"}', '{"error":"signature required"}'),
    (b"x" * 5000, "x" * 240),
])
def test_test_button_retains_bounded_webhook_failure_details(monkeypatch, body, detail):
    import io
    import urllib.error

    def rejected(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url, 403, "Forbidden", {}, io.BytesIO(body))
    monkeypatch.setattr(notify.urllib.request, "urlopen", rejected)
    ok, message = notify.send_test({
        "type": "webhook", "url": "https://webhook.test/private"})
    assert not ok
    assert message == "Not delivered: the endpoint answered HTTP 403 — " + detail


def test_import_failure_digest_counts_reasons_and_preserves_single_message():
    from romarr.notify import failed, import_digest

    first = failed("Test Game", "already present")
    second = failed("Other Game", "already present")
    third = failed("Third Game", "could not read source")
    assert import_digest([first]) is first
    message = import_digest([first, second, third])
    assert message.event == first.event
    assert message.title == "3 import failures in one scan"
    assert "2 × already present" in message.body
    assert "1 × could not read source" in message.body


# --- Notifiarr (competitor gap map #9) ---------------------------------------

def test_notifiarr_posts_a_passthrough_embed(sent):
    Notifier([{"type": "notifiarr", "name": "n", "token": "abc-123",
               "channel": "735481457153277994"}]).send(
        Message(ON_IMPORT, "Imported Chrono Trigger", body="Verified against No-Intro",
                reasons=("+50 good dump",), platform="snes"))
    assert sent[0]["url"] == notify.NOTIFIARR_URL + "abc-123"
    payload = json.loads(sent[0]["data"])
    assert payload["notification"]["name"] == "ROMarr"
    discord = payload["discord"]
    assert discord["ids"]["channel"] == 735481457153277994
    assert discord["color"] == notify.NOTIFIARR_COLOURS[ON_IMPORT]
    assert discord["text"]["title"] == "Imported Chrono Trigger"
    titles = [f["title"] for f in discord["text"]["fields"]]
    assert titles == ["Platform", "Why"]


@pytest.mark.parametrize("cfg", [{"token": "", "channel": "1"},
                                 {"token": "k", "channel": ""},
                                 {"token": "k", "channel": "#games"}])
def test_notifiarr_refuses_without_key_or_numeric_channel(sent, cfg):
    assert notify._notifiarr(cfg, Message(ON_GRAB, "X")) is False
    assert sent == []
    assert "Notifiarr needs" in notify._last.reason


def test_notifiarr_key_never_reaches_a_log_line():
    assert "abc" not in notify._safe(notify.NOTIFIARR_URL + "abc")
