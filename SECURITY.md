# Security

ROMarr runs on home servers next to download clients, library servers and
private services, and it holds credentials for all of them. This document says
what it protects, what it does not, and how to report a problem.

It is written to be checkable. Where it claims a property, there is a test
named for it; where something is not protected, it says so plainly rather than
implying otherwise.

## Reporting a vulnerability

Report privately through GitHub's
[security advisories](https://github.com/BlizzHacker/romarr/security/advisories/new).
Please do not open a public issue for anything exploitable.

Include what you were running, what you did, and what happened. A proof of
concept helps but is not required — a clear description of the mechanism is
enough to act on.

Expect an acknowledgement within a week. Fixes go to `main` with a regression
test, and the advisory is published once a release carrying the fix exists.
Credit is given unless you ask otherwise.

## Supported versions

Fixes land on `main` and in the next release. Only the latest release is
supported; there are no backports to older tags.

**Anything at or below `v0.7.0` has no authentication at all** — its API
answers whoever reaches the port, on a service that queues downloads and writes
to the filesystem. If you installed from a release tarball on or before
2026-08-02, upgrade. The Proxmox installer refuses to deploy a build without
`romarr/auth.py`, and so does its updater — an update that silently replaces an
authenticated build with an open one is worse than an install that does,
because the operator has already decided the thing is safe to leave running.

## What ROMarr is

An acquisition and automation service. It searches indexers, hands releases to
a download client, verifies finished files against No-Intro and Redump DATs,
and files them into a library server.

That means it is **administrator-facing software**. It deliberately reaches
arbitrary operator-supplied addresses — your Prowlarr, your qBittorrent, your
RomM — and most of them are on RFC1918 addresses. ROMarr does not and will not
block private-range destinations, because doing so would break its entire
purpose. The boundary that matters is not "which addresses may be reached" but
"who may ask ROMarr to reach them", which is authentication.

## Authentication

Required by default. There is no configuration mistake that produces an open
install; the only way off is explicit.

- A fresh install is **unclaimed**: the first visit to the web UI sets the
  password. `POST /api/v1/setup` is open only while unclaimed and answers `409`
  afterwards, so it is a one-shot rather than a standing unauthenticated
  password reset.
- Setting `ROMARR_PASSWORD` or your own `ROMARR_API_KEY` claims the install
  before it serves a request, leaving no unclaimed window. This is what a
  container template should do.
- Passwords are hashed with scrypt (N=2^14, r=8, p=1), never stored plaintext.
- Browsers hold an HMAC-signed session cookie: `HttpOnly`, `SameSite=Strict`,
  `Path=/`. `SameSite=Strict` is what stands in for CSRF tokens — another site
  cannot make an authenticated request even if it knows the URL.
- The cookie is not `Secure`, because ROMarr is normally plain HTTP on a LAN
  and a `Secure` cookie would never be stored. Put it behind TLS if it leaves
  your network.
- API clients present `X-Api-Key`, `Authorization: Bearer` or `?apikey=`. The
  query form exists for senders that cannot set headers; it will appear in
  proxy logs, so prefer a header.
- TOTP (RFC 6238) gates interactive sign-in. It deliberately does not gate the
  API key: a script cannot be prompted, and a key is already high-entropy.
- Login is rate limited. Wrong credentials return `401` without revealing
  which of password or key was wrong.
- A state file ROMarr cannot **read** stops it starting. This is an
  authentication property, not a housekeeping one, and it was got wrong: an
  unreadable `romarr.json` — the normal result of a root-owned file under a
  container running as `PUID` — used to be treated the same as a corrupt one,
  so ROMarr started from defaults and saved over it. The API key was
  regenerated, the history emptied, and **the install came back unclaimed**, so
  the next person to reach the port set the password. That was a configuration
  mistake that produced an open install, and the paragraph above was therefore
  not true. It is now two guards: the Docker entrypoint owns `/config`
  recursively and refuses to start if the state file is still unreadable, and
  the application refuses to start on an unreadable state file however it was
  launched. A file that is merely *unparseable* still falls back to defaults,
  because nothing in it can be handed back.

Constant public assets (`/favicon.ico`, `/favicon.svg`, `/manifest.webmanifest`,
`/service-worker.js`, `/app-icon-192.png`, `/app-icon-512.png`) contain no user
data. The service worker does not intercept requests or cache responses.

Exactly fifteen routes answer without a credential, apart from constant static assets (this count is
asserted against the code, not maintained by hand):

| Route | Why |
|---|---|
| `/` | Serves the sign-in or setup screen when you are not signed in, the app when you are. |
| `/login` | The sign-in screen. It has to answer somebody holding nothing. |
| `/link` | Where a peering invitation link lands. A **constant page** — see below. |
| `/api/v1/login` | Exchanges a password or key for a session. |
| `/api/v1/setup` | First-run claim. Open only while unclaimed; `409` after. |
| `/api/health` | Container health checks have no credential to offer. |
| `/api/v1/connect/steam/return` | Steam's OpenID redirect. It *cannot* carry the session cookie — see below. |
| `/oidc/login` | Starts the OIDC round trip. There is no session yet — getting one is the point. Its only output is a redirect to the IdP plus three short-lived http-only cookies. |
| `/oidc/callback` | The IdP's redirect back. Cross-site by nature, so the `SameSite=Strict` session cookie does not ride it; it authenticates with the state/nonce/PKCE cookies instead — see below. |
| `/api/v1/peer/accept` | A peer redeeming an invitation you minted. Carries the one-time secret or the claim code. |
| `/api/v1/peer/shelf` | A peer reading what you share. Requires peer id + token. |
| `/api/v1/peer/saves` | A linked ROMarr syncing its game saves. Requires peer id + token, and only answers a peer you allowed to keep saves here. |
| `/api/v1/peer/netplay`, `/api/v1/peer/netplay/invite` | A peer proposing a session. Requires peer id + token. |
| `/api/v1/cloud/oauth/callback` | Google's or Microsoft's redirect back from a built-in cloud sign-in that uses this ROMarr's own address. Cross-site by nature, so the `SameSite=Strict` session cookie does not ride it; it completes only a sign-in this ROMarr started, matched by its single-use, unguessable `state` (with PKCE), and its query string is kept out of the access log. |

**The three peer routes are open to the *session* gate and closed to
everyone without a peer credential.** They are called by another server,
not by a person with a browser, so requiring the operator's session cookie
would make federation impossible. Each authenticates differently instead:

- `/api/v1/peer/accept` requires the **one-time invitation secret** you
  minted and sent out of band, or the **short claim code** that is the other
  half of the same invitation. Either way it is single-use and compared in
  constant time. Redeeming it does not grant access to anything — the peer is
  held **unconfirmed** until you confirm it, so a leaked invitation is
  recoverable rather than final. See *Invitation links and claim codes*.
- `/api/v1/peer/shelf` and `/api/v1/peer/netplay` require an
  `X-Peer-Id` + `X-Peer-Token` pair issued to exactly one peer, compared
  in constant time. An unconfirmed peer authenticates as nobody, and a
  confirmed peer with the default `scope: none` sees an empty shelf, so
  neither route leaks anything by existing.
- `/api/v1/peer/saves` requires the same peer id + token pair, and answers
  `403` unless you ticked "They may keep their saves here" for that peer
  (off by default). Paths are checked against the saves and states folders
  only, uploads are capped at 128 MiB, and a save it replaces is backed up
  first, so a linked ROMarr can never delete or silently overwrite one.
  Protected by `tests/test_save_sync.py`:
  `test_a_linked_romarr_needs_the_owners_permission` (401 and 403),
  `test_saves_sync_both_ways_between_linked_romarrs` (backup and restore),
  `test_serve_put_refuses_a_stale_upload` (409),
  `test_a_cut_off_upload_is_not_stored` (incomplete body) and
  `test_a_path_from_the_other_side_cannot_leave_the_save_folders` (paths) and
  `test_a_declared_upload_over_the_limit_is_refused` (413 for a declared size over 128 MiB).

**`/link` is open because it is a constant.** It takes no parameters, reads
no invitation, touches no state and returns identical bytes to every caller.
It has to be open because the person opening it is *somebody else's* operator,
who has no account here — that is the entire situation the page exists for.
There is nothing behind it to ask, so there is nothing it can be made to say.

### Invitation links and claim codes

An invitation comes in two halves and only one of them is a secret.

- **The link** — `https://your-server/link#i=<invite id>&n=<name>` — carries
  no credential. Everything identifying it is in the **fragment**, which a
  browser never puts on the wire: it does not reach the inviting server's
  access log, it is not in the `Referer` header of whatever the recipient
  clicks next, and the request a chat client makes to render a link preview
  fetches the bare path and learns nothing. Losing this link loses nothing.
- **The claim code** — eight characters, e.g. `K7RM-9TFQ` — is the credential,
  and it is deliberately *not* in the link. URLs go to places credentials must
  not: browser history, the address bar of a shared screen, sync services,
  proxy logs, link unfurlers. So the half that authorises is the half a person
  types, and it can travel by a second channel — voice, SMS, another app.

Eight characters is about forty bits, which is small, so three things carry
the weight instead of length:

1. **The code expires in 15 minutes**, where the invitation itself lives 24
   hours. A code that sits in a chat log all day is a credential sitting in a
   chat log all day. Minting another is one click.
2. **Five wrong codes destroy the invitation.** Guessing is bounded at five
   attempts per invitation, not per address, because rate-limiting by address
   is defeated by having more addresses.
3. **Redeeming still grants nothing.** A correctly guessed code produces a row
   on your Friends page marked *awaiting your confirmation*, and nothing else.
   This is the same mutual-confirmation step that makes a leaked long secret
   recoverable, and it is what makes a short code safe to use at all.

Burning an invitation is also the alarm: the friend it was meant for finds it
gone and tells you, which is how you learn somebody was guessing.

`/api/v1/peer/accept` returns the long peer token to whoever completes the
handshake. That caller has just proved it holds this exact single-use
invitation, and the token it receives opens nothing until you confirm the
peer. It is how a claim code becomes a durable credential — short code in,
long token out, once.

Revocation is one-sided and immediate: deleting a peer invalidates its
token without that peer's cooperation, and touches no other peer's.

Relationships are persisted under `_peers`, tokens included, so they survive
a restart. That table is removed from the config endpoint **by name**,
alongside `_api_key` and `_password_hash` — not by a leading-underscore rule,
because several `_`-prefixed settings (`_romm_url`, `_prowlarr_url`) are
deliberately shown, and such a rule would have hidden the wrong half and
served the tokens. A test asserts no peer token appears in that response.
Invitations are deliberately *not* persisted: they expire in 24 hours, and
keeping them across a restart would only widen the window a leaked one is
useful for. That applies doubly to the wrong-guess counter, which lives on the
invitation — a restart that resurrected an invitation would reset its budget.

`/api/health` returns one bit unauthenticated — it used to return library paths
and client URLs, which is what a health check does not need.

**The Steam return is open because it has to be, and carries its own
credential instead.** The session cookie is `SameSite=Strict`, so when Steam
redirects the browser back to ROMarr the browser deliberately withholds it and
the request arrives with nothing. Loosening the cookie to `Lax` would fix that
one flow by weakening every other route against cross-site requests, so it is
not done. Instead the start of the flow — `/api/v1/connect/steam`, which *is*
authenticated — mints a `state`: 24 bytes of `secrets.token_urlsafe`, single
use, expiring in ten minutes. The return leg is refused without a live one, so
possession of it stands in for the cookie, and it can only have come from a
signed-in session.

Two further checks apply before anything is connected: the identity Steam
asserts must match `https://steamcommunity.com/openid/id/<17 digits>` exactly,
and the whole assertion is posted back to Steam with `check_authentication` and
must come back `is_valid:true`. The parameters arrive through the user's
browser and are treated as attacker-controlled until Steam itself confirms
them.

**The OIDC callback is open for the same reason, and defends itself the same
way — but it cannot borrow Steam's server-side `state`.** `/oidc/login` starts
from a browser with *no* session (getting one is the point), so there is no
authenticated request to hang a one-time token off. The three values the flow
needs instead ride **short-lived, http-only, `SameSite=Lax` cookies** set on
the redirect out and read back on the redirect in:

- **PKCE verifier** — proves the `code` was issued to *this* client. The S256
  challenge went out in the authorize URL; the verifier never leaves ROMarr and
  the browser. A code intercepted in transit is worthless without it.
- **state** — must equal the query `state` the IdP echoed back, or the callback
  is refused as a possible CSRF before any token exchange happens.
- **nonce** — must equal the `nonce` claim *inside* the id_token, binding that
  token to this login so a captured token cannot be replayed into a later flow.

`Lax` (not `Strict`) is deliberate and safe here: the IdP's redirect is a
top-level navigation, which `Lax` cookies ride, and `Lax` still blocks the
cookies on cross-site *subresource* and *POST* requests. The session cookie
stays `Strict`; only these three transient, single-use, non-credential values
are `Lax`, and the callback clears all three on success.

Because the IdP started that navigation, a redirect from the callback is
still cross-site, and the browser would withhold the `Strict` session cookie
it had just been given (#235). So on success the callback answers `200`
with the cookies and a minimal page that refreshes to `/`: that refresh is
started by ROMarr's own page, so it is same-site and the session cookie
goes with it. The page is `Cache-Control: no-store`.

Then the id_token itself is validated claim by claim — `iss` equals the
configured issuer, `aud` contains our client_id, `exp`/`iat` are sane, `azp`
(if present) is us. **Signature verification is mandatory.** Asymmetric
tokens require the IdP's JWKS and an installed cryptography verifier; HS256
requires the configured client secret. Supported algorithms are HS256,
RS256/RS384/RS512 and ES256/ES384/ES512. PS variants and EdDSA are not
supported. TLS alone is insufficient. If native OIDC was configured with verification disabled,
set ROMARR_OIDC_VERIFY_SIGNATURE=true in the server environment. The environment
overrides the saved settings; redeploy or recreate the container, or restart
a source installation with the updated environment before signing in.
The shipped amd64/arm64 Docker images include the verifier; Alpine arm/v7
and source installs without it reject asymmetric tokens. A required group or an
email allowlist is enforced last, and a *missing* `groups` claim fails a group
restriction rather than satisfying it. The client secret is stored write-only
and never returned by any settings response.

Automated coverage uses valid synthetic tokens and mock configurations:
test_valid_asymmetric_id_token_verifies_against_jwks checks RSA;
test_valid_ecdsa_id_token_verifies_against_jwks checks ES256, ES384 and ES512;
test_asymmetric_verification_requires_crypto and
test_disabled_verification_does_not_allow_sign_in check fail-closed behavior.
The Docker image build separately checks that RSA and EC primitives import
on supported architectures. That import smoke is not an identity-provider
login test.

### OIDC account roles

Set `ROMARR_OIDC_ROLE_GROUPS` to a JSON object mapping exact names in the
OIDC `groups` claim to `admin`, `member`, or `request-only`. For example,
`{"operators":"admin","library":"member","guests":"request-only"}`.
Role assignment requires an HTTPS issuer and verified token signatures.
When groups overlap, admin has priority, followed by member and then
request-only. An account needs at least one mapped group to sign in.

Owners review the account inbox in Settings > General. Approving or declining
a request records who reviewed it and when. Downloads continue through the
normal library and import workflows.

Members use the account portal to browse, open supported RomM links,
download permitted library files, and submit and view their own requests.
Request-only accounts can submit and view their own requests. The local
password and existing API key retain owner access. After a change to the
issuer, client ID, role map, or signature verification, role sessions
require a fresh sign-in. A role session can only authorize access under
the policy that issued it.

Signed-in accounts can issue up to five personal API keys. Each key expires
after 24 hours and inherits the account's role. ROMarr displays the value
once, then stores a hash. Send it in the `X-Api-Key` header. An existing
key can access that role's routes. Key creation, listing, and revocation
require an interactive session or owner credentials. The owner can list
and revoke active personal keys. A fresh OIDC login revokes any keys
issued under older privileges for that account.

### `ROMARR_AUTH=disabled`

Turns the gate off. **Anything reaching the port is then in, including a
request that bypassed your proxy.** If something in front already
authenticates, prefer `ROMARR_AUTH=forward`, which keeps that proxy as the
authority but verifies the request actually came through it.

Forward mode requires `ROMARR_TRUSTED_PROXIES`. Identity headers are only
believed from those CIDRs, checked against the socket peer address — never
against `X-Forwarded-For`, which anybody can set. Without the CIDR list,
forward auth would be a header anyone could send.

## Filesystem

ROMarr writes files whose names come from torrents, which are attacker
controlled.

- Every archive member is checked to resolve inside the destination before
  extraction — zip, 7z and rar alike. The check lives above the format
  readers, not inside the zip one, because the format an attacker picks is the
  one with the gap.
- Members failing the check are **dropped, not sanitised**: a release that
  needs sanitising is not one to trust.
- Multi-file sets are flattened to base names, so a set cannot traverse out of
  the directory it was given — safe by construction rather than by check.
- Existing files are never overwritten unless explicitly asked.
- A verified replacement (Wanted → Repairs, or a Wanted entry that names the
  file it replaces) deletes that one file only after the new file is imported
  with a required RetroAchievements hash; a wrong download leaves it in place.
  Only a regular file inside a library root is deleted, never through a
  symlink. Protected by
  `tests/test_retroachievements_replace_import.py::test_a_wrong_download_leaves_the_old_file_in_place`
  and `tests/test_replacement.py::test_retire_refuses_a_file_swapped_for_a_symlink`.
- A multi-disc repair replaces a game's folder only after every disc of the
  new set has its required RetroAchievements hash and the set is filed as a new
  folder beside it, each disc hashed again where it was copied. Until then the
  verified discs are held outside the library, in ROMarr's data folder. The old
  folder is deleted with everything in it only when it is a real folder (never
  a symlink) at least two levels inside a library root, never a root or a
  platform folder, and holds only regular files, none of them just filed: a
  subfolder or a symlink keeps it all. On POSIX systems the folder is opened
  from its library root one folder at a time without following symlinks, and
  each file is checked and removed through it, so a folder above it swapped
  for a symlink during the deletion deletes nothing outside; the new set's
  discs and playlist are written through its staging folder's descriptor, and
  a staging folder swapped for a symlink files nothing; a failed filing removes
  only what that descriptor holds, never a folder moved onto the staging name.
  The request stores the old folder resolved, and a folder that resolves
  anywhere else by the time it is retired (a folder above it linked elsewhere
  since) is kept. The new set's folder is made through its platform folder
  opened from the library root the same way, a staging name that holds a
  folder ROMarr did not make is refused and left alone, and each old file is
  checked again just before it is removed, so a file moved onto its name
  meanwhile is kept. Protected by
  `tests/test_disc_set_repair.py::test_only_a_game_folder_inside_a_platform_folder_can_be_replaced`,
  `tests/test_disc_set_repair.py::test_a_folder_holding_a_subfolder_a_link_or_a_new_file_is_kept`,
  `tests/test_disc_set_repair.py::test_a_platform_folder_swapped_for_a_link_while_retiring_deletes_nothing_outside`,
  `tests/test_disc_set_repair.py::test_a_staging_folder_swapped_for_a_link_while_filing_writes_nothing_outside`,
  `tests/test_disc_set_repair.py::test_a_platform_folder_linked_elsewhere_since_the_request_retires_nothing`,
  `tests/test_disc_set_repair.py::test_a_folder_moved_onto_the_staging_name_is_not_removed`,
  `tests/test_disc_set_repair.py::test_a_folder_above_the_platform_folder_linked_elsewhere_files_nothing_outside`,
  `tests/test_disc_set_repair.py::test_a_folder_put_at_the_staging_name_is_refused_and_left_as_it_is`,
  `tests/test_disc_set_repair.py::test_a_file_moved_onto_a_checked_name_is_not_deleted`
  and `tests/test_repairs_disc_sets.py::test_a_set_that_cannot_be_filed_keeps_the_old_folder_and_its_held_discs`.
  Where Python cannot open folders that way (`disc_set_repair.PINNED` is
  false, as on Windows), the same checks run on paths just before the
  deletion, and nothing protects against a folder swapped for a link between
  those checks and the deletion.
- With a RomM token that has `roms.write`, ROMarr deletes the RomM entry of a
  file it replaced only when RomM reports the file missing and nothing is
  attached to the entry: saves, states, screenshots, notes or collections.
  Protected by `tests/test_romm_cleanup.py::test_an_entry_with_saves_is_kept`.
- Remote path mappings translate what a download client reports into what
  ROMarr can see. They are operator configuration, not attacker input.

## Secrets

- The config API masks every credential; a value is masked by field type, so a
  secret left behind after changing a provider's type is still masked.
- Backups exclude secrets unless `?secrets=1` is passed explicitly.
- The API key is stored under a leading underscore so it is structurally
  outside what `safe_settings` will serialise, rather than relying on a
  maintained list.
- Credentials are not logged, including on failure paths.
- Neither unauthenticated page ever contains the API key.
- Handheld Sync keeps its SFTP passwords and optional RomM token in
  `handheld/secrets.json` beside `romarr.json` (mode 0600), never in settings.
  Passwords are obscured by rclone, which is reversible encoding rather than
  encryption, so the file's permissions are what protect them
  (`tests/test_handheld_deploy.py::test_secret_store_is_private`). A secrets
  file that cannot be read is reported and never overwritten
  (`test_a_secret_store_that_cannot_be_read_is_never_overwritten`). rclone gets
  a password through `RCLONE_SFTP_PASS`, never on its command line
  (`test_password_goes_in_the_environment_never_argv`), and no API response
  returns one (`tests/test_handheld_sync.py::test_deploy_preset_password_is_never_returned`).
  Every deploy preset carries the device's SSH host key, and rclone refuses a
  device whose key does not match, so the password only goes to that device
  (`tests/test_handheld_deploy.py::test_the_server_key_is_required_and_pinned`).

## Plugins — read this before installing one

**Built-in plugins** (today only Handheld Sync) are not ROM Hub plugins: they
ship inside ROMarr, run with ROMarr's own access, and are off until an operator
switches them on under **Hub**. Handheld Sync writes only inside its
projections folder, only replaces or removes files it recorded making there,
and ignores manifest entries that point outside it, including through a
folder inside the projection that is a symlink to somewhere else
(`tests/test_handheld_projection.py::test_a_tampered_manifest_cannot_reach_outside_the_projection`,
`test_a_symlinked_folder_cannot_carry_writes_or_deletes_outside` and
`test_temp_files_never_follow_a_symlink`). Its temp files are created fresh
under random names in its own `.handheld-tmp` folder inside the projection,
never written through an existing symlink
(`test_temp_files_live_in_the_projections_own_staging_folder`), and purge
removes only `*.hs-tmp` files directly inside a projection's `.handheld-tmp`
folder, so a file of yours elsewhere that happens to end in `.hs-tmp` is left alone
(`tests/test_handheld_sync.py::test_purge_waits_for_jobs_and_keeps_other_files`).

**ROM Hub plugins are code. Confinement is real but partial — read what it
does and does not cover before installing one.**

Each plugin runs as its own subprocess with no library token, no filesystem
mount of yours, and no network sockets of its own. Its only route outward is an
RPC back to ROMarr, which checks the destination against the hosts that plugin
declared in its manifest *before* opening a connection. A plugin that asks for
a host it did not declare is refused and the request never reaches the network.
A seccomp filter enforces this; it needs Linux and `pyseccomp`.

What that does **not** cover:

- A plugin runs arbitrary code in its subprocess and can read any file ROMarr
  can. No filesystem access policy is installed for the worker.
- Memory is not capped. The wall-clock timeout and output-size cap are.
- It can reach every host it declared. Read that list before installing; a
  search plugin asking for hosts unrelated to its source is the warning sign.

**If the filter cannot be installed, ROMarr refuses plugin execution by
default.** An operator who accepts running third-party code with no confinement
can explicitly set `ROMARR_ALLOW_UNSANDBOXED_PLUGINS=1` and restart. Only then
does ROMarr set the Hub's `ROM_HUB_ALLOW_UNSANDBOXED=1` fallback and log a warning.
An inherited Hub opt-out alone does not authorize ROMarr's fallback. Linux
kernels without usable seccomp require this explicit choice. Windows and macOS
have no seccomp, so plugins there run unconfined with a logged warning, as in
earlier releases.

ROMarr starts search/fetch/torrent workers with Python's isolated, no-site
startup, loading the trusted SDK and seccomp binding before the plugin directory
can supply imports. Plugin-provided `sitecustomize.py`, SDK packages, dependency
shadows and seccomp-binding shadows therefore cannot run before the boundary.
This adds no filesystem allowlist: files readable by ROMarr remain readable to
the plugin, and the worker retains ROMarr's user identity.

What *is* enforced:

- A plugin subprocess gets an **allowlisted** environment, not ROMarr's. It
  does not inherit `ROMARR_API_KEY`, `ROMARR_PASSWORD`, `PROWLARR_API_KEY`,
  `QBITTORRENT_PASS` or any other credential. It gets what a process needs to
  run. The trusted Hub CLI receives connection details, with embedded URL
  credentials and query strings removed by default. Sharing the backend login
  with that CLI requires `ROMARR_PLUGIN_BACKEND_CREDENTIALS=1`; this does not
  grant ROMarr API keys or download-client credentials. The Hub separately
  filters the worker environment. An allowlist covers future secret names.
- Installing from a URL is checked against a host allowlist.
- Disabling a plugin removes it from every fan-out.

Treat installing a plugin as equivalent to running its author's code on your
server, because that is what it is.

## Dependencies and supply chain

ROMarr's server is the Python standard library plus `requests`. Linux installs
add `pyseccomp` for plugin confinement, and the optional Discord bot adds
`discord.py`. The small surface is deliberate: fewer dependencies is fewer
supply-chain paths.

The container images also carry system tools (`git`, `rclone`, `bsdtar`, 7-Zip
and, in the browser image, the Playwright client). Their vulnerabilities are
tracked by a scheduled image scan, not by the Python requirements. Container
images built by the current release pipeline are signed and carry
build-provenance attestations, and releases carry software bills of materials;
older releases do not. What is and is not covered, and how to verify a download,
is in [docs/SUPPLY-CHAIN.md](docs/SUPPLY-CHAIN.md).

## Integration transport

- **Encrypted NNTP requires certificate and hostname verification.** If a
  private CA issues the server certificate, configure the trusted PEM CA file
  on the Standalone Usenet downloader. If a saved configuration disables
  verification, enable it before connecting with TLS. Covered by
  `test_nntps_rejects_disabled_verification_before_connecting` and
  `test_nntps_uses_trusted_ca_and_hostname_validation` in
  [tests/test_standalone_nntp.py](tests/test_standalone_nntp.py).
- **Sunshine admin credentials require an authenticated TLS connection.**
  The normal system trust store and hostname verification are used by default.
  For Sunshine's generated self-signed certificate, copy its public PEM
  certificate through a trusted route to the ROMarr host and set
  `MOONLIGHT_CERT_FILE`. ROMarr verifies that exact certificate before sending
  credentials. Renew the configured certificate when Sunshine rotates it.
  Covered by `test_sunshine_authenticates_transport_before_sending_credentials`
  in [tests/test_moonlight.py](tests/test_moonlight.py).
- **Wolf browser pairing links require a configured HTTPS proxy.** Use the
  in-app PIN relay or set `WOLF_PIN_BASE_URL` to a trusted HTTPS reverse proxy.
  Covered by `test_wolf_pending_requests_only_advertise_configured_https_pin_page`
  in [tests/test_moonlight.py](tests/test_moonlight.py).

- **RetroAchievements patch downloads stay in one repository.** With
  RetroAchievements compatibility, a repair may download the patch
  RetroAchievements lists for a release. Only HTTPS links into GitHub's
  `RetroAchievements/RAPatches` repository are fetched, at most two redirects
  are followed and each must stay inside it, and a download is limited to
  32 MiB and 30 seconds, held in memory. The patched file is written only if
  it has the expected RetroAchievements hash. Covered by
  `test_patch_links_stay_in_the_patch_repository` and
  `test_patch_download_refuses_links_and_redirects_outside_the_repository` in
  [tests/test_retroachievements.py](tests/test_retroachievements.py).

## What is not protected

Stated so nobody assumes otherwise:

- **No filesystem confinement for plugins.** Network and exec are
  confined; a plugin can still read any file ROMarr can. See above.
- **No protection against a malicious library or indexer you configured.**
  ROMarr trusts responses from services you pointed it at.
- **No encryption at rest.** `romarr.json` and `.env` hold credentials in
  plaintext; they are `chmod 600` and rely on filesystem permissions.
- **No multi-user model.** There is one operator. Forward auth can require a
  group, but ROMarr does not distinguish users or keep per-user permissions.
- **No audit log of who did what**, because there is no "who".
- **No rate limiting on the API generally** — only on login.
- **Wolf's API is a full-privilege API and ROMarr does not narrow it.** Wolf's
  own documentation says that through it "you can pair clients to the server,
  execute arbitrary commands, and more". Setting `WOLF_SOCKET_PATH` or
  `WOLF_API_URL` gives ROMarr — and anything that can reach ROMarr's own
  process — that level of access to the host. ROMarr calls four read
  endpoints and one pairing endpoint, but nothing structurally confines it to
  those.
- **DAT verification is an integrity check, not a security control.** It tells
  you a file matches a known-good dump. It is not malware scanning, and an
  UNKNOWN verdict means "not in your DAT", not "dangerous".
