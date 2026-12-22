"""Email connector: the SMTP dialogue a mail server sees, played by RawServer."""

from __future__ import annotations

import base64
import email
import email.policy
import smtplib
import socket

import pytest
from connector_harness import RawServer

from romarr import notify
from romarr.connectors import smtp
from romarr.notify import Message

SEND = smtp.CONNECTORS[0].send


@pytest.fixture(autouse=True)
def smtp_client_identity(monkeypatch):
    """Loopback SMTP tests use a fixed greeting name without runner DNS."""
    monkeypatch.setattr(socket, "getfqdn", lambda: "romarr.test")


class SMTPPlayer:
    """Plays a small SMTP server: answers each complete command line once."""

    def __init__(self, extensions=(b"AUTH PLAIN LOGIN", b"8BITMIME"), *,
                 auth=b"235 2.7.0 Accepted", mail=b"250 2.1.0 OK",
                 rcpt=b"250 2.1.5 OK", starttls=False):
        self.extensions = list(extensions) + ([b"STARTTLS"] if starttls else [])
        self.replies = {b"AUTH": auth, b"MAIL": mail, b"RCPT": rcpt}
        self.answered = 0
        self.in_data = False
        self.tls = False

    def __call__(self, got: bytes):
        if not got:
            return b"220 mail.test ESMTP ready\r\n"
        if self.tls:                       # a TLS hello arrived: answer nonsense
            return b"this is not TLS\r\n"
        out = []
        for line in got.split(b"\r\n")[:-1][self.answered:]:
            self.answered += 1
            if self.in_data:
                if line == b".":
                    self.in_data = False
                    out.append(b"250 2.0.0 Queued")
                continue
            verb = line.split(b" ", 1)[0].upper()
            if verb == b"EHLO":
                names = [b"mail.test", *self.extensions]
                out.extend(b"250-" + name for name in names[:-1])
                out.append(b"250 " + names[-1])
            elif verb in self.replies:
                out.append(self.replies[verb])
            elif verb == b"DATA":
                self.in_data = True
                out.append(b"354 End data with <CR><LF>.<CR><LF>")
            elif verb == b"STARTTLS":
                self.tls = True
                out.append(b"220 2.0.0 Ready to start TLS")
            elif verb in (b"RSET", b"NOOP"):
                out.append(b"250 2.0.0 OK")
            elif verb == b"QUIT":
                out.append(b"221 2.0.0 Bye")
            else:
                out.append(b"502 5.5.2 Unknown command")
        return b"".join(reply + b"\r\n" for reply in out) or None


def cfg(port, **kw):
    return {"type": "email", "name": "Email", "server": f"127.0.0.1:{port}",
            "mode": "plain", "from": "ROMarr <romarr@example.com>",
            "to": "a@example.com, Wade <b@example.com>", **kw}


def mail_in(dialogue: bytes) -> email.message.EmailMessage:
    """The mail between DATA and the closing dot (smtplib sends verbs in lower case)."""
    data = dialogue.split(b"\r\ndata\r\n", 1)[1].split(b"\r\n.\r\n", 1)[0]
    return email.message_from_bytes(data, policy=email.policy.default)


def commands(dialogue: bytes) -> bytes:
    """The dialogue with SMTP verbs compared case-insensitively."""
    return dialogue.lower()


GRAB = Message("grab", "Grabbed Pokémon Red (USA) <script>", body="Game Boy",
               reasons=("+50 verified good dump [!]",), url="https://r.example/#queue")


def test_plain_relay_gets_a_multipart_mail_to_every_recipient():
    with RawServer(script=SMTPPlayer()) as srv:
        assert SEND(cfg(srv.port), GRAB), notify._last.reason
        dialogue = srv.wait()
    said = commands(dialogue)
    assert b"mail from:<romarr@example.com>" in said
    assert b"rcpt to:<a@example.com>" in said and b"rcpt to:<b@example.com>" in said
    assert b"auth" not in said and said.rstrip().endswith(b"quit")
    mail = mail_in(dialogue)
    assert mail["Subject"] == "Grabbed Pokémon Red (USA) <script>"
    assert mail["From"] == "ROMarr <romarr@example.com>"
    assert mail["To"] == "a@example.com, Wade <b@example.com>"
    assert mail["Message-ID"].endswith("@example.com>") and mail["Date"]
    assert mail.get_content_type() == "multipart/alternative"
    text = mail.get_body(("plain",)).get_content()
    assert "Game Boy" in text and "+50 verified good dump [!]" in text
    assert "https://r.example/#queue" in text
    page = mail.get_body(("html",)).get_content()
    assert "&lt;script&gt;" in page and "<script>" not in page
    assert 'href="https://r.example/#queue"' in page


def test_the_wire_is_seven_bit_clean_for_old_relays():
    with RawServer(script=SMTPPlayer()) as srv:
        assert SEND(cfg(srv.port), GRAB)
        dialogue = srv.wait()
    assert all(byte < 128 for byte in dialogue)


def test_ssl_mode_logs_in_then_sends(monkeypatch):
    monkeypatch.setattr(smtplib, "SMTP_SSL", lambda host, port, timeout=None, context=None:
                        smtplib.SMTP(host, port, timeout=timeout))
    with RawServer(script=SMTPPlayer()) as srv:
        assert SEND(cfg(srv.port, mode="ssl", user="romarr@example.com",
                        password="app pass"), GRAB), notify._last.reason
        dialogue = srv.wait()
    login = base64.b64encode(b"\0romarr@example.com\0app pass")
    assert b"AUTH PLAIN " + login in dialogue
    said = commands(dialogue)
    assert said.index(b"auth plain") < said.index(b"mail from")


def test_starttls_stops_when_the_server_cannot_encrypt():
    with RawServer(script=SMTPPlayer()) as srv:
        assert not SEND(cfg(srv.port, mode="starttls", user="u@example.com",
                            password="secret"), GRAB)
        dialogue = srv.wait()
    assert "does not offer STARTTLS" in notify._last.reason
    assert b"auth" not in commands(dialogue) and b"mail from" not in commands(dialogue)


def test_a_failed_tls_handshake_sends_nothing_in_the_clear():
    with RawServer(script=SMTPPlayer(starttls=True)) as srv:
        assert not SEND(cfg(srv.port, mode="starttls", user="u@example.com",
                            password="secret"), GRAB)
        dialogue = srv.wait()
    assert "TLS with the mail server failed" in notify._last.reason
    said = commands(dialogue)
    assert b"starttls" in said and b"auth" not in said and b"secret" not in said


def test_a_refused_login_explains_app_passwords(monkeypatch):
    monkeypatch.setattr(smtplib, "SMTP_SSL", lambda host, port, timeout=None, context=None:
                        smtplib.SMTP(host, port, timeout=timeout))
    player = SMTPPlayer(auth=b"535 5.7.8 Username and Password not accepted")
    with RawServer(script=player) as srv:
        assert not SEND(cfg(srv.port, mode="ssl", user="u@example.com", password="x"), GRAB)
        srv.wait()
    assert "535" in notify._last.reason and "app password" in notify._last.reason


def test_a_server_that_wants_a_login_says_so():
    with RawServer(script=SMTPPlayer(mail=b"530 5.7.0 Authentication Required")) as srv:
        assert not SEND(cfg(srv.port), GRAB)
        srv.wait()
    assert "wants a login" in notify._last.reason and "530" in notify._last.reason


def test_refused_recipients_are_reported_with_the_servers_code():
    with RawServer(script=SMTPPlayer(rcpt=b"550 5.1.1 No such user")) as srv:
        assert not SEND(cfg(srv.port), GRAB)
        srv.wait()
    assert "refused the recipients" in notify._last.reason
    assert "550 5.1.1 No such user" in notify._last.reason


def test_recipients_tolerate_semicolons_and_stray_commas():
    with RawServer(script=SMTPPlayer()) as srv:
        assert SEND(cfg(srv.port, to="a@example.com; b@example.com,,"), GRAB)
        said = commands(srv.wait())
    assert b"rcpt to:<a@example.com>" in said and b"rcpt to:<b@example.com>" in said


@pytest.mark.parametrize("field, text", [
    ("from", "romarr@example.com\r\nBcc: victim@example.net"),
    ("to", "a@example.com\nBcc: victim@example.net"),
])
def test_line_breaks_in_addresses_are_refused(field, text):
    assert not SEND(cfg(9, **{field: text}), GRAB)
    assert "line break" in notify._last.reason


def test_a_line_break_in_the_subject_is_refused():
    assert not SEND(cfg(9), Message("grab", "Grabbed x\r\nBcc: victim@example.net"))
    assert "subject contains a line break" in notify._last.reason


def test_plain_mode_never_sends_a_password():
    assert not SEND(cfg(9, user="u@example.com", password="secret"), GRAB)
    assert "will not send a password" in notify._last.reason


@pytest.mark.parametrize("server", ["smtp://mail.example.com", "mail.example.com:99999",
                                    "mail example.com", "user@mail.example.com:587",
                                    "mail.example.com/x", "::1:25"])
def test_a_server_that_is_not_host_port_is_refused(server):
    assert not SEND(cfg(9, server=server), GRAB)
    assert "host:port" in notify._last.reason


def test_host_port_parsing_and_default_ports():
    assert smtp._host_port("smtp.gmail.com:587", 25) == ("smtp.gmail.com", 587)
    assert smtp._host_port("mail.example.com", 465) == ("mail.example.com", 465)
    assert smtp._host_port("[::1]:2525", 25) == ("::1", 2525)
    assert smtp._host_port("[not:v6]:25", 25) is None


def test_missing_fields_and_bad_values_are_named():
    assert not SEND(cfg(9, to=""), GRAB)
    assert "To" in notify._last.reason
    assert not SEND(cfg(9, mode="tls"), GRAB)
    assert "starttls, ssl or plain" in notify._last.reason
    assert not SEND(cfg(9, to="not an address"), GRAB)
    assert "email addresses" in notify._last.reason
    assert not SEND(cfg(9, mode="ssl", password="secret"), GRAB)
    assert "no username" in notify._last.reason


def test_a_down_server_does_not_raise():
    assert not SEND(cfg(9), GRAB)
    assert "could not reach the mail server" in notify._last.reason


def test_default_smtp_security_never_falls_back_to_plaintext():
    """Verify that the default SMTP security mode rejects plaintext delivery when STARTTLS is unavailable."""
    with RawServer(script=SMTPPlayer()) as srv:
        assert not SEND(cfg(srv.port, mode=""), GRAB)
        dialogue = srv.wait()
    assert "does not offer STARTTLS" in notify._last.reason
    assert b"auth" not in commands(dialogue) and b"mail from" not in commands(dialogue)


def test_plain_relay_warns_without_exposing_message_details(caplog):
    """Verify that plaintext relay delivery logs a warning without exposing message content or recipient details."""
    with RawServer(script=SMTPPlayer()) as srv:
        assert SEND(cfg(srv.port), GRAB)
        srv.wait()
    assert "unencrypted relay delivery" in caplog.text
    assert GRAB.title not in caplog.text
    assert "a@example.com" not in caplog.text


def test_prefer_tls_preserves_relays_without_starttls(caplog):
    """Verify that prefer_tls mode allows plaintext relay when STARTTLS is unavailable, while logging a warning."""
    with RawServer(script=SMTPPlayer()) as srv:
        assert SEND(cfg(srv.port, mode="prefer_tls"), GRAB)
        said = commands(srv.wait())
    assert b"mail from" in said and b"auth" not in said
    assert "unencrypted relay delivery" in caplog.text


def test_prefer_tls_does_not_send_credentials():
    """Verify that prefer_tls mode rejects sending credentials without an encrypted connection."""
    assert not SEND(cfg(9, mode="prefer_tls", user="u@example.com", password="secret"), GRAB)
    assert "use starttls or ssl" in notify._last.reason


def test_prefer_tls_never_downgrades_after_failed_upgrade(caplog):
    """Verify that prefer_tls mode does not downgrade to plaintext after a failed STARTTLS upgrade."""
    with RawServer(script=SMTPPlayer(starttls=True)) as srv:
        assert not SEND(cfg(srv.port, mode="prefer_tls"), GRAB)
        said = commands(srv.wait())
    assert b"starttls" in said and b"mail from" not in said and b"auth" not in said
    assert "TLS with the mail server failed" in notify._last.reason
    assert "unencrypted relay delivery" not in caplog.text


def test_prefer_tls_uses_verified_tls_context_before_mail(monkeypatch, caplog):
    """Verify that prefer_tls mode uses a verified TLS context before sending mail."""
    import ssl
    calls = []
    original_send = smtplib.SMTP.send_message

    def mock_upgrade(self, *, context):
        """Mock STARTTLS upgrade to verify TLS context configuration."""
        assert context.check_hostname
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.minimum_version >= ssl.TLSVersion.TLSv1_2
        calls.append("tls")

    def checked_send(self, *args, **kwargs):
        """Mock send_message to verify TLS upgrade occurs before mail transmission."""
        assert calls == ["tls"]
        calls.append("mail")
        return original_send(self, *args, **kwargs)

    monkeypatch.setattr(smtplib.SMTP, "starttls", mock_upgrade)
    monkeypatch.setattr(smtplib.SMTP, "send_message", checked_send)
    with RawServer(script=SMTPPlayer(extensions=(b"STARTTLS",))) as srv:
        assert SEND(cfg(srv.port, mode="prefer_tls"), GRAB)
        said = commands(srv.wait())
    assert b"quit" in said
    assert calls == ["tls", "mail"]
    assert "unencrypted relay delivery" not in caplog.text
