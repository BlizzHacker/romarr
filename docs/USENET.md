# Usenet: get one search working

A Usenet setup has three separate parts:

| Part | What it does | Where you configure it |
| --- | --- | --- |
| Provider | Supplies an NNTP server, login and access to articles | Built-in Usenet, or your SABnzbd/NZBGet server settings |
| Newznab indexer | Searches release listings and returns NZB files | ROMarr → Settings → Indexers, directly or through Prowlarr |
| Download client | Reads an NZB and retrieves its articles from your provider | ROMarr → Settings → Download Clients |

A provider account alone does not add search results. You can use Usenet without a torrent indexer. A source still needs to list the game you want, and coverage differs between systems and indexers.

## Connect the download side

Open **Settings → Setup Guide**, choose **Find and download games**, then open **Downloads**.

Choose **Built-in Usenet** to enter your provider's NNTP hostname, TLS port, username and password directly. Pick a writable Save Path on the ROMarr host and use **Test** before saving.

### Where Built-in Usenet saves

The Save Path is a folder **inside ROMarr**, not on another machine, so it needs no remote path mapping. It starts as `/downloads/usenet`. With Docker, mount a host folder at `/downloads` and leave the Save Path alone:

```yaml
volumes:
  - /srv/romarr/downloads:/downloads   # Built-in Usenet writes to /downloads/usenet
  - /srv/roms:/roms                    # the library
```

Keep the downloads folder outside the library folder. ROMarr imports finished files from `/downloads/usenet` into the library and leaves the download where it was. Remote path mappings (**Settings → Media Management**, advanced) are only for a client that runs elsewhere, such as SABnzbd in its own container, and reports paths ROMarr sees under another name.

If you already run SABnzbd or NZBGet, choose **Connect an existing client** instead. Configure the provider in that app, then connect ROMarr using that app's address and API credentials. Its Test checks that connection. Check the provider connection in the app too.

The guide also offers standalone MDM torrents and direct HTTP, plus the ROM Hub client. MDM needs its engine installed from **Download Clients**. These are separate acquisition paths; they do not create a Usenet indexer.

### Remove finished SABnzbd downloads

ROMarr copies or extracts a game into the library, so its download stays behind and uses the space twice. Turn on **Remove Completed** on the SABnzbd client to have ROMarr clean up as Sonarr and Radarr do. It is off by default.

After a fully successful import, ROMarr deletes that download's own folder and moves the job from SABnzbd's history to its archive. ROMarr deletes the files itself, because SABnzbd keeps those of a completed job, so it needs write access to the download folder. Torrents are never affected.

The download is kept, with the reason in the log, when:

- the import failed or was only partial, or another request still needs the download;
- you chose its files under **Preview import**;
- it is not in a folder named after the job, which is what a SABnzbd category folder ending in `*` does;
- its folder is a link, overlaps the library, or is used by another job.

## Connect the search side

In **Search sources**, choose **Add a Usenet indexer**. Enter the Newznab indexer's API URL and API key, enable it and use **Test**. Use the indexer's credentials here, not the provider's NNTP login.

If Prowlarr already manages your indexers, connect it instead. Check the individual indexer's Test, game categories and API access in Prowlarr. An empty Prowlarr installation has no sources to search.

Open **Interactive Search** and try one title and platform. Compare it with the same search on your indexer's website. A working Test confirms a connection; it cannot confirm that a particular game is available.

## Find the step that stopped

| What happened | What to check next |
| --- | --- |
| No releases returned | The source is enabled, Test succeeds, its game categories/API access are correct, and it lists that title. Try a shorter title and the right platform. No download has started yet. |
| Results are rejected | Read the scoring reasons for platform, region, format and other preferences. |
| Grab is refused | An enabled download client supports that result's protocol. Usenet results need a Usenet client. |
| Download started, then failed | Queue/History and the client's error: provider authentication/TLS, missing articles, limits, or storage. Check the provider in the client before changing indexers. |
| Download finished, import failed | Finished files are visible to ROMarr and the library path is writable. Check mounts and remote path mappings. See the [NAS library guide](NAS-LIBRARIES.md). |

## Other ways to start

[ROM Hub plugins](PLUGINS.md) offer other supported sources, including direct downloads. Configure a ROM Hub download client and an enabled plugin that supports search. Each source has its own coverage and access requirements.

You can also use **Manual Import** for files you already have, with no provider, indexer or download client. Start with one small import before adding a large Wanted list.

## Arcade Punks

Arcade Punks releases come as zipped NZBs rather than indexer results. Paste the link on the Arcade Punks card under **Hub → Plugins** and ROMarr unzips it and hands it to your Usenet client. See [Arcade Punks](ARCADE-PUNKS.md).
