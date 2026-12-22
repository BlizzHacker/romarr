# Indexer request timeouts and cooldowns

Every indexer form has a **Request timeout (seconds)** field, from 1 to 300
seconds (default 60). Saved searches and the Test button use that value,
including an unsaved form's Test. Invalid values are rejected before saving.
This is the HTTP request timeout; it does not change the service's existing
search concurrency limits or act as a total deadline across several calls.

When Prowlarr, Torznab/Newznab, Torrent RSS or TorrentPotato answers HTTP 429,
ROMarr pauses further search and capability requests through that live client.
Requests during the pause fail immediately with a safe retry-delay message;
workers do not sleep and other configured indexers can continue responding.

ROMarr understands both seconds and HTTP dates in `Retry-After`, bounded to
24 hours. Missing, malformed, zero or expired advice uses 30 seconds, doubling
for consecutive 429 responses to a maximum of 15 minutes. A successful request
after the pause resets that fallback. Concurrent responses preserve the longest
pause; an older successful response cannot cancel a newer 429. Torrent grabbing
keeps its existing streaming, size and origin protections independently.

These 429 cooldowns are held in memory on each client. Restarting ROMarr or
rebuilding clients after a configuration change resets them. A new unsaved Test
creates a separate client. The indexer backoffs below are a separate record,
saved with ROMarr's state so a restart does not forget them.

## Grabs the indexer refuses

ROMarr fetches an NZB itself before uploading it to SABnzbd. When the indexer
answers that download with an HTTP error, or with a Newznab `<error>` document
in place of the NZB, the grab fails at once: SABnzbd is not handed the URL,
because it would only take the same answer back to the indexer. As in Sonarr
and Radarr, every HTTP error status counts, including a 403 or 5xx from a proxy
or firewall in front of the indexer. 404, 410 and Newznab error 300 mean the
NZB is gone, and when failed downloads are blocklisted (the default) the
release is blocklisted straight away like any release without a usable link.
Anything else (a 429 or Newznab 500/501 for a used up limit, a rejected key, an
outage) is the indexer's refusal and does not blocklist the release. When
ROMarr cannot reach the URL at all, or gets a page that is neither an NZB nor a
Newznab error, it still hands the URL to SABnzbd, which may have a route ROMarr
lacks. NZBGet is treated the same way, as Sonarr treats every usenet client:
ROMarr fetches the NZB and uploads it, and hands NZBGet the URL only when it
cannot reach it or gets a page that is not an NZB. ROMarr fetches it only from
a configured Prowlarr or indexer origin, and follows a redirect only to one of
those, as the built-in Usenet client does; NZBGet fetches any other link
itself, from its own network, as it did before. NZBVortex takes no URLs:
ROMarr fetches the NZB for it the same way, and a page that is not an NZB fails
the grab, as there is no URL to fall back to. A gzipped NZB is unpacked,
every member of it (up to 1000), within the same size limit; a corrupt one is
not an NZB.
The standalone Usenet client fetches the NZB itself, from the indexers it is
allowed to reach, and reports the indexer's answer the same way. So does the
Usenet Blackhole, which writes only an NZB into its folder, never an error
page.

A .torrent ROMarr fetches through Prowlarr counts the same way. Prowlarr
answers an indexer's failure with 500, and 429 with a `Retry-After` for the
indexer's own 429, while it has the indexer disabled, or at its grab limit; any
of those is the indexer refusing the grab, and a request moves on to its next
release, as it does after a gone torrent (404 or 410), which is blocklisted
like a gone NZB. Prowlarr's other answers (400 for a bad link, 401 or 403 for a
wrong API key) are about ROMarr's request and are not held against the indexer,
nor is a failure to reach Prowlarr or a file that is not a torrent. Torrents
from a directly configured indexer are handed to the download client as links,
so ROMarr does not see the answer.

An indexer that refuses a grab is then left out of automatic grabs (requests,
Wanted searches, RSS) for a while, on Sonarr and Radarr's schedule: one minute
after the first refusal, then 5 minutes, 15, 30, 1 hour, 3, 6, 12 and 24 hours
for each refusal after it, or for the `Retry-After` the indexer sent, up to 24
hours; a later refusal without one does not cut that wait short. Sonarr reads
`Retry-After` only from a 429 and does not back an indexer off for a Newznab
error document; ROMarr does both, because an indexer that reports its limit
that way is refusing all the same. A grab whose NZB ROMarr then fetches from
that indexer steps it back down one level, even if the download client then
rejects the upload, unless another grab was refused after that fetch began: as
with the search cooldown, an older success cannot cancel a newer refusal.

While it backs off it is also left out of searches, interactive and automatic,
and of RSS, as in Sonarr: ROMarr asks Prowlarr for its other indexers by
`indexerIds` (Prowlarr cannot do this itself, because it redirects usenet
downloads and never sees an indexer refuse one), and does not ask a directly
configured indexer at all. The Search page names the indexers it left out and
how long each still waits, the diagnostic search (`GET /api/search`) lists them
with `backing_off_seconds`, and a release already on the page and chosen by
hand is still sent. These name what that search left out, not every indexer
backing off at the time. With nothing backing off, or when Prowlarr cannot list
its indexers, the search is the one it always was. Without indexer ids
configured, the list of Prowlarr's indexers stands in for its "all indexers"
while one is left out, so it is read again after ten seconds: an indexer added
or enabled in Prowlarr is searched within seconds.

A directly configured indexer's own searches count too, as Sonarr counts them:
a 429, or a Newznab error document in place of results (a used up API limit, a
bad key), waits for its `Retry-After`, and one without a `Retry-After` climbs a
step like another HTTP error or a timeout; any other HTTP error waits for its
`Retry-After` when it sends one; a connection that never opened waits without
climbing; a search that works steps it back down, unless what the indexer last
refused was a grab: an indexer at its grab limit still answers searches, so
only a grab it hands over lifts that, even if searches on it failed after it.
Sonarr keeps one status for both. The terms of one search (the title, with the
platform, and the game's other titles) count as one: once one has failed on an
indexer, the terms not yet sent are not sent to it. A fault in ROMarr itself,
such as a feed it cannot parse, is not held against the indexer. Searches
through Prowlarr are not counted this way: Prowlarr backs off its own indexers
when their searches fail. Backoffs are kept by indexer name, as Prowlarr names
its indexers, so give each directly configured indexer its own name: two that
share one share a backoff.

Grabs are paced as Sonarr paces them: at most one every two seconds per host,
for every grab whose link is not a magnet, so an RSS pass, a Wanted sweep or a
request falling through to its next release reaches an indexer one grab at a
time. Links through Prowlarr all share its host, so they are paced together.
The wait happens before the download client is contacted and holds no lock;
the interval is held again as the grab reaches the host (after a request's
dispatch claim, right before the fetch), which waits only for a grab held up
since, so two grabs that queued behind the same lock do not reach the host
together. An automatic grab whose indexer started backing off while it waited
is not sent: it ends as a refused one would, and a request moves on to its
next release; between releases the peer can still cancel it, and a restart
there fails it, the refusal still counted on Wanted. A grab chosen by hand is
sent regardless.

Unlike the search cooldown, this is saved with ROMarr's state (the state file,
or the `romarr_indexer_status` table when `ROMARR_DATABASE_URL` is set), so a restart does not
send the next grab straight back to an indexer that asked ROMarr to wait; a
saved wait is never trusted for longer than 24 hours.

A request whose NZB the indexer refused moves on to the next best release
from the same search, from an indexer that is not backing off, up to three
releases in all. A download client that rejects a release does not move on.
While it tries them the request holds the game, as an RSS pass or Wanted sweep
does, so a sweep does not grab the game the refusal just put on Wanted.

## Feature inspiration and licensing

The behavior was independently implemented for ROMarr after reviewing the
feature description of [Questarr PR #1337](https://github.com/Doezer/Questarr/pull/1337),
commit `b2de36caa1b81a5dbbee36b491a423ad5701252d`, and its indexer documentation.
Questarr distributes its source under GPL-3.0; no Questarr implementation code
was copied or translated. ROMarr retains its MIT license and existing
standard-library plus requests runtime.
