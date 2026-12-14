#!/usr/bin/env python3
"""Build, upload, and publish ROMarr ChromeOS/Chrome app to the Chrome Web Store.

Uses only Python's standard library (zero third-party runtime dependencies) and the
official Chrome Web Store Publish API v2.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXT_DIR = ROOT / "desktop" / "chrome-companion"
DEFAULT_PUBLISHER_ID = "34d04b9d-d834-47c6-8143-ffbb734563d6"
DEFAULT_ITEM_ID = "njocldebnlelmbaolckbcagpjmlmeemg"
TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_BASE = "https://chromewebstore.googleapis.com/upload/v2"
API_BASE = "https://chromewebstore.googleapis.com/v2"
_VERSION_RE = re.compile(r"^\d+(?:\.\d+){0,3}$")
_UPLOAD_SUCCESS_STATES = {"SUCCEEDED", "SUCCESS"}
_UPLOAD_PENDING_STATES = {"IN_PROGRESS", "UPLOAD_STATE_UNSPECIFIED", ""}
_PUBLISH_SUCCESS_STATES = {"PUBLISHED", "PENDING_REVIEW", "STAGED", "PUBLISHED_TO_TESTERS"}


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


def _item_resource(publisher_id: str, item_id: str) -> str:
    pub = urllib.parse.quote(publisher_id, safe="")
    item = urllib.parse.quote(item_id, safe="")
    return f"publishers/{pub}/items/{item}"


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


def fetch_item_status(publisher_id: str, item_id: str, access_token: str,
                      urlopen=urllib.request.urlopen) -> dict:
    url = f"{API_BASE}/{_item_resource(publisher_id, item_id)}:fetchStatus"
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {access_token}"},
        method="GET",
    )
    with urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def upload_package(publisher_id: str, item_id: str, zip_path: Path, access_token: str,
                   *, timeout_seconds: float = 300.0, poll_interval: float = 5.0,
                   urlopen=urllib.request.urlopen, sleep=time.sleep,
                   monotonic=time.monotonic) -> dict:
    url = f"{UPLOAD_BASE}/{_item_resource(publisher_id, item_id)}:upload"
    req = urllib.request.Request(
        url,
        data=zip_path.read_bytes(),
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/zip",
        },
        method="POST",
    )
    with urlopen(req, timeout=120) as resp:
        result = json.loads(resp.read().decode("utf-8"))

    state = str(result.get("uploadState") or "").upper()
    if state in _UPLOAD_SUCCESS_STATES:
        return result
    if state not in _UPLOAD_PENDING_STATES:
        raise RuntimeError(f"Chrome Web Store upload failed ({state}): {result}")

    deadline = monotonic() + timeout_seconds
    while True:
        if monotonic() >= deadline:
            raise RuntimeError(f"Chrome Web Store upload timed out while IN_PROGRESS: {result}")
        sleep(poll_interval)
        status = fetch_item_status(publisher_id, item_id, access_token, urlopen=urlopen)
        async_state = str(status.get("lastAsyncUploadState") or status.get("uploadState") or "").upper()
        if async_state in _UPLOAD_SUCCESS_STATES:
            return {"uploadState": async_state, "status": status}
        if async_state not in _UPLOAD_PENDING_STATES:
            raise RuntimeError(f"Chrome Web Store async upload failed ({async_state}): {status}")


def publish_item(publisher_id: str, item_id: str, access_token: str,
                 publish_type: str = "DEFAULT_PUBLISH",
                 urlopen=urllib.request.urlopen) -> dict:
    url = f"{API_BASE}/{_item_resource(publisher_id, item_id)}:publish"
    payload = json.dumps({"publishType": publish_type}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urlopen(req, timeout=60) as resp:
        result = json.loads(resp.read().decode("utf-8"))

    state = str(result.get("state") or "").upper()
    if state not in _PUBLISH_SUCCESS_STATES:
        detail = result.get("statusDetail") or result.get("error") or result
        raise RuntimeError(f"Chrome Web Store publish rejected (state={state!r}): {detail}")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Publish ROMarr to the Chrome Web Store (API v2).")
    parser.add_argument("--version", default="", help="Override manifest version (e.g. 1.30.0)")
    parser.add_argument("--output", default=str(EXT_DIR / "romarr-chromeos-app.zip"))
    parser.add_argument("--publisher-id", default=os.environ.get("CWS_PUBLISHER_ID", DEFAULT_PUBLISHER_ID))
    parser.add_argument("--item-id", default=os.environ.get("CWS_ITEM_ID", DEFAULT_ITEM_ID))
    parser.add_argument("--publish-type", default="DEFAULT_PUBLISH", choices=("DEFAULT_PUBLISH", "STAGED_PUBLISH"))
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
    up = upload_package(args.publisher_id, args.item_id, zip_path, token)
    print(f"Uploaded item {args.item_id}: uploadState={up.get('uploadState')}")
    pub = publish_item(args.publisher_id, args.item_id, token, publish_type=args.publish_type)
    print(f"Published item {args.item_id}: state={pub.get('state')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
