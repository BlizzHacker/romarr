"""Import lists: hand ROMarr a list, let the clock do the asking.

Radarr calls these Import Lists -- an IMDb watchlist, a Trakt list -- and the
idea translates to ROMs better than it does to films, because ROM lists
already exist everywhere: "top 100 SNES games" articles, homebrew catalogue
dumps, a friend's spreadsheet, the text file beside a 1G1R set. Questarr's
one list is a Steam wishlist; this is the general case. (Full sets and 1G1R
stay with `collections.py`, which plans them from DATs -- a curated list and
a complete set are different promises.)

A list is stored configuration, like a download client: a name, a default
platform, and either pasted text or a URL fetched on the scheduler. Syncing
a list adds its titles to Wanted; the missing-search backoff does the rest.

**Each title is added once, ever.** A list is an instruction to acquire, not
a state to enforce: once a title has been added -- and later imported and
therefore removed from Wanted -- a re-sync must not resurrect it, or every
list becomes a slow loop re-downloading its own history. The ledger of what
each list already added is part of the list's stored state.

Parsing favours the shape lists actually arrive in. "Top 100" articles
number their entries; people paste them numbered. Comments and blank lines
are what text files contain. A tab or " - " splits title from platform for
mixed-platform lists, and a line's platform beats the list's default.
"""

from __future__ import annotations

import csv
import io
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import quote, urlsplit


OWNED_PROVIDERS = {
    "steam": "Steam", "gog": "GOG", "epic": "Epic Games",
    "battlenet": "Battle.net", "ea": "EA", "itchio": "itch.io",
    "humble": "Humble", "xbox": "Xbox", "psn": "PlayStation",
    "amazon": "Amazon Games", "ubisoft": "Ubisoft Connect",
}

log = logging.getLogger(__name__)


#: Symbols a storefront puts in a title and an indexer never does. Searching
#: for "World of Warcraft®" matches nothing anywhere, so every connector
#: that reads a store's own display name runs it through here first.
_LEGAL_MARKS = str.maketrans("", "", "®™©")


def clean_title(name: str) -> str:
    """A store's display title, as an indexer would ever see it written."""
    cleaned = str(name or "").translate(_LEGAL_MARKS)
    # Collapse the double spaces stripping a symbol can leave behind.
    return re.sub(r"\s{2,}", " ", cleaned).strip()


@dataclass(frozen=True)
class ListEntry:
    game: str
    platform: str = ""   # empty means "use the list's default"
    store_id: str = ""

    @property
    def key(self) -> str:
        return f"{self.platform}/{self.game.strip().lower()}"


#: "1. Super Metroid", "42) Chrono Trigger", "#3 Earthbound", "10 - F-Zero".
_NUMBERED = re.compile(r"^\s*#?\d{1,4}\s*[.)\-:]?\s+")

#: A comment is a `#` that is not a rank: a whole line starting `# ...`, or
#: an inline ` # ...`. `#3 Earthbound` is a rank and stays.
_COMMENT = re.compile(r"(?:^#(?!\d)|\s#).*$")


#: Recognized column names for CSV wishlist / library imports (Steam, GOG,
#: Playnite, Backloggd, LaunchBox, IGDB exports).
_CSV_TITLE_COLS = frozenset({"title", "name", "game", "game title", "game_title", "game name", "game_name"})
_CSV_PLATFORM_COLS = frozenset({"platform", "system", "console", "platform_name", "platform slug"})
_CSV_ID_COLS = frozenset({"appid", "steam_appid", "steam_id", "store_id", "gog_id"})
_CSV_SECONDARY_COLS = _CSV_PLATFORM_COLS | _CSV_ID_COLS | frozenset({
    "status", "rating", "score", "year", "release", "release_date", "release date",
    "genre", "genres", "store", "storefront", "source", "notes", "tags",
    "playtime", "hours", "date_added", "date added", "added", "developer",
    "publisher", "region", "price", "url", "link", "slug", "id",
})


def parse_csv_list(text: str) -> list[ListEntry] | None:
    """Parse a CSV wishlist/library export when the first content line is a header.

    Returns ``None`` if *text* does not start with a recognized multi-column
    export header (requiring both a title column and at least one other known
    game-export column so ordinary comma titles like ``Game, Net & Match!`` or
    ``Legend of Zelda, The`` fall through to the line-based parser untouched).
    """
    raw_lines = (text or "").splitlines(keepends=True)
    header_idx = None
    for idx, raw_line in enumerate(raw_lines):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        header_idx = idx
        break
    if header_idx is None or header_idx + 1 >= len(raw_lines) or "," not in raw_lines[header_idx]:
        return None
    try:
        header_row = next(csv.reader([raw_lines[header_idx]]))
    except csv.Error:
        return None
    if len(header_row) < 2:
        return None
    norm_cols = [col.strip().lstrip("\ufeff").lower() for col in header_row]
    title_idx = next((i for i, col in enumerate(norm_cols) if col in _CSV_TITLE_COLS), None)
    if title_idx is None:
        return None
    has_secondary = any(
        i != title_idx and col in _CSV_SECONDARY_COLS
        for i, col in enumerate(norm_cols)
    )
    if not has_secondary:
        return None
    plat_idx = next((i for i, col in enumerate(norm_cols) if col in _CSV_PLATFORM_COLS), None)
    id_idx = next((i for i, col in enumerate(norm_cols) if col in _CSV_ID_COLS), None)

    entries: list[ListEntry] = []
    seen: set[str] = set()
    # Keep the original post-header CSV stream intact with newline="" so CR-only,
    # CRLF, LF, and multi-line quoted fields containing '#' all parse cleanly.
    reader = csv.reader(io.StringIO("".join(raw_lines[header_idx + 1:]), newline=""))
    for row in reader:
        if not row or (len(row) == 1 and not row[0].strip()):
            continue
        if row[0].lstrip().startswith("#") and len(row) == 1:
            continue
        if title_idx >= len(row):
            continue
        title = clean_title(row[title_idx])
        if not title:
            continue
        platform = row[plat_idx].strip() if (plat_idx is not None and plat_idx < len(row)) else ""
        raw_id = row[id_idx].strip() if (id_idx is not None and id_idx < len(row)) else ""
        store_id = steam_app_id(raw_id) if (raw_id.isdigit() and norm_cols[id_idx] in ("appid", "steam_appid", "steam_id")) else raw_id[:64]
        entry = ListEntry(game=title, platform=platform, store_id=store_id)
        if entry.key in seen:
            continue
        seen.add(entry.key)
        entries.append(entry)
    return entries


def parse_list(text: str) -> list[ListEntry]:
    """Titles out of the text people actually paste.

    Accepts CSV exports (with a ``title``/``name``/``game`` header) as well as
    one title per line. `#` opens a comment. A tab, ` | `, or ` - ` after
    the title names that line's platform. Leading ranking numbers are
    stripped, because "top 100" lists arrive numbered and nobody should have
    to clean 100 lines by hand to use one.
    """
    csv_entries = parse_csv_list(text)
    if csv_entries is not None:
        return csv_entries
    entries: list[ListEntry] = []
    seen: set[str] = set()
    for raw in (text or "").splitlines():
        line = _COMMENT.sub("", raw).strip()
        if not line:
            continue
        line = _NUMBERED.sub("", line).strip()
        if not line:
            continue
        platform = ""
        for sep in ("\t", " | ", " - "):
            if sep in line:
                candidate, rest = line.rsplit(sep, 1)
                # Only take the split when the right side looks like a
                # platform name, not a subtitle: "Ecco - The Tides of Time"
                # must stay one title. Platform names are short and carry no
                # digits-with-colon shapes; three words is the ceiling
                # ("Super Nintendo Entertainment System" arrives as SNES).
                rest = rest.strip()
                if rest and len(rest.split()) <= 3 and not rest[0].isdigit():
                    line, platform = candidate.strip(), rest
                break
        if not line:
            continue
        entry = ListEntry(game=line, platform=platform)
        if entry.key in seen:
            continue
        seen.add(entry.key)
        entries.append(entry)
    return entries


def fetch_entries(cfg: dict, *, session=None) -> list[ListEntry]:
    """The entries a stored list currently names.

    A `paste` list reads its stored content; the others fetch. A fetch
    failure raises so the caller can report WHICH list failed -- swallowing
    it here would make an expired URL look like an empty list, and an empty
    list looks like success.
    """
    kind = str(cfg.get("type") or "paste").lower()
    if kind == "paste":
        if cfg.get("provider") in OWNED_PROVIDERS:
            # Store titles can contain dashes, ranking-like prefixes and hashes.
            return [ListEntry(game=line.strip())
                    for line in (cfg.get("content") or "").splitlines() if line.strip()]
        return parse_list(cfg.get("content") or "")
    if kind == "url":
        import requests
        url = str(cfg.get("url") or "").strip()
        if not url:
            return []
        response = (session or requests).get(url, timeout=30)
        response.raise_for_status()
        return parse_list(response.text)
    if kind == "steam":
        return _steam_entries(cfg, session=session)
    if kind == "gog":
        return _gog_entries(cfg, session=session)
    if kind == "xbox":
        return _xbox_entries(cfg, session=session)
    if kind == "psn":
        return _psn_entries(cfg, session=session)
    if kind == "itchio":
        return _itchio_entries(cfg, session=session)
    if kind == "epic":
        return _epic_entries(cfg, session=session)
    if kind == "ea":
        return _ea_entries(cfg, session=session)
    if kind == "battlenet":
        return _battlenet_entries(cfg, session=session)
    if kind == "humble":
        return _humble_entries(cfg, session=session)
    raise ValueError(f"unknown list type {kind!r}")


# --- Epic, EA, Battle.net ----------------------------------------------------
#
# ROMarr's README used to say these three "have no usable web API". That was
# wrong, and Playnite and LaunchBox were the standing counter-example: they
# have pulled *owned* libraries -- not just installed games -- from all
# three for years. Each does have a web API; what none of them has is an
# API key you can request. They authenticate with the session you already
# have in your browser, which is why the shape here is "open the page you
# are signed in to, copy what it shows you".
#
# So the credential ROMarr stores is the same one Playnite stores, obtained
# the same way, and every one of these is a real remote library sync rather
# than a local file scan.

#: Epic's launcher OAuth client. Public and unchanged for years -- it is
#: what Legendary, Heroic and Playnite all authenticate as, because Epic
#: issues no per-application credentials for this.
EPIC_CLIENT = "34a02cf8f4414e29b15921876da36f9a"
EPIC_SECRET = "daafbccc737745039dffe53d94fc76cf"
EPIC_TOKEN = ("https://account-public-service-prod03.ol.epicgames.com"
              "/account/api/oauth/token")
EPIC_LIBRARY = ("https://library-service.live.use1a.on.epicgames.com"
                "/library/api/public/items")
#: Where a signed-in browser is sent to mint an authorization code.
EPIC_CODE_PAGE = ("https://www.epicgames.com/id/api/redirect"
                  f"?clientId={EPIC_CLIENT}&responseType=code")


def _epic_token(cfg: dict, http) -> tuple[str, str]:
    """An access token, from a stored refresh token or a fresh auth code.

    Epic's authorization code is single-use and dies in minutes, so it is
    exchanged once and the refresh token that comes back is what persists.
    The caller writes the new refresh token back, which is why this returns
    both.
    """
    import base64

    auth = base64.b64encode(f"{EPIC_CLIENT}:{EPIC_SECRET}".encode()).decode()
    headers = {"Authorization": f"basic {auth}",
               "Content-Type": "application/x-www-form-urlencoded"}
    refresh = str(cfg.get("epic_refresh") or "").strip()
    code = str(cfg.get("epic_code") or "").strip()
    if refresh:
        data = {"grant_type": "refresh_token", "refresh_token": refresh}
    elif code:
        data = {"grant_type": "authorization_code", "code": code}
    else:
        return "", ""
    response = http.post(EPIC_TOKEN, data=data, headers=headers, timeout=30)
    if getattr(response, "status_code", 200) >= 400:
        # Epic names its refusals, and the two common ones need opposite
        # advice -- a live run pasted two fresh codes and was told both
        # times that the code was stale, when the account actually owed a
        # EULA acceptance.
        try:
            error = response.json() or {}
        except Exception:
            error = {}
        action = str((error.get("metadata") or {}).get("correctiveAction")
                     or "")
        if "corrective_action" in str(error.get("errorCode") or ""):
            if action == "EULA_ACCEPTANCE":
                raise ValueError(
                    "Epic says this account has updated terms to accept "
                    "(EULA), and the token API refuses everything until "
                    "then. Sign in at epicgames.com and accept the prompt "
                    "-- opening the Epic Games Launcher once also does it "
                    "-- then paste a fresh code.")
            raise ValueError(
                f"Epic requires corrective action on this account first: "
                f"{action or 'see epicgames.com'}. Resolve it there, then "
                "paste a fresh code.")
        raise ValueError(
            "Epic refused that code. It is single-use and expires in "
            "minutes -- open the code page again and paste a fresh one.")
    body = response.json() or {}
    return (str(body.get("access_token") or ""),
            str(body.get("refresh_token") or ""))


def _epic_entries(cfg: dict, *, session=None) -> list[ListEntry]:
    import requests
    http = session or requests
    access, refresh = _epic_token(cfg, http)
    if not access:
        return []
    # Handed back so the caller can persist it: the next sync uses the
    # refresh token and never asks for a code again.
    cfg["epic_refresh"] = refresh or cfg.get("epic_refresh", "")

    out: list[ListEntry] = []
    cursor, pages = "", 0
    while pages < 20:
        params = {"includeMetadata": "true"}
        if cursor:
            params["cursor"] = cursor
        response = http.get(EPIC_LIBRARY, params=params,
                            headers={"Authorization": f"bearer {access}"},
                            timeout=30)
        response.raise_for_status()
        body = response.json() or {}
        for record in body.get("records") or []:
            name = str(record.get("sandboxName")
                       or (record.get("metadata") or {}).get("title")
                       or "").strip()
            if name:
                out.append(ListEntry(game=clean_title(name)))
        cursor = str((body.get("responseMetadata") or {}).get("nextCursor") or "")
        pages += 1
        if not cursor:
            break
    return out


#: EA's own JS SDK client, the one accounts.ea.com issues browser tokens to.
EA_AUTH_PAGE = ("https://accounts.ea.com/connect/auth?client_id=ORIGIN_JS_SDK"
                "&response_type=token&redirect_uri=nucleus%3Arest"
                "&prompt=none&release_type=prod")
EA_IDENTITY = "https://gateway.ea.com/proxy/identity/pids/me"
#: The EA app's own aggregation API -- the living one. api1.origin.com's
#: entitlements endpoint 404s on valid tokens as EA switches Origin off.
EA_JUNO = "https://service-aggregation-layer.juno.ea.com/graphql"


def _ea_entries(cfg: dict, *, session=None) -> list[ListEntry]:
    """Owned EA titles, via the same entitlements API Playnite uses.

    The access token comes from EA's own auth endpoint in a signed-in
    browser -- EA issues no application keys, so this is the only
    credential that exists for it.
    """
    import requests
    http = session or requests
    token = str(cfg.get("ea_token") or "").strip()
    if not token:
        return []
    # tokeninfo is the public way from a token to the account id, and the
    # entitlements API is Origin-era: it wants the token in an `authtoken`
    # header with Origin's own Accept string, not a Bearer -- sending
    # Bearer is a 401 on a perfectly good token, which a live run hit.
    response = http.get("https://accounts.ea.com/connect/tokeninfo",
                        params={"access_token": token}, timeout=30)
    if getattr(response, "status_code", 200) >= 400:
        raise ValueError(
            "EA rejected that token. They are short-lived -- open the EA "
            "token page again and paste a fresh one.")
    pid = (response.json() or {}).get("pid_id")
    if not pid:
        raise ValueError("EA did not return an account id for that token; "
                         "paste a fresh one from the EA token page")
    # Origin's ecommerce2 endpoint answered a live 404 on a valid token:
    # EA is switching Origin off. The EA app itself reads the Juno GraphQL
    # aggregation layer, so that is what this asks -- and the response is
    # walked for product names rather than bound to a schema, because
    # Juno's shape has moved before and a rename must degrade to "found
    # fewer fields", not to a crash.
    response = http.post(
        EA_JUNO,
        json={"query": 'query { me { ownedGameProducts(locale: "en") '
                       '{ items { product { name displayType } } } } }'},
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/json"},
        timeout=30)
    if getattr(response, "status_code", 200) >= 400:
        raise ValueError(
            f"EA's game API refused the request "
            f"(HTTP {response.status_code}). The token may have expired -- "
            "they last a few hours -- paste a fresh one from the EA page.")
    body = response.json() or {}
    if body.get("errors") and not body.get("data"):
        raise ValueError(
            "EA answered with an error instead of a library -- paste a "
            "fresh token; they last a few hours.")

    names: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            product = node.get("product")
            if isinstance(product, dict) and product.get("name"):
                names.append(str(product["name"]))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(body.get("data") or {})
    out, seen = [], set()
    for name in names:
        cleaned = clean_title(name)
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            out.append(ListEntry(game=cleaned))
    return out


#: What a signed-in browser gets from Blizzard's own account page. It is a
#: plain JSON document listing the games on the account -- no key, no OAuth,
#: and the same source Playnite's Battle.net library reads.
BATTLENET_PAGE = "https://account.blizzard.com/api/games-and-subs"


def _battlenet_entries(cfg: dict, *, session=None) -> list[ListEntry]:
    """Owned Blizzard games.

    Two ways in, because Blizzard's page is JSON a person can simply copy:
    paste that document, or paste the session cookie and let ROMarr fetch
    it on every sync.
    """
    import json as _json
    import requests

    pasted = str(cfg.get("battlenet_json") or "").strip()
    if pasted:
        try:
            body = _json.loads(pasted)
        except ValueError:
            raise ValueError(
                "That is not the JSON from account.blizzard.com/api/"
                "games-and-subs -- copy the whole document the page shows.")
    else:
        cookie = str(cfg.get("battlenet_cookie") or "").strip()
        if not cookie:
            return []
        http = session or requests
        response = http.get(BATTLENET_PAGE,
                            headers={"Cookie": cookie,
                                     "Accept": "application/json"},
                            timeout=30)
        if getattr(response, "status_code", 200) >= 400:
            raise ValueError("Blizzard rejected that session cookie; sign in "
                             "again and copy a fresh one.")
        body = response.json() or {}

    games = body.get("gameAccounts") or body.get("games") or []
    out, seen = [], set()
    for game in games:
        name = clean_title(str((game.get("localizedGameName")
                                or game.get("gameName")
                                or game.get("name") or "")))
        # Blizzard lists one row per game ACCOUNT, not per game: two WoW
        # characters on separate accounts are two rows of the same title,
        # and Wanted must not hold it twice.
        if name and name.lower() not in seen:
            seen.add(name.lower())
            out.append(ListEntry(game=name))
    return out


# --- Steam ------------------------------------------------------------------
#
# The retro case for a Steam list is real: a lot of a Steam library IS retro
# -- the collections, the DOS re-releases, the ports -- and "get me the
# original cartridge versions of everything I own on Steam" is a sensible
# thing to ask an *arr for. The titles land in Wanted; the scorer decides
# what a title means on the chosen platform, exactly as it does for a pasted
# list.

STEAM_API = "https://api.steampowered.com"
STEAM_STORE = "https://store.steampowered.com"

#: How many wishlist appids get their names resolved per sync. The store's
#: appdetails endpoint answers one app per call and rate-limits around 200
#: per five minutes; a cap keeps a big wishlist from turning one sync into a
#: ban. The rest resolve on later syncs -- the ledger makes that cheap.
STEAM_WISHLIST_CAP = 150


STEAM_COMMUNITY = "https://steamcommunity.com"


def steam_app_id(value) -> str:
    """Return an app ID that can be interpolated into a Steam client link."""
    app_id = str(value or "")
    return app_id if re.fullmatch(r"[1-9][0-9]{0,9}", app_id) else ""


def _steam_public_entries(cfg: dict, http) -> list[ListEntry]:
    """Owned games from a PUBLIC Steam profile, with no API key at all.

    Steam's community pages expose an account's games as XML when the
    profile's game details are public -- the same data the Web API returns,
    reachable without a secret. This is the keyless path: a profile URL, a
    vanity name, or a 64-bit id is all it needs, so ROMarr never has to hold
    a Steam credential for the common case.
    """
    import re as _re
    import xml.etree.ElementTree as ET

    handle = str(cfg.get("profile") or cfg.get("steam_id") or "").strip()
    if not handle:
        return []
    # Accept a full profile URL, a bare vanity name, or a 64-bit id.
    handle = handle.rstrip("/")
    if "://" in handle or handle.lower().startswith(("steamcommunity.com", "www.steamcommunity.com")):
        # A pasted profile URL is reduced to its id; it never chooses the host.
        from urllib.parse import urlsplit
        parts = urlsplit(handle if "://" in handle else "https://" + handle)
        segments = [part for part in parts.path.split("/") if part]
        if (parts.scheme not in ("http", "https")
                or (parts.hostname or "").lower() not in ("steamcommunity.com", "www.steamcommunity.com")
                or len(segments) < 2 or segments[0] not in ("id", "profiles")):
            raise ValueError("Enter a steamcommunity.com profile URL, a vanity name or a 64-bit Steam id")
        kind, handle = segments[0], segments[1]
    else:
        kind = "profiles" if handle.isdigit() else "id"
    if not _re.fullmatch(r"[A-Za-z0-9_-]{2,64}", handle) or (kind == "profiles" and not handle.isdigit()):
        raise ValueError("Enter a steamcommunity.com profile URL, a vanity name or a 64-bit Steam id")
    base = f"{STEAM_COMMUNITY}/{kind}/{handle}"
    response = http.get(f"{base}/games?tab=all&xml=1", timeout=30,
                        allow_redirects=False)
    location = str(getattr(response, "headers", {}).get("Location") or "")
    if "login" in location:
        # Valve gated this endpoint behind sign-in in 2026 -- for EVERY
        # profile, public or not. Blaming the user's privacy settings here
        # sent somebody with a public profile hunting through Steam
        # settings for a switch that was already on.
        raise ValueError(
            "Valve now requires sign-in to read any profile's game list, "
            "public or not -- the keyless path is gone upstream. Get a free "
            "API key at steamcommunity.com/dev/apikey (takes a minute), "
            "Edit this list, and paste it in the API key field; your "
            "SteamID is already saved.")
    response.raise_for_status()
    try:
        root = ET.fromstring(response.text)
    except ET.ParseError:
        raise ValueError(
            "Steam answered with something that is not a game list -- set "
            "the profile's Game Details to Public, or add a free API key "
            "from steamcommunity.com/dev/apikey")
    out = []
    for game in root.findall(".//game"):
        name = (game.findtext("name") or "").strip()
        if name:
            out.append(ListEntry(game=name, store_id=steam_app_id(game.findtext("appID"))))
    if not out and root.tag == "response":
        raise ValueError("Steam did not recognise that profile")
    return out


def _steam_entries(cfg: dict, *, session=None) -> list[ListEntry]:
    import requests
    http = session or requests
    steam_id = str(cfg.get("steam_id") or "").strip()
    api_key = str(cfg.get("api_key") or "").strip()
    # No key? Take the keyless public-profile path -- owned games only, which
    # is what a public profile exposes (a wishlist still needs the API).
    if not api_key and str(cfg.get("source") or "owned").lower() != "wishlist":
        return _steam_public_entries(cfg, http)
    if not steam_id or not api_key:
        return []
    source = str(cfg.get("source") or "owned").lower()

    if source == "owned":
        response = http.get(
            f"{STEAM_API}/IPlayerService/GetOwnedGames/v1/",
            params={"key": api_key, "steamid": steam_id,
                    "include_appinfo": 1, "include_played_free_games": 1},
            timeout=30)
        response.raise_for_status()
        owned = response.json().get("response") or {}
        if "games" not in owned and "game_count" not in owned:
            raise ValueError("Steam did not return your owned library. Check the SteamID, key and Game Details privacy.")
        games = owned.get("games") or []
        return [ListEntry(game=clean_title(g["name"]), store_id=steam_app_id(g.get("appid")))
                for g in games if g.get("name")]

    # Wishlist appids come without names; each name is a store lookup.
    response = http.get(
        f"{STEAM_API}/IWishlistService/GetWishlist/v1/",
        params={"key": api_key, "steamid": steam_id}, timeout=30)
    response.raise_for_status()
    items = ((response.json().get("response") or {}).get("items")) or []
    out: list[ListEntry] = []
    for item in items[:STEAM_WISHLIST_CAP]:
        appid = item.get("appid")
        if not appid:
            continue
        try:
            detail = http.get(f"{STEAM_STORE}/api/appdetails",
                              params={"appids": appid,
                                      "filters": "basic"}, timeout=15)
            body = (detail.json() or {}).get(str(appid)) or {}
            name = ((body.get("data") or {}).get("name")) if body.get("success") else ""
        except Exception:
            # One unnamed app must not fail the list; it resolves next sync.
            continue
        if name:
            out.append(ListEntry(game=name))
    return out


# --- GOG --------------------------------------------------------------------
#
# GOG's public profile pages are backed by a JSON endpoint that needs no
# credential at all -- the profile just has to be public. GOG's catalogue is
# the most retro-relevant of the stores: most of it IS DOS and Amiga-era
# software sold again.

GOG_PROFILE = "https://www.gog.com/u/{username}/games/stats?page={page}"
GOG_WISHLIST_PAGE = "https://www.gog.com/u/{username}/wishlist"
GOG_PUBLIC_WISHLIST = (
    "https://embed.gog.com/public_wishlist/{user_id}/search"
    "?hiddenFlag=0&mediaType=game&page={page}&sortBy=title"
)
_GOG_HANDLE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_GOG_UID_PATTERNS = (
    re.compile(r"public_wishlist/(\d{4,24})"),
    re.compile(r'"(?:profileUserId|userId)"\s*:\s*"?(\d{4,24})"?'),
)


def _clean_gog_handle(raw: str) -> str:
    handle = str(raw or "").strip().rstrip("/")
    if not handle:
        return ""
    if "://" in handle or handle.lower().startswith(("gog.com/", "www.gog.com/")):
        parts = urlsplit(handle if "://" in handle else "https://" + handle)
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("http", "https") or host not in ("gog.com", "www.gog.com"):
            raise ValueError("Enter a gog.com profile URL, username, or numeric GOG user ID")
        segs = [s for s in parts.path.split("/") if s]
        if len(segs) >= 2 and segs[0] in ("u", "public_wishlist"):
            handle = segs[1]
        else:
            raise ValueError("Enter a gog.com profile URL, username, or numeric GOG user ID")
    if not _GOG_HANDLE_RE.fullmatch(handle):
        raise ValueError("Enter a valid GOG username or numeric GOG user ID")
    return handle


def _gog_wishlist_entries(handle: str, http) -> list[ListEntry]:
    user_id = handle if handle.isdigit() else ""
    if not user_id:
        page_resp = http.get(
            GOG_WISHLIST_PAGE.format(username=quote(handle, safe="")),
            timeout=30,
            allow_redirects=False,
        )
        status = getattr(page_resp, "status_code", 200)
        if status in (401, 403, 404):
            raise ValueError(
                "GOG wishlist is private or not found. Set your GOG wishlist "
                "privacy to Public in GOG settings, or enter your numeric GOG user ID."
            )
        page_resp.raise_for_status()
        html = str(getattr(page_resp, "text", "") or "")
        for pat in _GOG_UID_PATTERNS:
            m = pat.search(html)
            if m:
                user_id = m.group(1)
                break
        if not user_id:
            raise ValueError(
                "Could not locate a public GOG wishlist for that username. "
                "Confirm your wishlist is Public on gog.com, or enter your numeric GOG user ID."
            )

    out: list[ListEntry] = []
    seen: set[str] = set()
    page, pages = 1, 1
    while page <= pages and page <= 50:
        resp = http.get(
            GOG_PUBLIC_WISHLIST.format(user_id=user_id, page=page),
            timeout=30,
            allow_redirects=False,
        )
        status = getattr(resp, "status_code", 200)
        if status in (401, 403, 404):
            raise ValueError(
                "GOG wishlist is private or unavailable. Make sure your GOG "
                "wishlist visibility is set to Public."
            )
        resp.raise_for_status()
        body = resp.json() or {}
        pages = int(body.get("totalPages") or body.get("pages") or 1)
        products = body.get("products") or ((body.get("_embedded") or {}).get("items")) or []
        for item in products:
            if not isinstance(item, dict):
                continue
            raw_title = item.get("title") or ((item.get("game") or {}).get("title")) or ""
            title = clean_title(str(raw_title))
            if not title:
                continue
            gid = str(item.get("id") or "").strip()
            entry = ListEntry(game=title, store_id=f"gog:{gid}" if gid.isdigit() else "")
            if entry.key not in seen:
                seen.add(entry.key)
                out.append(entry)
        page += 1
    return out


def _gog_entries(cfg: dict, *, session=None) -> list[ListEntry]:
    import requests
    http = session or requests
    username = _clean_gog_handle(cfg.get("gog_username") or "")
    if not username:
        return []
    source = str(cfg.get("gog_source") or cfg.get("source") or "owned").strip().lower()
    if source == "wishlist":
        return _gog_wishlist_entries(username, http)
    out: list[ListEntry] = []
    page, pages = 1, 1
    while page <= pages and page <= 50:
        response = http.get(GOG_PROFILE.format(username=quote(username, safe=""), page=page),
                            timeout=30)
        response.raise_for_status()
        body = response.json() or {}
        pages = int(body.get("pages") or 1)
        for item in ((body.get("_embedded") or {}).get("items")) or []:
            title = ((item.get("game") or {}).get("title") or "").strip()
            if title:
                out.append(ListEntry(game=title))
        page += 1
    return out


# --- Xbox -------------------------------------------------------------------
#
# Microsoft's own Xbox API requires an Azure AD application and a full OAuth
# dance no self-hosted tool should ask its users to perform. OpenXBL
# (xbl.io) exists precisely for this: the user signs in there once, gets a
# personal API key, and the title history -- every game the account has
# played -- is one authenticated GET. That history IS the practical library:
# Microsoft exposes no purchased-games list even to OpenXBL.

XBOX_API = "https://api.xbl.io/v2"


def _xbox_entries(cfg: dict, *, session=None) -> list[ListEntry]:
    import requests
    http = session or requests
    key = str(cfg.get("openxbl_key") or "").strip()
    if not key:
        return []
    response = http.get(f"{XBOX_API}/achievements",
                        headers={"X-Authorization": key, "Accept": "application/json"},
                        timeout=30, allow_redirects=False)
    if response.status_code in (401, 403):
        raise ValueError("OpenXBL rejected the API key. Reconnect Xbox with a current key.")
    response.raise_for_status()
    body = response.json()
    if isinstance(body, dict) and "code" in body:
        code = str(body["code"])
        if code in ("401", "403"):
            raise ValueError("OpenXBL rejected the API key. Reconnect Xbox with a current key.")
        if code != "200":
            raise ValueError("OpenXBL could not read your Xbox activity. Try syncing again.")
        body = body.get("content")
    titles = body.get("titles") if isinstance(body, dict) else None
    if not isinstance(titles, list):
        raise ValueError("OpenXBL returned no Xbox title history. Try syncing again.")
    return [ListEntry(game=name) for title in titles if isinstance(title, dict)
            if (name := clean_title(str(title.get("name") or "")))]


# --- PlayStation ------------------------------------------------------------
#
# Sony has no public API either, but the community flow behind psn-api is
# stable and needs only the NPSSO token from the user's own browser session:
# NPSSO -> authorization code -> access token, then the trophy-title list is
# the played-games list. The NPSSO is a credential and is stored as one.

PSN_AUTH = "https://ca.account.sony.com/api/authz/v3/oauth"
PSN_API = "https://m.np.playstation.com/api"


def _psn_entries(cfg: dict, *, session=None) -> list[ListEntry]:
    import requests
    http = session or requests
    npsso = str(cfg.get("npsso") or "").strip()
    if not npsso:
        return []
    # Every failure below means the same thing to the operator -- the token
    # is wrong or has aged out -- so it is worth saying that rather than
    # letting an HTTPError bubble up as "something went wrong".
    stale = ValueError(
        "PlayStation refused that token. Open "
        "ca.account.sony.com/api/v1/ssocookie while signed in and paste "
        "what it shows; NPSSO tokens expire about every two months.")
    # Step 1: the code. Sony answers with a 302 whose Location carries it.
    response = http.get(
        f"{PSN_AUTH}/authorize",
        params={"access_type": "offline",
                "client_id": "09515159-7237-4370-9b40-3806e67c0891",
                "response_type": "code",
                "scope": "psn:mobile.v2.core psn:clientapp",
                "redirect_uri": "com.scee.psxandroid.scecompcall://redirect"},
        headers={"Cookie": f"npsso={npsso}"},
        allow_redirects=False, timeout=30)
    from urllib.parse import parse_qs, urlsplit

    location = response.headers.get("Location") or ""
    code = parse_qs(urlsplit(location).query).get("code", [""])[0]
    if not code:
        raise stale
    # Step 2: the token.
    response = http.post(
        f"{PSN_AUTH}/token",
        data={"code": code, "grant_type": "authorization_code",
              "redirect_uri": "com.scee.psxandroid.scecompcall://redirect",
              "token_format": "jwt"},
        headers={"Authorization": "Basic MDk1MTUxNTktNzIzNy00MzcwLTliNDAtMzgw"
                                  "NmU2N2MwODkxOnVjUGprYTV0bnRCMktxc1A="},
        timeout=30)
    if getattr(response, "status_code", 200) >= 400:
        raise stale
    token = (response.json() or {}).get("access_token") or ""
    if not token:
        raise stale
    # Step 3: the shelf.
    out: list[ListEntry] = []
    offset = 0
    while offset <= 800:
        response = http.get(
            f"{PSN_API}/trophy/v1/users/me/trophyTitles",
            params={"limit": 100, "offset": offset},
            headers={"Authorization": f"Bearer {token}"}, timeout=30)
        response.raise_for_status()
        body = response.json() or {}
        titles = body.get("trophyTitles") or []
        for title in titles:
            name = clean_title(str(title.get("trophyTitleName") or ""))
            if name:
                out.append(ListEntry(game=name))
        if len(titles) < 100:
            break
        offset += 100
    return out


# --- itch.io ----------------------------------------------------------------
#
# The straightforward one: itch.io hands out API keys in account settings
# and the owned-keys endpoint is the purchase list, paginated.

ITCHIO_API = "https://itch.io/api/1"


def _itchio_entries(cfg: dict, *, session=None) -> list[ListEntry]:
    import requests
    http = session or requests
    key = str(cfg.get("itchio_key") or "").strip()
    if not key:
        return []
    out: list[ListEntry] = []
    page = 1
    while page <= 50:
        response = http.get(f"{ITCHIO_API}/{key}/my-owned-keys",
                            params={"page": page}, timeout=30)
        response.raise_for_status()
        keys = (response.json() or {}).get("owned_keys") or []
        for row in keys:
            name = clean_title(str(((row.get("game") or {}).get("title")) or ""))
            if name:
                out.append(ListEntry(game=name))
        if not keys:
            break
        page += 1
    return out


# The Settings page renders list forms from this, the same way download
# clients and indexers describe themselves.
LIST_TYPES = {
    "paste": {
        "label": "Pasted list",
        "help": "One title per line. '# comments', ranking numbers and "
                "'Title<TAB>Platform' lines are understood.",
        "fields": ["name", "enable", "platform", "content"],
    },
    "url": {
        "label": "List at a URL",
        "help": "A plain-text list fetched on the List Sync schedule, so a "
                "list somebody else maintains keeps feeding Wanted.",
        "fields": ["name", "enable", "platform", "url"],
    },
    "steam": {
        "label": "Steam library / wishlist",
        "help": "Add a Steam Web API key and SteamID to sync your owned games "
                "or wishlist. Sign in through Steam to save your SteamID.",
        "fields": ["name", "enable", "platform", "profile", "steam_id",
                   "api_key", "source"],
    },
    "gog": {
        "label": "GOG profile / wishlist",
        "help": "Owned games or public wishlist on a public GOG profile. No "
                "credential -- set your profile or wishlist to Public under "
                "GOG Privacy settings.",
        "fields": ["name", "enable", "platform", "gog_username", "gog_source"],
    },
    "xbox": {
        "label": "Xbox (via OpenXBL)",
        "help": "Your Xbox title history -- every game the account has "
                "played. Sign in once at xbl.io for a personal API key; "
                "Microsoft exposes no purchase list, so played IS the "
                "practical library.",
        "fields": ["name", "enable", "platform", "openxbl_key"],
    },
    "psn": {
        "label": "PlayStation (via NPSSO)",
        "help": "Your PSN played-titles list. Sign in at playstation.com, "
                "then copy the NPSSO token from ca.account.sony.com/api/authz"
                "/v3/ssocookie -- it expires every couple of months.",
        "fields": ["name", "enable", "platform", "npsso"],
    },
    "itchio": {
        "label": "itch.io purchases",
        "help": "Everything you own on itch.io, via an API key from "
                "itch.io/user/settings/api-keys.",
        "fields": ["name", "enable", "platform", "itchio_key"],
    },
    "epic": {
        "label": "Epic Games library",
        "help": "Everything you own on Epic. Open Epic's code page while "
                "signed in and paste the authorizationCode -- it is "
                "exchanged once for a refresh token, so later syncs need "
                "nothing from you.",
        "fields": ["name", "enable", "platform", "epic_code"],
    },
    "ea": {
        "label": "EA library",
        "help": "Everything you own on EA, via the entitlements API. Open "
                "EA's token page while signed in and paste the access_token.",
        "fields": ["name", "enable", "platform", "ea_token"],
    },
    "battlenet": {
        "label": "Battle.net library",
        "help": "Your Blizzard games. Open account.blizzard.com's games "
                "page while signed in and paste the JSON it shows.",
        "fields": ["name", "enable", "platform", "battlenet_json"],
    },
    "humble": {
        "label": "Humble Bundle library",
        "help": "Every game ever bought or claimed on Humble, via its own "
                "API. Needs the _simpleauth_sess cookie from a signed-in "
                "browser -- no key programme exists.",
        "fields": ["name", "enable", "platform", "humble_cookie"],
    },
}

# --- Humble Bundle -----------------------------------------------------------

HUMBLE_API = "https://www.humblebundle.com/api/v1"


def _humble_entries(cfg: dict, *, session=None) -> list[ListEntry]:
    """Everything ever bought or claimed on Humble, via its own API.

    Humble's API answers to the browser's session cookie
    (`_simpleauth_sess`) and nothing else -- no key programme exists. Two
    calls: the order keys, then the orders in batches, keeping the
    subproducts that are actually games (a bundle also carries soundtracks
    and ebooks, identified by their download platforms).
    """
    import requests
    http = session or requests
    cookie = str(cfg.get("humble_cookie") or "").strip()
    if not cookie:
        return []
    if "_simpleauth_sess" not in cookie:
        cookie = f"_simpleauth_sess={cookie}"
    headers = {"Cookie": cookie, "Accept": "application/json"}

    response = http.get(f"{HUMBLE_API}/user/order", headers=headers,
                        timeout=30)
    if getattr(response, "status_code", 200) in (401, 403):
        raise ValueError(
            "Humble rejected that cookie. Sign in at humblebundle.com, then "
            "copy the _simpleauth_sess cookie value again -- it rotates "
            "when you sign out.")
    response.raise_for_status()
    keys = [str(o.get("gamekey") or "") for o in (response.json() or [])
            if o.get("gamekey")]

    out: list[ListEntry] = []
    seen: set[str] = set()
    for start in range(0, len(keys), 40):
        batch = keys[start:start + 40]
        query = "&".join(f"gamekey={k}" for k in batch)
        response = http.get(f"{HUMBLE_API}/orders?all_tpkds=true&{query}",
                            headers=headers, timeout=60)
        response.raise_for_status()
        for order in (response.json() or {}).values():
            for sub in (order.get("subproducts") or []):
                platforms = {str(d.get("platform") or "")
                             for d in (sub.get("downloads") or [])}
                # Games download for a platform; soundtracks and ebooks
                # download as "audio" and "ebook".
                if not platforms & {"windows", "mac", "linux", "android"}:
                    continue
                name = clean_title(str(sub.get("human_name") or ""))
                if name and name.lower() not in seen:
                    seen.add(name.lower())
                    out.append(ListEntry(game=name))
    return out


#: The one store with nothing to connect to, and why. This used to list EA,
#: Battle.net and Epic too, which was wrong: all three have web APIs that
#: return an owned library -- they authenticate with a browser session
#: rather than an issued key, which is what Playnite and LaunchBox have
#: always done and what ROMarr now does.
NO_API_STORES = {
    "Nintendo": "No web API, and nothing written to a PC to read either. "
                "Genuinely paste-only — and the one where DAT-verified "
                "acquisition matters most anyway.",
}


def owned_provider(cfg: dict) -> str:
    """Identify a storefront collection, including an explicit manual import."""
    kind = str(cfg.get("type") or "").lower()
    if kind == "steam" and str(cfg.get("source") or "").lower() == "wishlist":
        return ""
    if kind == "gog" and str(cfg.get("gog_source") or cfg.get("source") or "owned").strip().lower() == "wishlist":
        return ""
    provider = cfg.get("provider") if kind == "paste" else kind
    return provider if isinstance(provider, str) and provider in OWNED_PROVIDERS else ""


def owned_games(lists: list[dict], *, devices: Sequence[dict] = (), q: str = "",
                provider: str = "", offset: int = 0, limit: int = 100) -> dict:
    """Return a searchable page from account snapshots without credentials."""
    needle = q.strip().casefold()
    entries = {}
    steam_ids_by_title = {}
    pending = []
    sources = []
    labels = {**OWNED_PROVIDERS, "playnite": "Playnite"}

    def add_game(kind, row, label, basis, installed_on="", *, defer=True):
        name = row["name"]
        store_id = steam_app_id(row.get("store_id")) if kind == "steam" else ""
        title_key = (kind, "name", clean_title(name).casefold())
        key = title_key
        if store_id:
            key = (kind, "id", store_id)
            steam_ids_by_title.setdefault(title_key, set()).add(key)
        elif kind == "steam":
            if defer:
                pending.append((kind, row, label, basis, installed_on))
                return
            known_ids = steam_ids_by_title.get(title_key, ())
            if len(known_ids) == 1:
                key = next(iter(known_ids))
        game = entries.setdefault(key, {
            "name": name, "provider": kind, "provider_label": labels[kind],
            "store_id": store_id, "sources": [], "basis": basis, "installed_on": [],
        })
        if game["basis"] == "reported":
            game["basis"] = basis
        if label not in game["sources"]:
            game["sources"].append(label)
        if installed_on and installed_on not in game["installed_on"]:
            game["installed_on"].append(installed_on)

    for cfg in lists:
        kind = owned_provider(cfg)
        if not kind or not cfg.get("enable", True):
            continue
        snapshot = cfg.get("owned_snapshot")
        if snapshot is None:
            legacy = ([item.game for item in fetch_entries(cfg)]
                      if cfg.get("type") == "paste" else cfg.get("unmatched") or [])
            rows = [{"name": name} for name in legacy if isinstance(name, str)]
            at = ""
        else:
            rows = snapshot["games"]
            at = snapshot["at"]
        label = str(cfg.get("name") or labels[kind])
        basis = "activity" if kind in ("psn", "xbox") else "library"
        sources.append({"provider": kind, "label": label, "at": at,
                        "count": len(rows), "cached_legacy": snapshot is None,
                        "failed": bool((cfg.get("last_sync") or {}).get("error")),
                        "basis": basis})
        for row in rows:
            add_game(kind, row, label, basis)

    for device in devices:
        label = device["name"]
        for row in device["games"]:
            installed_on = label if row["installed"] else ""
            add_game(row["provider"], row, label, "reported", installed_on)

    for args in pending:
        add_game(*args, defer=False)

    counts: dict[str, int] = {}
    matches = []
    for item in entries.values():
        kind = item["provider"]
        counts[kind] = counts.get(kind, 0) + 1
        if (not provider or kind == provider) and needle in item["name"].casefold():
            matches.append(item)
    matches.sort(key=lambda game: (game["name"].casefold(), game["provider"]))
    return {"items": matches[offset:offset + limit], "offset": offset,
            "total": len(matches), "providers": [
                {"id": kind, "name": label, "count": counts.get(kind, 0)}
                for kind, label in labels.items() if counts.get(kind)
                or any(source["provider"] == kind for source in sources)],
            "sources": sources, "devices": [
                {"name": device["name"], "os": device["os"], "at": device["at"],
                 "count": len(device["games"])} for device in devices],
            }


DEVICE_REPORT_MAX_BYTES = 4 * 1024 * 1024
DEVICE_REPORT_MAX_GAMES = 25_000


def device_report(body, at: str) -> dict:
    """Accept a bounded catalogue snapshot containing no paths or credentials."""
    if not isinstance(body, dict):
        raise ValueError("Expected a device report")
    key = str(body.get("device_id") or "").strip().lower()
    name = str(body.get("name") or "").strip()
    os_name = str(body.get("os") or "").lower()
    games = body.get("games")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,79}", key) or not 1 <= len(name) <= 100:
        raise ValueError("A valid device ID and name are required")
    if os_name not in {"windows", "linux", "macos", "other"}:
        raise ValueError("Unknown device operating system")
    if not isinstance(games, list) or len(games) > DEVICE_REPORT_MAX_GAMES:
        raise ValueError(f"Report no more than {DEVICE_REPORT_MAX_GAMES:,} games")
    rows = []
    for row in games:
        if not isinstance(row, dict):
            raise ValueError("Each device game must be an object")
        title = str(row.get("name") or "").strip()
        provider = str(row.get("provider") or "").lower()
        if not title or len(title) > 400 or provider not in (*OWNED_PROVIDERS, "playnite"):
            raise ValueError("Each device game needs a title and a known storefront")
        rows.append({"name": title, "provider": provider, "installed": row.get("installed") is True,
                     "store_id": steam_app_id(row.get("store_id")) if provider == "steam" else ""})
    return {"id": key, "name": name, "os": os_name, "at": at, "games": rows}
