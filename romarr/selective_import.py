"""Resolve an owned collection member without walking or guessing the payload."""
import errno
from pathlib import Path, PurePosixPath
from .library import map_remote_path


def remote_member_path(save_path: str, selected_file: dict | None) -> str:
    """Return the remote member path using `save_path`'s separator, or `save_path`."""
    raw_save = str(save_path or "")
    if not raw_save or not isinstance(selected_file, dict):
        return raw_save
    wanted = str(selected_file.get("path") or "").replace("\\", "/")
    parts = PurePosixPath(wanted)
    if (not wanted or parts.is_absolute() or ".." in parts.parts
            or ":" in wanted or "\x00" in wanted):
        return raw_save
    if not raw_save.startswith("/") and "\\" in raw_save:
        return raw_save.rstrip("/\\") + "\\" + "\\".join(parts.parts)
    return raw_save.rstrip("/") + "/" + "/".join(parts.parts)


def _longest_mapping(raw_path: str, mappings) -> tuple[str, Path] | None:
    """Return `(remote_prefix, local_root)` of the longest mapping matching `raw_path`."""
    text = str(raw_path)
    best = None
    for entry in mappings or []:
        remote = str(entry.get("remote", "")).rstrip("/\\")
        local = str(entry.get("local", "")).rstrip("/\\")
        if not remote or not local:
            continue
        if text == remote or text.startswith(remote + "/") or text.startswith(remote + "\\"):
            if best is None or len(remote) > len(best[0]):
                best = (remote, Path(local))
    return best


def selected_import_path(queue, torrent, client, mappings=None) -> Path:
    identity = queue.selected_file
    if not identity:
        raise ValueError("selection identity is missing; reselect this release")
    wanted = str(identity.get("path") or "").replace("\\", "/")
    parts = PurePosixPath(wanted)
    if (not wanted or parts.is_absolute() or ".." in parts.parts
            or ":" in wanted or "\x00" in wanted):
        raise ValueError("unsafe selected member path")
    torrent_hash = str(torrent.get("hash") or "")
    if not torrent_hash or torrent_hash.lower() != str(identity.get("hash") or "").lower():
        raise ValueError("torrent identity changed")
    if (queue.download_client
            and queue.download_client != getattr(client, "romarr_id", "")):
        raise ValueError("download client identity changed")
    if not callable(getattr(client, "torrent_files", None)):
        raise ValueError("download client cannot verify selected file metadata")
    rows = client.torrent_files(torrent_hash)
    matches = [row for row in rows if row.get("index") == identity.get("index")]
    if len(matches) != 1:
        raise ValueError("missing or ambiguous selected file index")
    if sum(str(row.get("name") or "").replace("\\", "/") == wanted
           for row in rows) != 1:
        raise ValueError("ambiguous selected file path")
    member = matches[0]
    if (str(member.get("name") or "").replace("\\", "/") != wanted
            or member.get("size") != identity.get("size")):
        raise ValueError("selected file identity changed")
    if float(member.get("progress") or 0) != 1 or int(member.get("priority") or 0) <= 0:
        raise ValueError("selected file is incomplete or deselected")
    if not torrent.get("save_path"):
        raise ValueError("download save root is missing")
    raw_save = str(torrent["save_path"])
    joined_remote = remote_member_path(raw_save, identity)
    save_match = _longest_mapping(raw_save, mappings)
    full_match = _longest_mapping(joined_remote, mappings)
    # Prefer the longest matching remote prefix across save_path and the full
    # member path so a more specific subfolder mapping (e.g. /data/Collection ->
    # /downloads) always wins over a broader prefix or an unrelated local /data.
    if full_match is not None and (save_match is None or len(full_match[0]) > len(save_match[0])):
        was_mapped = True
        remote_label, candidate_root = full_match
        candidate_path = Path(map_remote_path(joined_remote, mappings))
    else:
        was_mapped = save_match is not None
        remote_label = raw_save
        candidate_root = Path(map_remote_path(raw_save, mappings))
        candidate_path = candidate_root.joinpath(*parts.parts)
    try:
        root = candidate_root.resolve(strict=True)
    except FileNotFoundError as err:
        if was_mapped:
            msg = (
                f"download root '{candidate_root}' does not exist inside ROMarr "
                f"(mapped from client path '{remote_label}'). Check your container volume mount "
                f"and Local Path on this download client"
            )
        else:
            msg = (
                f"download root '{candidate_root}' does not exist inside ROMarr "
                f"(client reported '{raw_save}'; no Remote Path Mapping matched). "
                f"Mount the download client's shared folder into ROMarr and set Remote Path = "
                f"'{raw_save}' and Local Path = <ROMarr mount> on this download client"
            )
        raise FileNotFoundError(errno.ENOENT, msg, str(candidate_root)) from err
    try:
        path = candidate_path.resolve(strict=True)
    except FileNotFoundError as err:
        try:
            is_empty = root.is_dir() and not any(root.iterdir())
        except OSError:
            is_empty = False
        empty_note = " and is empty" if is_empty else ""
        msg = (
            f"selected file not found at '{candidate_path}' (save root '{root}' exists"
            f"{empty_note}, client path '{remote_label}'). Confirm '{root}' in ROMarr is "
            f"mounted to the exact same shared folder as '{remote_label}' on the download client host"
        )
        raise FileNotFoundError(errno.ENOENT, msg, str(candidate_path)) from err
    if not path.is_relative_to(root) or path == root:
        raise ValueError("selected file escapes download save root")
    size = identity.get("size")
    if not isinstance(size, int) or size <= 0:
        raise ValueError("selected file size is missing or invalid")
    if not path.is_file() or path.stat().st_size != size:
        raise ValueError("selected file is absent or has an unexpected size")
    return path
