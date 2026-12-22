# Forward-auth account roles (experimental)

This is an API-only rollout, not a replacement for ROMarr's single-owner mode
and not a complete multi-user release. When the role configuration is unset,
existing sessions, routes, and integrations retain their previous behavior.

1. Keep a working ROMarr owner API key and verify direct owner access from a
   protected management network. If using password login, claim the install first.
2. Set `ROMARR_AUTH=forward` and configure the trusted proxy's exact network
   address in `ROMARR_TRUSTED_PROXIES`. Set the provider and username header as
   needed. The proxy **must** remove any inbound identity headers and only set
   them after verifying the user. Do not allow untrusted machines to connect
   from an address ROMarr trusts as a proxy. Verify the backend is private.
3. Set `ROMARR_FORWARD_ROLES` to a JSON object mapping exact, case-sensitive
   usernames to roles, for example
   `{"library-owner":"admin","alex":"member","sam":"request-only"}`, then restart.
   Unknown users are denied. Invalid configuration refuses startup rather
   than restoring legacy unrestricted forward auth. To revoke an account,
   remove its mapping and restart. Never recycle the proxy usernames without
   first deleting or migrating their existing inbox entries.

| Role | Available actions |
| --- | --- |
| Admin | Existing privileged API and UI, read all account requests, delete inbox entries |
| Member | Submit and read own requests, read public platform identifiers/names |
| Request-only | Submit and read own requests |

`GET /api/v1/account` returns the assigned role. `GET /api/v1/account-platforms`
lists platform identifiers for members. `GET /api/v1/account-requests` lists
visible inbox entries. To submit, send `POST /api/v1/account-requests` with
`{"title":"Example title","platform":"snes"}`, `Content-Type: application/json`
and `X-ROMarr-Request: 1`. An administrator can remove an inbox entry with the
same headers and `DELETE /api/v1/account-requests` with `{"id":"…"}`.

Inbox entries are suggestions, not download jobs. Nothing is searched or
downloaded until an admin separately performs the action through the existing
UI. ROMarr keeps at most 50 pending entries per username and 1,000 globally.
Requests are saved alongside the state file with an added `.account-requests.sqlite3` suffix;
back up that file if retaining pending suggestions matters. With `ROMARR_DATABASE_URL` set
they are in [that database](DATABASE.md) instead.

Forward-auth identity takes priority over a stale owner browser cookie. Direct
operator API keys and owner sessions still work when no proxy identity is
asserted. OIDC sessions are not assigned roles in this slice. Do not enable it
on a public production instance that still needs unauthenticated callbacks or
other separately authenticated integration routes: non-admin traffic is
deny-by-default, and those legacy exemptions (including OIDC, public netplay,
and cross-site Steam/cloud callbacks) are intentionally not inherited. The
restricted landing page is not a full web app. General-release gates include
OIDC issuer/subject bindings, a member/read authorization review, administrator
approval UI and audit trail, and explicit per-integration testing.
