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
