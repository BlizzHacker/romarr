# Gopeed

## What it is

Gopeed is a free download manager for Windows, macOS, Linux, Android, iOS and
Docker. ROMarr hands it a release's file URL and imports the file once Gopeed
has it.

How a grab works:

1. ROMarr creates a task through `POST /api/v1/tasks`, saved to
   `<Download Directory>/<release> [romarr-<token>]` and labelled with the
   same token.
2. ROMarr finds its own tasks by that label and shows their progress on the
   Queue page. Tasks you add yourself are never touched.
3. When the task is done, ROMarr imports from its folder.

Gopeed has no file-host plugins of its own, so by default ROMarr only gives it
plain file URLs. Turn on **Take file-host links** only if a Gopeed extension
you installed handles those links.

## Setup

1. In Gopeed, open **Settings -> Advanced**.
2. Set **Communication Protocol** to **TCP** and choose a port (the API
   reference uses 9999).
3. Set an **API Token**.
4. Restart Gopeed. The settings take effect after a restart.
5. In ROMarr: **Settings -> Download Clients -> Add -> Gopeed**. Enter the host,
   port and token, set the Download Directory, and save. The status dot turns
   green when `/api/v1/info` answers.

### Docker

The `liwei2633/gopeed` image takes the token as `GOPEED_APITOKEN`. When a
token is set, the image also requires a web login, `GOPEED_USERNAME` and
`GOPEED_PASSWORD`; without them the container exits at once with "web
authentication username and password are required when API token is enabled".
The API answers on port 9999.

Keep the values in an env file so the shell never expands them (a `$` in a
password stays a `$`). `umask 077` creates the file readable only by you; for an
existing file, run `chmod 600 gopeed.env` before you write secrets into it:

```sh
(umask 077 && cat > gopeed.env <<'ENV'
GOPEED_APITOKEN=replace-with-your-token
GOPEED_USERNAME=replace-with-a-user-name
GOPEED_PASSWORD=replace-with-a-password
ENV
)
docker run -d --name gopeed --env-file gopeed.env -p 127.0.0.1:9999:9999 \
  -v /path/to/storage:/app/storage -v /path/to/downloads:/root/Downloads \
  liwei2633/gopeed
```

ROMarr sends the token in an `X-Api-Token` header over plain HTTP, so keep the
API off untrusted networks. `-p 127.0.0.1:9999:9999` serves only ROMarr on the
same host (Host `127.0.0.1`, Port `9999`). When ROMarr runs in Docker too, put
both containers on one Docker network, drop `-p`, and enter Host `gopeed` and
Port `9999`. For ROMarr on
another machine, put an HTTPS reverse proxy in front of Gopeed and turn on
**Use SSL** in ROMarr (with the proxy's port, and its path in URL Base if it
serves Gopeed under one), or bind the port to a LAN address and firewall it to
ROMarr's host.

Set ROMarr's Download Directory to a folder under `/root/Downloads`, for
example `/root/Downloads/romarr`.

## ROMarr fields

| Field | Meaning |
|---|---|
| Name | Label shown in ROMarr. |
| Enable | Turn the row off without deleting it. |
| Host / Port | Where Gopeed's API listens. Enter the host name alone, such as `gopeed`, and the port separately. |
| Use SSL | Connect over HTTPS. Turn it on when an HTTPS reverse proxy fronts Gopeed. Off by default. |
| URL Base | A path prefix, for a reverse proxy that serves Gopeed under one. |
| API Token | The token from Gopeed's settings, sent as the `X-Api-Token` header. Stored as a secret. |
| Download Directory | A folder **as Gopeed sees it**. Each release gets its own subfolder in here. |
| Take file-host links | Off by default. See above. |
| Remote Path / Local Path | Path mapping, below. |

## Path mapping (Docker)

Gopeed writes the files, so ROMarr must be able to read the folder. If both
containers mount the same host folder at the same path, nothing else is
needed. Otherwise set **Remote Path** to the folder as Gopeed sees it and
**Local Path** to the same folder as ROMarr sees it.

## Tested with

Proved on 2026-12-21 against a real Gopeed 2.0.0 (the
`liwei2633/gopeed:latest` image), driven by ROMarr's own Gopeed client at
commit 150a383: the token is accepted and a wrong token is refused, a link is
added as a labelled task, the finished task's folder is reported, the
downloaded file's SHA-256 matches the original, and removing the job takes the
task out of Gopeed.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Status: "could not connect" with a hint about the Communication Protocol | The API is off, on another port, or Gopeed was not restarted. | Follow Setup steps 1 to 4. |
| Status: "refused the API token" | The token is wrong. | Copy it from Gopeed's settings again. |
| Status: "not Gopeed's API" | The address points at something else. | Check the host and port. |
| A grab is marked failed: "Gopeed stopped the download with an error" | Gopeed gives no reason with an error, so ROMarr does not blame the release. | Open the task in Gopeed to see why, then retry or remove it. |
| Removing a job in ROMarr | With "delete files" ROMarr asks Gopeed to delete the files too (`force=true`); without it the files stay. | Nothing to fix. |

## Sources

- Gopeed API setup: https://gopeed.com/docs/dev-api
- Gopeed OpenAPI specification: https://gopeed.com/openapi.json
