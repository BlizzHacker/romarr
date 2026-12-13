# Paste a link

Already have a link to a game, such as a magnet, a `.torrent` or `.nzb` URL, a signed download URL from a file host, or a direct file link? Paste it into ROMarr instead of downloading it outside ROMarr and using Manual Import. The link becomes a release and is grabbed exactly like one an indexer returned: it appears in **Queue**, is recorded in **History**, is retried and blocklisted like any grab, and imports with the usual duplicate check, rename, hardlink and retain settings.

## In the web UI

Open **Interactive Search**, fill in **Game** and **Platform**, open **Paste a link**, paste the link and press **Grab link**. A download without a platform cannot be imported, so the platform is required.

## From the API

```http
POST /api/v1/release/push
Content-Type: application/json
X-Api-Key: <your API key>

{
  "download_url": "magnet:?xt=urn:btih:…&dn=Game%20(USA)",
  "platform": "snes",
  "title": "Game (USA)",
  "game": "Game",
  "size": 4194304
}
```

This works like Sonarr's and Radarr's `POST /api/v3/release/push`. Only `download_url` and `platform` are required.

| Field | Rules |
| --- | --- |
| `download_url` | A `magnet:?` link or an `http://` / `https://` URL, at most 8192 characters, with no spaces or control characters. |
| `platform` | A ROMarr platform slug, such as `snes` or `ps2`. |
| `title` | Optional. Defaults to the URL's file name, or the magnet's `dn`, with its case kept. |
| `game` | Optional. The name used in Queue and History; defaults to the title. |
| `size` | Optional. Size in bytes: a whole number from 0 to 4 TiB (`true`/`false` are refused). |

Every check is made before any download client is called. A refused request returns `400` with `{"ok": false, "error": "…"}`.

## Where the link goes

| Link | Sent to |
| --- | --- |
| URL whose path ends in `.nzb` | Your Usenet client |
| URL whose path ends in `.torrent`, or a magnet | Your torrent client |
| A file on a known file host (Mega, Rapidgator, …) | The file-host route (a debrid service or Mister Download Manager) |
| Any other URL that names a file (`…/Game.zip`, a signed S3 link) | Direct HTTP |
| Anything else (a forum or shop page) | The file-host route, as a last resort |

The last three follow the same rules as a [Hydra source](HYDRA.md)'s links. If no client is configured for the link, ROMarr records a failed Queue row saying so, without blocklisting the link, just as for any other grab.

The release is recorded from the `pasted link` indexer, so you can tell pasted grabs apart in Queue and History.

### Tracker privacy

A pasted magnet or `.torrent` URL does not establish whether the tracker is
public or private. ROMarr routes these links to a configured operator-managed
torrent client. The TorBox exception requires the operator to have explicitly
enabled **Allow private tracker torrents** in that client's settings; TorBox
still accepts only the torrent inputs it normally supports. Other cloud or
unclassified torrent clients do not receive these links. When only those
clients are available, ROMarr refuses the paste before scheduling a retry.
This does not change configured indexers' existing privacy handling or the
routing of non-torrent links.
