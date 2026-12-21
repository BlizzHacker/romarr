# pyLoad-ng

## What it is

pyLoad-ng (the 0.5 line of pyLoad) is a lightweight download manager with
plugins for many file hosts, and it can use premium accounts you give it.
ROMarr queues a release's link in pyLoad and imports the files once pyLoad
has them.

How a grab works:

1. ROMarr calls `add_package` with one link, in a package named
   `<release> [romarr-<token>]`. The package goes straight to the queue.
2. ROMarr reads `get_queue_data` to follow its own packages, and only those,
   on the Queue page.
3. When every link in the package is finished, ROMarr imports from the
   package's folder inside pyLoad's Download Folder.

With **Take file-host links** on, ROMarr also offers pyLoad a file host's page
link, not only a ready file URL.

## Setup

1. In pyLoad, keep **Settings -> General -> Create folder for each package**
   on (it is on by default). ROMarr imports from that folder.
2. Current pyLoad-ng builds, including the linuxserver/pyload-ng image, need
   an API key: create one in pyLoad's web interface while signed in as an
   admin user. It starts with `pl_`. These builds turn away a username and
   password on the API (HTTP 401, "Invalid API credentials").
3. In ROMarr: **Settings -> Download Clients -> Add -> pyLoad-ng**. Enter the
   host and port (8000 by default) and either the API key, or a username and
   password for older builds. Save. The status dot turns green when
   `get_server_version` answers.

## ROMarr fields

| Field | Meaning |
|---|---|
| Name | Label shown in ROMarr. |
| Enable | Turn the row off without deleting it. |
| Host / Port | pyLoad's web interface, which also serves the API. Port 8000 by default. |
| API Key | Newer builds. Sent as the `X-API-Key` header. Stored as a secret. Used instead of the username and password when set. |
| Username / Password | Older 0.5 builds, which take HTTP basic auth. The default login is `pyload` / `pyload`; change it in pyLoad. |
| Download Directory | pyLoad's Download Folder **as pyLoad sees it** (`/downloads` in the linuxserver image). Leave it blank and ROMarr reads it from pyLoad, which needs a pyLoad user allowed to read settings. |
| Take file-host links | Let ROMarr hand pyLoad file-host page links for its host plugins and premium accounts to resolve. |
| Remote Path / Local Path | Path mapping, below. |

## Path mapping (Docker)

pyLoad writes the files, so ROMarr must be able to read pyLoad's Download
Folder. If both containers mount the same host folder at the same path,
nothing else is needed. Otherwise set:

- **Remote Path**: the folder as pyLoad sees it, for example `/downloads`.
- **Local Path**: the same folder as ROMarr sees it, for example `/data/pyload`.

## Rate limit

Current pyLoad builds allow 100 API calls a minute. ROMarr reuses one queue
listing for 10 seconds and waits as long as pyLoad's `Retry-After` asks when
it answers HTTP 429.

## Tested with

Proved on 2026-12-21 against a real pyLoad-ng 0.5.0b3.dev102 (the
`lscr.io/linuxserver/pyload-ng:latest` image), driven by ROMarr's own pyLoad
client at commit 150a383: the API key is accepted and a wrong key is refused,
a link is added, the package is listed as ROMarr's until it finishes, the
finished folder is reported, the downloaded file's SHA-256 matches the
original, and removing the job takes it out of pyLoad. A failure pyLoad gives
up on is reported with pyLoad's own reason and is not blamed on the release.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Status: "pyLoad refused the API key" | The key is wrong or was revoked. | Create a new key in pyLoad and paste it. Keys start with `pl_`. |
| Status: "refused the username and password" | Wrong login, or a newer build that only takes API keys. | Check the login, or use an API key. |
| A grab fails with "Refusing to download from Server-Side host" | pyLoad will not download from a private-network address (a LAN host or another container). Links from public file hosts are not affected. | Use another client for files served from your own network, or change pyLoad's own setting if you accept that risk. |
| Status: "has no get_server_version call (HTTP 404)" | This is not pyLoad-ng 0.5 (for example the old 0.4 line), or the URL Base is wrong. | Use pyLoad-ng, and set the URL Base if pyLoad sits behind a path. |
| Status: "answered with a web page instead of JSON" | The address points at a login page or a reverse proxy page. | Check the host, port and URL Base. |
| Finished downloads are not imported, and the status says it cannot tell where a package was saved | "Create folder for each package" was off when the package was added, and the package has more than one file. | Turn the setting on. ROMarr will not guess which loose files belong to a package. |
| Status: "could not read its Download Folder" | The Download Directory is blank and the pyLoad user may not read settings. | Fill in the Download Directory. |
| A grab is marked failed for the release | Every link pyLoad gave up on was OFFLINE: the file is gone from its host. | ROMarr tries the next release. Other failures (a host plugin out of date, a quota) are reported without blaming the release. |

## Sources

- pyLoad-ng on PyPI (port and default login): https://pypi.org/project/pyload-ng/
- API blueprint and authentication: https://github.com/pyload/pyload/blob/develop/src/pyload/webui/app/blueprints/api_blueprint.py
- API methods: https://github.com/pyload/pyload/blob/develop/src/pyload/core/api/__init__.py
- Download Folder settings: https://github.com/linuxserver/docker-pyload-ng/blob/main/root/defaults/pyload.cfg
