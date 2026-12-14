#!/usr/bin/env python3
"""Build, upload, and publish ROMarr ChromeOS/Chrome app to the Chrome Web Store.

Uses only Python's standard library (zero third-party runtime dependencies) and the
official Chrome Web Store Publish API v1.1.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXT_DIR = ROOT / "desktop" / "chrome-companion"
DEFAULT_ITEM_ID = "njocldebnlelmbaolckbcagpjmlmeemg"
TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_BASE = "https://www.googleapis.com/upload/chromewebstore/v1.1/items"
PUBLISH_BASE = "https://www.googleapis.com/chromewebstore/v1.1/items"
_VERSION_RE = re.compile(r"^\d+(?:\.\d+){0,3}$")


def normalize_cws_version(raw: str) -> str:
    """Turn a git tag like 'v1.30.0' into a Chrome Web Store 1-4 part numeric version."""
    cleaned = (raw or "").strip().lstrip("vV")
    cleaned = cleaned.split("-", 1)[0]
    if not _VERSION_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid Chrome Web Store version: {raw!r}")
    return cleaned


def build_zip(version: str | None, output: Path) -> Path:
    manifest_path = EXT_DIR / "manifest.json"
    original = manifest_path.read_text(encoding="utf-8")
    try:
        if version:
            parsed = json.loads(original)
            parsed["version"] = normalize_cws_version(version)
            manifest_path.write_text(json.dumps(parsed, indent=2) + "\n", encoding="utf-8")
        sys.path.insert(0, str(EXT_DIR))
        import package as cws_package  # type: ignore[import-not-found]
        return cws_package.package(output)
    finally:
        if version:
            manifest_path.write_text(original, encoding="utf-8")


def fetch_access_token(client_id: str, client_secret: str, refresh_token: str,
                       urlopen=urllib.request.urlopen) -> str:
    body = urllib.parse.urlencode({
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }).encode("utf-8")
    req = urllib.request.Request(
        TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    token = str(data.get("access_token") or "").strip()
    if not token:
        raise RuntimeError(f"Google OAuth token response missing access_token: {data}")
    return token


def upload_package(item_id: str, zip_path: Path, access_token: str,
                   urlopen=urllib.request.urlopen) -> dict:
    req = urllib.request.Request(
        f"{UPLOAD_BASE}/{urllib.parse.quote(item_id, safe='')}",
        data=zip_path.read_bytes(),
        headers={
            "Authorization": f"Bearer {access_token}",
            "x-goog-api-version": "2",
            "Content-Type": "application/zip",
        },
        method="PUT",
    )
    with urlopen(req, timeout=120) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    if result.get("uploadState") == "FAILURE":
        raise RuntimeError(f"Chrome Web Store upload failed: {result.get('itemError')}")
    return result


def publish_item(item_id: str, access_token: str, target: str = "default",
                 urlopen=urllib.request.urlopen) -> dict:
    req = urllib.request.Request(
        f"{PUBLISH_BASE}/{urllib.parse.quote(item_id, safe='')}/publish?publishTarget={urllib.parse.quote(target, safe='')}",
        data=b"",
        headers={
            "Authorization": f"Bearer {access_token}",
            "x-goog-api-version": "2",
            "Content-Length": "0",
        },
        method="POST",
    )
    with urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Publish ROMarr to the Chrome Web Store.")
    parser.add_argument("--version", default="", help="Override manifest version (e.g. 1.30.0)")
    parser.add_argument("--output", default=str(EXT_DIR / "romarr-chromeos-app.zip"))
    parser.add_argument("--item-id", default=os.environ.get("CWS_ITEM_ID", DEFAULT_ITEM_ID))
    parser.add_argument("--target", default="default", choices=("default", "trustedTesters"))
    parser.add_argument("--dry-run", action="store_true", help="Build ZIP only without uploading")
    args = parser.parse_args(argv)

    zip_path = build_zip(args.version or None, Path(args.output))
    print(f"Built {zip_path} ({zip_path.stat().st_size} bytes)")
    if args.dry_run:
        return 0

    client_id = os.environ.get("CWS_CLIENT_ID", "").strip()
    client_secret = os.environ.get("CWS_CLIENT_SECRET", "").strip()
    refresh_token = os.environ.get("CWS_REFRESH_TOKEN", "").strip()
    if not (client_id and client_secret and refresh_token):
        print("::notice::Chrome Web Store API secrets (CWS_CLIENT_ID, CWS_CLIENT_SECRET, CWS_REFRESH_TOKEN) not set; skipping upload.")
        return 0

    token = fetch_access_token(client_id, client_secret, refresh_token)
    up = upload_package(args.item_id, zip_path, token)
    print(f"Uploaded item {args.item_id}: uploadState={up.get('uploadState')}")
    pub = publish_item(args.item_id, token, target=args.target)
    print(f"Published item {args.item_id}: status={pub.get('status')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
