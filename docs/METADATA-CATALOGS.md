# Optional metadata catalogs

Under **Settings → Metadata**, add providers in the order you want ROMarr
to try them. It uses the first matching metadata provider, so adding
LaunchBox after ScreenScraper makes it a fallback. The filename lookup
tester has a **Platform** field; both these providers require a known
platform and an exact normalized title, and reject ambiguous results.
LaunchBox also ignores accents on Latin letters, so
`Pokemon Emerald Version` finds `Pokémon Emerald Version`.

**LaunchBox Games Database** requires no key. Enabling it downloads the
official Metadata.zip in the background and builds a local SQLite index
beside the ROMarr state file. The first index takes time: the public ZIP
is over 100 MB and needs several hundred MB of free local disk while
building, including room for the previous index during updates. ROMarr
checks once a week and reuses the old index if a refresh fails. When an
update changes how titles are normalized, the existing index is rebuilt
at the next check. Until then, the older index still matches titles
using its original rules. Archive,
network and indexing limits are enforced. The data is not shipped or
redistributed by ROMarr. See [LaunchBox's database announcement](https://forums.launchbox-app.com/topic/30050-tips-and-suggestions-for-games-database/)
and its [image information](https://forums.launchbox-app.com/topic/54163-is-there-a-public-way-to-get-images-from-the-launchbox-games-database/).

**MobyGames** uses your own v2 API key. Obtain and use it according to
your [MobyGames subscription](https://www.mobygames.com/api/subscribe/)
and [API documentation](https://www.mobygames.com/info/api/). The key
stays on the ROMarr server and is masked in its settings API. ROMarr
makes at most one lookup per key every ten seconds, honors temporary rate
limits, and caches small results locally in memory. During a cooldown
it skips the lookup rather than blocking imports. ROMarr credits and
links to MobyGames results. Hobbyist access is not permission for
commercial use or redistribution.
