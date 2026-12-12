# EasyDebrid

## What it is

EasyDebrid is a debrid service that **only serves torrents it already has
cached**. Its API can check a magnet against its cache and hand out download
links for a cached one, but it has no call that starts a new download. ROMarr
uses it as a torrent download client:

1. At grab time ROMarr asks EasyDebrid whether the magnet is cached
   (`/link/lookup`). If it is not, the grab is refused straight away with
   "EasyDebrid does not have this torrent cached". The release is not
   blocklisted, so another client or release can still be used.
2. A cached magnet is recorded in `.romarr-easydebrid.json` in the Save Path.
   Only what ROMarr sent is ever touched.
3. The import sweep asks for fresh links (`/link/generate`), downloads the
   files into `Save Path/easydebrid-<info hash>/`, and imports them. A job
   whose files are already on disk costs no more API calls.

It can pick **one file out of a collection torrent** (MiNERVA rows): only the
chosen game is downloaded.

## Setup

1. Sign in to your EasyDebrid account and copy your **API key** from your
   account dashboard.
2. In ROMarr: **Settings -> Download Clients -> Add -> EasyDebrid**.
3. Paste the key and check the Save Path, then save. The status dot turns
   green when `/user/details` accepts the key. There is no host or port to
   enter: it is a cloud service.

## ROMarr fields

| Field | Meaning |
|---|---|
| Name | Label shown in ROMarr. |
| Enable | Turn the row off without deleting it. |
| API Key | Your EasyDebrid API key. Stored as a secret: it is never shown again or sent to the browser. ROMarr sends it as `Authorization: Bearer <key>`. |
| Save Path | Where ROMarr downloads finished files and keeps its job list. Default `/downloads/easydebrid`. Give each debrid row its own folder. |

## Path mapping (Docker)

ROMarr downloads the files itself, so the Save Path is a path **inside the
ROMarr container**. No Remote/Local path mapping is needed because no other
program writes these files. Mount a host folder, for example
`-v /srv/romarr/downloads:/downloads`, and keep the default
`/downloads/easydebrid`. Put it on the same disk as your library so imports
are moves, not copies.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Grab fails: "EasyDebrid does not have this torrent cached" | EasyDebrid only serves torrents it already holds. | Pick another release, or add a torrent client or another debrid service for uncached torrents. |
| Grab fails: "requires a magnet; Prowlarr returned a torrent file" | EasyDebrid has no documented `.torrent` upload. ROMarr never sends a Prowlarr download URL, which holds your Prowlarr API key, to a cloud service. | Use an indexer that returns magnets, or a local torrent client for that indexer. |
| Status: "the EasyDebrid subscription ended on …" | `paid_until` from `/user/details` is in the past. | Renew the subscription. |
| Status: "EasyDebrid refused the API key" | The key is wrong or was revoked (HTTP 401/403). | Copy the key from your dashboard again and save the row. |
| Grabs fail with "did not answer the cache check" | EasyDebrid timed out, returned an error page instead of JSON, or asked ROMarr to slow down (HTTP 429/503). | Wait. ROMarr honours `Retry-After` for up to 5 minutes before it tries again. |
| A queued job is retired as stalled | The torrent left EasyDebrid's cache before its files were fetched. ROMarr only keeps a job alive while the cache still has it. | Search again. Another release or client will be used. |
| A collection pick fails: "the selected collection path did not match an EasyDebrid file" | The cached torrent does not contain that file. | Nothing to fix. The file is blocklisted for this torrent only. |

## API sources

- Official API reference: https://easydebrid.com/apidoc/index.html
  (base URL `https://easydebrid.com/api/v1`; `GET /user/details`,
  `POST /link/lookup`, `POST /link/generate`; JSON bodies; "OAuth2"
  authorization).
- Bearer token scheme: RFC 6750, https://www.rfc-editor.org/rfc/rfc6750, as
  used by StremThru's EasyDebrid client:
  https://raw.githubusercontent.com/MunifTanjim/stremthru/main/store/easydebrid/client.go
