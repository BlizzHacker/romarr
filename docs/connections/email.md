# Email (SMTP) connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Mails grabs, imports and failures to one or more addresses through any SMTP server: Gmail, Outlook, your own server or your router's relay.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[Discord](https://discord.gg/ZVzTpDjNV7)**

## What it does

Send each event as a mail through any SMTP server.

| Event | What it is about |
|---|---|
| `grab` | **Grabbed Chrono Trigger (USA)**, the platform and indexer, and the scorer's reasons |
| `import` | the import and whether the bytes verified against a DAT |
| `upgrade` | a better copy replaced the one you had |
| `failure` | what failed and why |
| `bad-dump` | an import that did not match any DAT entry |
| `update` | a newer ROMarr is out |

Every event is sent unless you narrow the connection's event list. When ROMarr knows its public address (**Settings > General > Public URL**), messages carry a link to the page they are about.

## Turn it on

1. In ROMarr open **Settings > Connections**, find **Email (SMTP)** under **More connection types > Push and mail** and select **Turn on**.
2. Select **Add Connection > Email (SMTP)** and fill in the settings below.
3. Select **Test**. ROMarr sends a test message.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Email (SMTP) connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `server` | text | yes | SMTP Server: The mail server as host:port, e.g. smtp.gmail.com:587. Without a port ROMarr uses 587 (starttls), 465 (ssl) or 25 (plain/prefer_tls). Your mail provider lists it under SMTP or outgoing mail. |
| `mode` | text | no | Security: starttls (default, port 587) or ssl (port 465) require encryption. For a trusted relay without login, prefer_tls (port 25) upgrades when offered; plain disables encryption. Without TLS, addresses and message contents can be read on the network. |
| `user` | text | no | Username: Optional. The login for the mail server, usually your full email address. Empty sends without logging in. |
| `password` | secret | no | Password: The mail account's password. Gmail and Outlook need an app password (Google Account > Security > App passwords) rather than your normal one. |
| `from` | text | yes | From: The sender, e.g. ROMarr <romarr@example.com>. Many servers only accept the address you log in with. |
| `to` | text | yes | To: Who gets the mail; several addresses separated by commas. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`password`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Gmail, Outlook, Fastmail, a self-hosted Postfix or the relay on your router: anything that speaks SMTP. Uses Python's own `smtplib`, so it runs everywhere ROMarr does. The mail is multipart: a plain-text part, and an HTML part with every value escaped.

Security modes:

- `starttls` (the default, usually port 587) upgrades the connection to TLS before logging in, and stops if the server cannot;
- `ssl` (usually port 465) is TLS from the first byte;
- `prefer_tls` (usually port 25) attempts STARTTLS when offered. It permits unauthenticated plaintext only when the server does not advertise STARTTLS, logs a warning, and never retries in plaintext after a failed upgrade. An active attacker could remove the STARTTLS advertisement, so use required TLS for confidential mail;
- `plain` preserves explicitly configured unencrypted relay delivery, with a warning. Neither relay mode permits credentials. Existing configurations are unchanged.

Before downgrading to a ROMarr version that does not support `prefer_tls`, change each saved connection using that mode to a supported, secure mode (prefer required `starttls` or `ssl`), test the connection, and save it. Older versions reject the new mode instead of silently downgrading encryption.

Certificates are always checked. Line breaks in the subject, sender or recipients are refused, so nothing can smuggle extra headers into the mail.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Email (SMTP).

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_smtp.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Email (SMTP):** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

SMTP is an Internet standard (RFC 5321); this connector uses Python's smtplib. This connector is written for ROMarr against the service's public API ([reference](https://www.rfc-editor.org/rfc/rfc5321)); no third-party code is included.
