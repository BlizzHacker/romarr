"""Facts the packaging files must repeat, read from where they are published.

Everything here only reads: checksums of the tagged source archive, the
multi-arch image digest on ghcr.io, the release's own SHA256SUMS.txt, and the
file list inside the release ZIP (read with HTTP range requests, so a 440 MB
archive costs a few kilobytes).
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import urllib.request
import zipfile

from rel_versions import ReleaseError

REPO = "BlizzHacker/romarr"
IMAGE = "blizzhacker/romarr"
_TIMEOUT = 60
_SUM_LINE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")
ACCEPT_INDEX = ",".join([
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
])


def open_url(url: str, headers: dict | None = None, method: str = "GET"):
    """Open an https (or, in rehearsals, http) URL with a bounded timeout."""
    request = urllib.request.Request(url, headers={"User-Agent": "romarr-release-pipeline", **(headers or {})},
                                     method=method)
    return urllib.request.urlopen(request, timeout=_TIMEOUT)  # nosec B310: https URLs only, built below


def parse_sums(text: str) -> dict[str, str]:
    """Map file name to lowercase SHA-256 from a sha256sum-style listing."""
    sums = {}
    for line in text.splitlines():
        if match := _SUM_LINE.match(line):
            sums[match.group(2)] = match.group(1).lower()
    return sums


def required_sum(sums: dict[str, str], name: str) -> str:
    """The checksum of one release asset, or a ReleaseError naming what is missing."""
    if name not in sums:
        raise ReleaseError(f"SHA256SUMS.txt does not list {name} (it lists: {', '.join(sorted(sums)) or 'nothing'}).")
    return sums[name]


def source_archive_url(version: str) -> str:
    """The tag's source tarball, the file every packager downloads."""
    return f"https://github.com/{REPO}/archive/refs/tags/v{version}.tar.gz"


def hash_stream(stream, chunk: int = 1 << 20) -> dict[str, str]:
    """SHA-256, SHA-1 and MD5 of a stream. Synology's digests file wants all three."""
    sha256 = hashlib.sha256()
    sha1 = hashlib.sha1(usedforsecurity=False)
    md5 = hashlib.md5(usedforsecurity=False)
    while block := stream.read(chunk):
        sha256.update(block)
        sha1.update(block)
        md5.update(block)
    return {"sha256": sha256.hexdigest(), "sha1": sha1.hexdigest(), "md5": md5.hexdigest()}


def source_hashes(version: str) -> dict[str, str]:
    """Checksums of the tag's source tarball, as GitHub serves it right now."""
    with open_url(source_archive_url(version)) as response:
        return hash_stream(response)


def image_digest(version: str) -> str:
    """The multi-arch index digest of ghcr.io/blizzhacker/romarr:<version>."""
    with open_url(f"https://ghcr.io/token?scope=repository:{IMAGE}:pull") as response:
        token = json.load(response)["token"]
    headers = {"Authorization": f"Bearer {token}", "Accept": ACCEPT_INDEX}
    try:
        with open_url(f"https://ghcr.io/v2/{IMAGE}/manifests/{version}", headers, "HEAD") as response:
            digest = response.headers.get("Docker-Content-Digest", "")
    except OSError as error:
        raise ReleaseError(f"ghcr.io/{IMAGE}:{version} is not published yet ({error}).") from error
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ReleaseError(f"ghcr.io answered without an image digest for {version}.")
    return digest


class RangeFile(io.RawIOBase):
    """A read-only seekable view of a URL, fetched with HTTP range requests."""

    def __init__(self, url: str):
        self.url = url
        with open_url(url, method="HEAD") as head:
            self.size = int(head.headers["Content-Length"])
        self.pos = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self.pos, io.SEEK_END: self.size}[whence]
        self.pos = max(0, base + offset)
        return self.pos

    def readinto(self, buffer) -> int:
        want = min(len(buffer), self.size - self.pos)
        if want <= 0:
            return 0
        with open_url(self.url, {"Range": f"bytes={self.pos}-{self.pos + want - 1}"}) as response:
            data = response.read()
        buffer[: len(data)] = data
        self.pos += len(data)
        return len(data)


def zip_members(url: str) -> list[str]:
    """File names inside the ZIP at ``url``, without downloading the archive."""
    with zipfile.ZipFile(io.BufferedReader(RangeFile(url), 1 << 16)) as archive:
        return archive.namelist()


def release_download_url(version: str, name: str) -> str:
    """Where a release asset is served from."""
    return f"https://github.com/{REPO}/releases/download/v{version}/{name}"
