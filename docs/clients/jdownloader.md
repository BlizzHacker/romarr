# JDownloader 2

## What it is

JDownloader 2 is a desktop and server download manager with plugins for
hundreds of file hosts, and it can use premium accounts you give it. ROMarr
hands it a release's link and imports the files once JDownloader has them.
That makes it the client to add for file hosts ROMarr cannot fetch by itself.

ROMarr talks to JDownloader's **local "Deprecated API"**, which JDownloader
serves straight from its own port. It needs no MyJDownloader account and
nothing about your downloads leaves your network.

How a grab works:

1. ROMarr sends the link to `linkgrabberv2/addLinks` as a package of its own,
   saved to `<Download Directory>/<release> [romarr-<token>]`. Autostart is on,
   JDownloader's own extraction is off (ROMarr unpacks archives itself), and
   your packagizer rules are not applied to this package.
2. ROMarr finds the package again by that folder and reports its progress on
   the Queue page.
3. When JDownloader marks the package finished, ROMarr imports from that
   folder.

With **Take file-host links** on, ROMarr also offers JDownloader a file host's
page link (for example a Rapidgator page), not only a ready file URL.

## Setup

1. In JDownloader, open **Settings -> Advanced Settings** and search for
   `deprecatedapi`.
2. Turn on `RemoteAPI.deprecatedapienabled`.
3. If ROMarr runs on another machine or in another container, untick
   `RemoteAPI.deprecatedapilocalhostonly`.
4. Note the port (`RemoteAPI.deprecatedapiport`, 3128 by default) and restart
   JDownloader.
5. In ROMarr: **Settings -> Download Clients -> Add -> JDownloader 2**. Enter
   the host and port, set the Download Directory, and save. The status dot
   turns green when `jd/version` answers.

The Deprecated API has **no password**. Never publish port 3128 to the
internet. Keep it on your LAN or a Docker network that only ROMarr shares.

### Docker (jlesage/jdownloader-2)

The settings are stored in `/config/cfg/org.jdownloader.api.RemoteAPIConfig.json`.
Edit that file only while JDownloader is stopped, because JDownloader rewrites
it when it exits:

```json
{"deprecatedapienabled": true, "deprecatedapilocalhostonly": false, "deprecatedapiport": 3128}
```

On a brand-new `/config`, start the container once and let JDownloader
download its update before you edit the file. The image's start script
expects JDownloader's other settings files to exist once `/config/cfg` does.
JDownloader opens port 3128 only after the restart that follows its first
update, so restart the container once more if `jd/version` does not answer.
The Deprecated API has no password, so never expose port 3128 beyond the
machines that need it:

- ROMarr on the same host: `-p 127.0.0.1:3128:3128`; in ROMarr enter Host
  `127.0.0.1` and Port `3128`.
- ROMarr in Docker too: put both containers on one Docker network, do not
  publish the port, and enter the container name as Host (`jdownloader-2`) and
  Port `3128`.
- ROMarr on another machine: bind to the Docker host's LAN address
  (`-p 192.168.1.10:3128:3128`) and firewall the port to ROMarr's host only.

## ROMarr fields

| Field | Meaning |
|---|---|
| Name | Label shown in ROMarr. |
| Enable | Turn the row off without deleting it. |
| Host / Port | Where JDownloader's Deprecated API listens. Port 3128 by default. |
| Download Directory | A folder **as JDownloader sees it**. Each release gets its own subfolder in here. Default `/output/romarr`, which suits the jlesage/jdownloader-2 image. |
| Take file-host links | Let ROMarr hand JDownloader file-host page links for its host plugins and premium accounts to resolve. |
| Remote Path / Local Path | Path mapping, below. |

## Path mapping (Docker)

JDownloader writes the files, so ROMarr must be able to read the folder
JDownloader reports. If both containers mount the same host folder at the same
path, nothing else is needed. If they mount it at different paths, set:

- **Remote Path**: the folder as JDownloader sees it, for example `/output`.
- **Local Path**: the same folder as ROMarr sees it, for example `/downloads/jdownloader`.

## Tested with

Proved on 2026-12-21 against a real JDownloader 2 (core revision 48637, the
`jlesage/jdownloader-2:latest` image), driven by ROMarr's own JDownloader
client at commit 150a383: `jd/version` answers, a link is added as a package
of ROMarr's own, the finished package's folder is reported, the downloaded
file's SHA-256 matches the original, and removing the job takes the package
out of JDownloader.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Status: "could not connect" with a hint about `deprecatedapi` | The Deprecated API is off, still bound to localhost, or on another port. | Follow Setup steps 1 to 4 and restart JDownloader. |
| Status: "answered with something that is not JSON" | The port is JDownloader's web interface or another service, not the Deprecated API. | Use the Deprecated API port (3128 by default). |
| Status: "the Download Directory is empty" | ROMarr needs it to tell its packages apart from yours. | Set a folder as JDownloader sees it. |
| A job shows as waiting for a long time | JDownloader runs a few downloads at a time and queues the rest, or a host asks for a wait. ROMarr never retires a package as stalled while it sits in JDownloader. | Nothing to fix. Remove the package in JDownloader if you want it gone. |
| A grab is marked failed: "JDownloader found every link offline" | The file is gone from its host. | ROMarr tries the next release. |
| Removing a job in ROMarr leaves the files | `removeLinks` takes the package out of JDownloader's lists and leaves its files on disk. | Delete the folder by hand if you want the space back. |

## Sources

- JDownloader API reference: https://my.jdownloader.org/developers/
- The Deprecated API's settings and port: https://github.com/jlesage/docker-jdownloader-2/issues/68
