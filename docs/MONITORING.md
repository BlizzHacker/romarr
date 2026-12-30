# Find games, build a wishlist and monitor releases

Open **Games → Add New**. Enter a title and choose **Find games** to search your configured IGDB catalogue. Select a platform on a result to see its game page. **Back to search** on that page returns you to the same results. If IGDB is not configured, you can still enter an exact title and choose a platform yourself.

- **Save to wishlist** remembers the game without searching or downloading it. Scheduled searches and RSS checks skip wishlist games.
- **Monitor and search now** starts a search using your existing sources and download clients. The page shows **Searching indexers…** until the search finishes, which can take a while with many or slow indexers. If no suitable release is available, the game remains monitored for future checks.
- **Pause monitoring** keeps the entry and its history while stopping automatic searches. **Resume monitoring** includes it in future checks again.

In **Wanted → Missing**, use All, Monitored or Wishlist to find your entries. The monitoring button changes one game at a time. Search All searches monitored entries; it leaves wishlist entries alone.

To search only some of them, **Search N failed** takes every monitored game with a failed attempt, and ticking games shows **Search selected**, which also searches any wishlist entries you ticked. Both run in the background, one game at a time with a five-second pause between searches, so a long list does not flood your indexers. The page shows progress and a **Stop** button, and games already downloading are skipped.

Select a game in your library to see its downloads and history, edit your personal status, rating and notes, or run an interactive search. The existing interactive search page still shows release scores and explanations before you choose a grab.

**Retry N failed** in **Queue** does the same for every failed download: each game is searched once, however many failed rows it has, and failed imports are tried again without a new search. If the release itself was at fault it is blocklisted first, so the search picks another one (unless you turned off **Blocklist failed downloads**). By default ROMarr moves dead downloads from Queue back to Wanted by itself, so look for those under **Search N failed**.

**A download that arrives as a damaged archive** (a zip, 7z or RAR that is cut off or fails its checks) is handled by where it came from. A torrent or Usenet client checks every piece it downloads, so the upload itself is bad: the release is marked at fault, and is blocklisted and replaced like any dead download. A download from a ROM site or ROM Hub is checked by nothing, and a transfer that stops early can look complete, so the same file is fetched again from scratch, up to twice, before the release is blamed. That holds also when the damage only shows while the import copies the file: a member that fails its check, has a broken header, or comes out short, in a zip, 7z or RAR. A password, a missing archive tool, or a format ROMarr does not open is never taken for damage. Direct clients that cannot fetch a file again, such as **Standalone Direct HTTP (MDM)**, keep the row as a failed import; **Direct HTTP** itself fetches it again. Queue says which attempt it is on, and a fresh copy that imports clears the note.

**Queue** also shows progress, speed and an estimated time for qBittorrent, Transmission, Deluge, SABnzbd, NZBGet and other clients that supply them. For SABnzbd and NZBGet it also shows when a finished download is being checked and unpacked. Direct and ROM Hub downloads show whether they are waiting, downloading, downloaded or failed, with the reason, but no percentage. One that failed is marked **failed** by the next import sweep, so **Retry** works on it. Missing estimates stay unknown. ROMarr matches progress to the recorded client and its torrent or job ID; similarly named downloads are not treated as the same job. Older queue entries without that identity may have no progress until a new download is started.

For an externally accessible RomM address, set `romm_public_url` in your ROMarr configuration. Only HTTP and HTTPS links are offered by the app.
