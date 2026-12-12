"""rqbit (ikatson/rqbit), driven over its HTTP API.

Every endpoint, parameter and field below is taken from rqbit's own README or
from librqbit's source as published on docs.rs (librqbit 9.1.0 at the time of
writing); the bracketed tags are cited again where each one is used:

  [README]  https://github.com/ikatson/rqbit -- "HTTP API": listens on
            http://127.0.0.1:3030 unless told otherwise; `POST /torrents`
            takes a magnet, an http(s) link or the bytes of a .torrent as the
            request body, with the optional query parameters `overwrite`,
            `only_files_regex`, `output_folder` and `list_only`; basic auth is
            switched on server-side with
            `RQBIT_HTTP_BASIC_AUTH_USERPASS=username:password`.
  [ROUTES]  https://docs.rs/crate/librqbit/latest/source/src/http_api/handlers/mod.rs
            (GET /, GET /torrents, GET /torrents/{id}, GET
            /torrents/{id}/stats/v1, POST /torrents, POST
            /torrents/{id}/forget, POST /torrents/{id}/delete)
  [AUTH]    https://docs.rs/crate/librqbit/latest/source/src/http_api/mod.rs
            (the `Authorization: Basic` check and its `WWW-Authenticate` 401)
  [TYPES]   https://docs.rs/crate/librqbit/latest/source/src/api.rs
            (TorrentListResponse, TorrentDetailsResponse, ApiAddTorrentResponse,
            ApiTorrentListOpts.with_stats)
  [STATS]   https://docs.rs/crate/librqbit/latest/source/src/torrent_state/stats.rs
            (TorrentStats: state, file_progress, error, progress_bytes,
            total_bytes, finished, live.download_speed / time_remaining)
  [OPTIONS] https://docs.rs/crate/librqbit/latest/source/src/session.rs
            (AddTorrentOptions.overwrite / output_folder, and how the folder
            of an added torrent is chosen)
  [ERRORS]  https://docs.rs/crate/librqbit/latest/source/src/api_error.rs
            (error JSON: error_kind, human_readable, status; 404/401/500)
  [SPEED]   https://docs.rs/crate/librqbit-core/latest/source/src/speed_estimator.rs
            (`mbps` is bytes per second / 1024 / 1024)
  [SNAPSHOT] https://docs.rs/crate/librqbit/latest/source/src/torrent_state/live/stats/snapshot.rs
            (StatsSnapshot.peer_stats)
  [PEERS]   https://docs.rs/crate/librqbit/latest/source/src/torrent_state/live/peers/stats/mod.rs
            (AggregatePeerStats: queued, connecting, live, live_seeders, ...)

`time_remaining.duration` is a plain Rust Duration [STATS:
DurationWithHumanReadable], which serde writes as {"secs": .., "nanos": ..};
anything else there is read as "no estimate" rather than guessed at.
"""

from __future__ import annotations

import logging
import math
import re
import threading
import time
import uuid
from dataclasses import dataclass

import requests

from .downloaders import (
    FIELD, _COMMON, _PATH_MAPPING_FIELDS, _bounded_timeout, _retry_after,
    _safe_stem, base_url_for,
)

log = logging.getLogger(__name__)

#: A v1 (sha1, 40 hex) or v2 (sha256, 64 hex) infohash, as rqbit prints them.
_HASH = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

#: Links and magnets are cut out of any error text rqbit sends back before it
#: is shown or logged: a .torrent link from Prowlarr carries its API key, and
#: a private tracker's announce URL carries a passkey.
_LINK = re.compile(r"(?:magnet:\?|https?://)\S+", re.I)


@dataclass(frozen=True)
class RqbitConfig:
    base_url: str
    username: str = ""
    password: str = ""
    save_path: str = ""      # blank: rqbit's own default output folder
    category: str = ""       # rqbit has no labels; carried for the status row
    timeout: int = 30


def _join_remote(directory: str, leaf: str) -> str:
    """Join a folder on the rqbit host with one more component.

    The folder belongs to the machine rqbit runs on, which need not be the one
    ROMarr runs on, so neither os.path nor pathlib can be asked which
    separator it uses. A path written with backslashes and no forward slashes
    is a Windows one; anything else is joined with "/".
    """
    raw = str(directory or "")
    separator = "\\" if ("\\" in raw and "/" not in raw) else "/"
    base = raw.rstrip("/\\")
    if not base:
        return (raw[:1] + leaf) if raw else leaf
    return base + separator + leaf


def _remote_dir_ok(directory) -> bool:
    """An absolute folder with no `..` in it and no NUL, on either OS.

    rqbit reports where it wrote a torrent, and that string is handed to the
    importer as a place to read from. A relative or climbing path there is a
    bug or a lie, and either way not somewhere to go looking.
    """
    if not isinstance(directory, str) or not directory or "\x00" in directory:
        return False
    parts = directory.replace("\\", "/").split("/")
    if ".." in parts:
        return False
    return directory.startswith(("/", "\\")) or bool(
        re.match(r"^[A-Za-z]:[\\/]", directory))


def _btih(link: str) -> str:
    """A magnet's infohash in lower case, or "" for anything else.

    retained_collection does the parsing (it knows base32 and v2 hashes);
    a link urllib cannot split is simply not a magnet ROMarr can name.
    """
    if not str(link or "").lower().startswith("magnet:"):
        return ""
    from .retained_collection import magnet_hash

    try:
        return magnet_hash(link)
    except ValueError:
        return ""


def _number(value, default: float = 0.0) -> float:
    """A finite float, or `default` for anything else rqbit might send."""
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


class Rqbit:
    """rqbit's HTTP API, and the three things about it that bite.

    **A magnet add does not answer until rqbit has the metadata.** `POST
    /torrents` resolves the magnet against peers before it returns, and that
    wait has no deadline of its own [OPTIONS: add_torrent_internal awaits
    resolve_magnet]. Thirty seconds is a perfectly healthy swarm on a bad day,
    so a magnet gets a longer budget, and a timeout is followed by one look
    for its infohash before it is believed: rqbit may have finished the add
    just after ROMarr stopped waiting.

    **An explicit output folder is used as-is.** rqbit invents a per-torrent
    subfolder only when it picks the folder itself [OPTIONS: the
    `(Some(o), None) => PathBuf::from(o)` arm]. Hand it the same Save Path for
    every grab and a multi-file torrent spills its files straight into that
    shared folder, where nobody can tell them from the last torrent's. So a
    configured Save Path gets one subfolder per release, named after it, and
    `completed` reports that subfolder rather than the shared root.

    **Nothing resumes without `overwrite`.** "Even when all the torrent pieces
    have been written, `overwrite` needs to be enabled in order to
    resume/seed the torrent", and it is off by default "for safety"
    [OPTIONS: AddTorrentOptions.overwrite]. A re-grab of a release whose
    files are still on disk is refused without it, so every add sends it.

    rqbit has no labels or categories, so `completed` reports every finished
    torrent it holds, the way aria2's does; the importer claims only the ones
    whose infohash or title it is waiting for.
    """

    protocol = "torrent"
    name = "rqbit"

    #: `add` takes the release title, which names the release's subfolder.
    TAKES_NAME = True

    #: The body of `POST /torrents` may be the .torrent itself [README], so a
    #: Prowlarr link -- which carries Prowlarr's API key -- can be fetched
    #: here and only its bytes handed over.
    supports_torrent_file = True

    #: Seconds a magnet add may take. Not configurable, deliberately: the
    #: request timeout field means "how long a working daemon takes to
    #: answer", and a magnet add is the one call where rqbit is working and
    #: still has not answered.
    MAGNET_TIMEOUT = 90.0

    #: How long to stay quiet after a 429/503 that names no Retry-After.
    BUSY_FALLBACK = 30.0

    def __init__(self, config: RqbitConfig,
                 session: requests.Session | None = None):
        self._config = config
        self._session = session or requests.Session()
        self._added = threading.local()
        self._not_before = 0.0
        self._timed_out = False
        #: Why the last call failed, or what answered -- the form's Test
        #: button shows it.
        self.detail = ""
        #: Why the last add failed; the grab path shows it on the queue row.
        self.last_error = ""
        #: Set when `completed` could not ask rqbit at all, so the stalled-
        #: download sweep reads "could not tell" rather than "not there".
        self._last_api_error = False

    #: The infohash of the torrent the last `add` on this thread created.
    @property
    def last_job_id(self) -> str:
        return getattr(self._added, "job_id", "")

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url)

    def _request(self, method: str, path: str, *, params: dict | None = None,
                 body: bytes | None = None, content_type: str = "",
                 timeout: float | None = None, expect_json: bool = True,
                 _deadline: float | None = None):
        """One API call: the decoded JSON, or None with `detail` saying why.

        Never raises. An unreachable daemon is something the status page
        shows, and an import sweep that met one must carry on with the next
        client. With `expect_json` off, any 2xx answer is {} -- for actions
        whose success is the status code, not the body.
        """
        self._timed_out = False
        if time.monotonic() < self._not_before:
            self.detail = "rqbit asked ROMarr to wait; not calling it again yet"
            return None
        req_timeout = _bounded_timeout(timeout or self._config.timeout,
                                       _deadline)
        if req_timeout is None:
            return None
        kwargs: dict = {"timeout": req_timeout}
        if params:
            kwargs["params"] = params
        if self._config.username:
            # rqbit checks `Authorization: Basic` and nothing else [AUTH].
            kwargs["auth"] = (self._config.username, self._config.password)
        if body is not None:
            kwargs["data"] = body
            kwargs["headers"] = {"Content-Type": content_type
                                 or "application/octet-stream"}
        url = self._config.base_url.rstrip("/") + path
        try:
            response = getattr(self._session, method)(url, **kwargs)
        except requests.Timeout:
            self._timed_out = True
            self.detail = "rqbit did not answer in time"
            log.warning("rqbit %s %s timed out", method.upper(), path)
            return None
        except requests.RequestException as err:
            # The class only: the message can carry the URL.
            self.detail = f"could not reach rqbit ({err.__class__.__name__})"
            log.warning("rqbit %s %s failed: %s", method.upper(), path,
                        err.__class__.__name__)
            return None
        status = int(getattr(response, "status_code", 200) or 200)
        if status in (429, 503):
            headers = getattr(response, "headers", None) or {}
            wait = _retry_after(headers.get("Retry-After", ""),
                                self.BUSY_FALLBACK)
            self._not_before = time.monotonic() + wait
            self.detail = (f"rqbit is busy (HTTP {status}); "
                           f"trying again in {int(wait)}s")
            log.warning("rqbit %s %s: HTTP %s, backing off %.0fs",
                        method.upper(), path, status, wait)
            return None
        if status == 401:
            # [AUTH]: a missing or wrong `Authorization: Basic` is a 401.
            self.detail = ("rqbit refused the username or password "
                           "(RQBIT_HTTP_BASIC_AUTH_USERPASS)")
            return None
        if status >= 400:
            self.detail = f"rqbit answered HTTP {status}{self._reason(response)}"
            log.warning("rqbit %s %s: HTTP %s", method.upper(), path, status)
            return None
        if not expect_json:
            return {}
        try:
            return response.json()
        except ValueError:
            self.detail = ("rqbit's address answered with something that is "
                           "not JSON -- a login page or another app in front "
                           "of it?")
            log.warning("rqbit %s %s: the answer was not JSON",
                        method.upper(), path)
            return None

    @staticmethod
    def _reason(response) -> str:
        """rqbit's own words for a failure [ERRORS], with any link cut out."""
        try:
            body = response.json()
        except (ValueError, AttributeError):
            return ""
        text = body.get("human_readable") if isinstance(body, dict) else ""
        text = _LINK.sub("<link>", str(text or "")).strip()
        return f": {text[:200]}" if text else ""

    # -- health -----------------------------------------------------------

    def reachable(self) -> bool:
        if not self.configured:
            self.detail = "no URL set"
            return False
        # GET / lists the API and names the version [README, ROUTES].
        body = self._request("get", "/")
        if not isinstance(body, dict):
            if body is not None:
                self.detail = "that address answered, but not the way rqbit does"
            return False
        version = str(body.get("version") or "").strip()
        self.detail = f"rqbit {version[:32]}" if version else "rqbit"
        return True

    # -- adding -----------------------------------------------------------

    def _add_params(self, save_path: str | None, name: str,
                    link: str = "") -> dict:
        """Query parameters for `POST /torrents` [README, OPTIONS]."""
        params = {"overwrite": "true"}
        folder = save_path or self._config.save_path
        if folder:
            leaf = _safe_stem(name) or _btih(link)
            params["output_folder"] = _join_remote(
                folder, leaf or f"romarr-{uuid.uuid4().hex[:12]}")
        return params

    def _accept(self, body) -> bool:
        """Read ApiAddTorrentResponse [TYPES] and remember its infohash."""
        if not isinstance(body, dict):
            return False
        details = body.get("details") if isinstance(body.get("details"), dict) else {}
        identity = str(details.get("info_hash") or "").strip().lower()
        if _HASH.fullmatch(identity):
            self._added.job_id = identity
        return True

    def add(self, magnet_or_url: str, *, save_path: str | None = None,
            name: str = "") -> bool:
        """Hand rqbit a magnet or a .torrent link [README: POST /torrents]."""
        self._added.job_id = ""
        self.last_error = ""
        if not self.configured:
            self.last_error = "rqbit has no URL set"
            return False
        link = str(magnet_or_url or "").strip()
        if not link:
            return False
        is_magnet = link.lower().startswith("magnet:")
        timeout = (max(float(self._config.timeout), self.MAGNET_TIMEOUT)
                   if is_magnet else None)
        body = self._request("post", "/torrents",
                             params=self._add_params(save_path, name, link),
                             body=link.encode("utf-8"),
                             content_type="text/plain", timeout=timeout)
        if body is None and is_magnet and self._timed_out:
            if self._adopt_after_timeout(link):
                return True
            self.last_error = self.detail
            return False
        if not self._accept(body):
            self.last_error = self.detail or "rqbit did not accept the torrent"
            log.warning("rqbit refused the torrent: %s", self.detail)
            return False
        return True

    def _adopt_after_timeout(self, magnet: str) -> bool:
        """After a magnet add timed out, ask once whether rqbit has it now.

        `GET /torrents/{id_or_infohash}` answers 404 for a torrent rqbit does
        not hold [ROUTES, ERRORS], so a TorrentDetailsResponse naming the same
        infohash is proof enough that the add went through after all.
        """
        identity = _btih(magnet)
        if not identity:
            return False
        body = self._request("get", f"/torrents/{identity}")
        found = (str(body.get("info_hash") or "").lower()
                 if isinstance(body, dict) else "")
        if found != identity:
            self.detail = ("rqbit could not find the magnet's metadata in "
                           f"{int(self.MAGNET_TIMEOUT)}s -- no peers answered")
            return False
        self._added.job_id = identity
        return True

    def add_torrent_file(self, torrent: bytes, *, save_path: str | None = None,
                         name: str = "") -> bool:
        """Upload .torrent bytes fetched by ROMarr [README: --data-binary].

        rqbit reads a body that is neither a URL nor a magnet as the torrent
        itself, and refuses bodies over its upload limit (10 MiB unless the
        server was started with a larger one) [ROUTES: h_torrents_post].
        """
        self._added.job_id = ""
        self.last_error = ""
        if not self.configured or not torrent:
            self.last_error = "rqbit has no URL set" if torrent else ""
            return False
        body = self._request("post", "/torrents",
                             params=self._add_params(save_path, name),
                             body=bytes(torrent),
                             content_type="application/x-bittorrent")
        if not self._accept(body):
            self.last_error = self.detail or "rqbit did not accept the torrent file"
            log.warning("rqbit refused the torrent file: %s", self.detail)
            return False
        return True

    # -- reading ----------------------------------------------------------

    def _rows(self, *, _deadline: float | None = None) -> list[dict]:
        """Every torrent with its stats, normalised; [] when rqbit cannot say.

        `GET /torrents?with_stats=true` carries each torrent's stats in one
        answer [TYPES: ApiTorrentListOpts]. An rqbit from before that option
        ignores it and lists torrents bare, so a row without stats is asked
        about on its own at `/torrents/{id}/stats/v1` [ROUTES] -- inside the
        same deadline, so a long list on an old rqbit cannot hold a sweep.
        """
        body = self._request("get", "/torrents", params={"with_stats": "true"},
                             _deadline=_deadline)
        listing = body.get("torrents") if isinstance(body, dict) else None
        if not isinstance(listing, list):
            self._last_api_error = True
            return []
        rows = []
        for row in listing[:10000]:
            if not isinstance(row, dict):
                continue
            identity = str(row.get("info_hash") or "").strip().lower()
            if not _HASH.fullmatch(identity):
                continue
            stats = row.get("stats")
            if not isinstance(stats, dict):
                stats = self._request("get", f"/torrents/{identity}/stats/v1",
                                      _deadline=_deadline)
                if not isinstance(stats, dict):
                    self._last_api_error = True
                    continue
            rows.append(self._normalise(identity, row, stats))
        return rows

    @staticmethod
    def _normalise(identity: str, row: dict, stats: dict) -> dict:
        """One torrent in the shape the rest of this class reads [STATS]."""
        state = str(stats.get("state") or "").lower()
        total = _number(stats.get("total_bytes"))
        done = _number(stats.get("progress_bytes"))
        finished = stats.get("finished") is True
        live = stats.get("live") if isinstance(stats.get("live"), dict) else {}
        speed_block = live.get("download_speed")
        # [SPEED]: rqbit's "mbps" is mebibytes per second, not megabits.
        mbps = _number(speed_block.get("mbps")) if isinstance(speed_block, dict) else 0.0
        remaining = live.get("time_remaining")
        eta = None
        if isinstance(remaining, dict):
            # A Rust Duration, which serde writes as {"secs": .., "nanos": ..}.
            duration = remaining.get("duration")
            if isinstance(duration, dict):
                eta = _number(duration.get("secs"), -1.0)
        file_progress = stats.get("file_progress")
        # [SNAPSHOT][PEERS]: connected seeders, for the stall check. An rqbit
        # that predates `live_seeders` reports connected peers instead --
        # a peer is still a reason to wait.
        snapshot = live.get("snapshot") if isinstance(live.get("snapshot"), dict) else {}
        peers = (snapshot.get("peer_stats")
                 if isinstance(snapshot.get("peer_stats"), dict) else {})
        seeds = peers.get("live_seeders", peers.get("live"))
        return {
            "hash": identity,
            "name": str(row.get("name") or ""),
            "folder": row.get("output_folder"),
            "files": len(file_progress) if isinstance(file_progress, list) else 0,
            "state": state,
            "finished": finished and state in ("live", "paused"),
            "fraction": (max(0.0, min(1.0, done / total)) if total > 0
                         else (1.0 if finished else 0.0)),
            "speed": max(0, int(mbps * 1024 * 1024)),
            "eta": int(eta) if eta is not None and 0 <= eta < 8640000 else None,
            "seeds": max(0, int(_number(seeds))),
            "error": str(stats.get("error") or ""),
        }

    @staticmethod
    def _content_path(row: dict) -> str:
        """Where a finished torrent's payload is, or "" if that is unclear.

        `output_folder` is the folder the torrent's files were written into
        [TYPES]. For a multi-file torrent that folder is the torrent's own --
        rqbit made it, or ROMarr named it per release -- so it is the content.
        A single file sits in it beside, potentially, everything else, so the
        content is that one file. A torrent whose file count is unknown is
        skipped rather than guessed at: guessing "folder" for a single-file
        torrent points the importer at a shared download directory.
        """
        folder = row.get("folder")
        if not _remote_dir_ok(folder) or row["files"] < 1:
            return ""
        if row["files"] >= 2:
            return folder.rstrip("/\\") or folder
        name = row["name"]
        if not name or name in (".", "..") or "/" in name or "\\" in name:
            return ""
        return _join_remote(folder, name)

    def completed(self, timeout: float | None = None) -> list[dict]:
        """Finished rqbit torrents, bounded by `timeout`.

        `finished` is rqbit's own verdict that every selected byte is on disk
        [STATS]; a torrent still initialising (checking its files) or in the
        error state is not reported whatever that flag says.
        """
        self._last_api_error = False
        if not self.configured:
            return []
        deadline = (None if timeout is None
                    else time.monotonic() + max(0.0, float(timeout)))
        out = []
        for row in self._rows(_deadline=deadline):
            if not row["finished"]:
                continue
            content = self._content_path(row)
            if not content:
                continue
            out.append({"id": row["hash"], "hash": row["hash"],
                        "name": row["name"] or content.replace("\\", "/").rsplit("/", 1)[-1],
                        "save_path": row["folder"], "content_path": content,
                        "state": "complete"})
        return out

    #: rqbit's four states [STATS], in qBittorrent's words -- the stall check
    #: in app.py reads those. A paused torrent is waiting, not dead.
    @staticmethod
    def _qbit_state(row: dict) -> str:
        state, finished = row["state"], row["finished"]
        if state == "initializing":
            return "checkingDL"
        if state == "live":
            return "uploading" if finished else "downloading"
        if state == "paused":
            return "pausedUP" if finished else "pausedDL"
        if state == "error":
            return "error"
        return "unknown"

    def active_downloads(self) -> list[dict]:
        """Every torrent, shaped for the stall check: alive or not."""
        if not self.configured:
            return []
        return [{"hash": row["hash"], "id": row["hash"], "name": row["name"],
                 "progress": row["fraction"], "dlspeed": row["speed"],
                 "num_seeds": row["seeds"], "state": self._qbit_state(row)}
                for row in self._rows()]

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Per-infohash progress for the queue page, inside `deadline`."""
        if not self.configured:
            return {}
        if deadline is None:
            deadline = time.monotonic() + 2
        return {row["hash"]: {"progress": round(row["fraction"] * 100, 1),
                              "eta": row["eta"], "speed": row["speed"],
                              "dl_state": self._qbit_state(row)}
                for row in self._rows(_deadline=deadline)}

    def remove_download(self, download_id: str, *,
                        delete_files: bool = False) -> bool:
        """Drop a torrent ROMarr added, keeping its files unless asked.

        `forget` removes the torrent and leaves the data; `delete` removes
        both [ROUTES]. Only an infohash is accepted: rqbit's numeric ids are
        reused, and removing "torrent 3" after a restart could remove
        somebody else's.
        """
        identity = str(download_id or "").strip().lower()
        if not self.configured or not _HASH.fullmatch(identity):
            return False
        action = "delete" if delete_files else "forget"
        return self._request("post", f"/torrents/{identity}/{action}",
                             expect_json=False) is not None


def _stamp(client, cfg: dict, label: str):
    """The identity build_client gives every client it makes."""
    client.config_id = cfg.get("id")
    client.display_name = cfg.get("name") or label
    client.enabled = bool(cfg.get("enable", True))
    remote_path = str(cfg.get("remote_path") or "").strip()
    local_path = str(cfg.get("local_path") or "").strip()
    if remote_path and local_path:
        client.romarr_path_mapping = {"remote": remote_path, "local": local_path}
    return client


CLIENT_TYPES = {
    "rqbit": {
        "label": "rqbit",
        "protocol": "torrent",
        # [README]: "By default it listens on http://127.0.0.1:3030".
        "default_port": 3030,
        "fields": _COMMON + [
            FIELD("username", "Username",
                  help="Only if rqbit was started with "
                       "RQBIT_HTTP_BASIC_AUTH_USERPASS=username:password. "
                       "Leave blank otherwise."),
            FIELD("password", "Password", "secret"),
            FIELD("save_path", "Save Path",
                  help="A folder as rqbit sees it. Each release gets its own "
                       "subfolder in here, because rqbit writes a multi-file "
                       "torrent straight into whatever folder it is given. "
                       "Blank uses the folder rqbit was started with."),
        ] + _PATH_MAPPING_FIELDS,
    },
}


def build(cfg: dict, *, data_dir: str = "") -> Rqbit:
    """An rqbit client from a stored configuration row."""
    client = Rqbit(RqbitConfig(
        base_url=base_url_for(cfg),
        username=str(cfg.get("username") or ""),
        password=str(cfg.get("password") or ""),
        save_path=str(cfg.get("save_path") or ""),
        category=str(cfg.get("category") or "")))
    return _stamp(client, cfg, CLIENT_TYPES["rqbit"]["label"])
