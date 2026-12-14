#!/usr/bin/env python3
"""Upload and submit ROMarr MV3 package to Microsoft Edge Add-ons (Publish API v1.1).

Uses only Python's standard library (zero third-party runtime dependencies).
"""
from __future__ import annotations

import argparse
import json
import os
import urllib.parse
import urllib.request
from pathlib import Path

EDGE_API_BASE = "https://api.addons.microsoftedge.microsoft.com/v1/products"


def upload_draft(product_id: str, client_id: str, api_key: str, zip_path: Path,
                 urlopen=urllib.request.urlopen) -> str:
    req = urllib.request.Request(
        f"{EDGE_API_BASE}/{urllib.parse.quote(product_id, safe='')}/submissions/draft/package",
        data=zip_path.read_bytes(),
        headers={
            "Authorization": f"ApiKey {api_key}",
            "X-ClientID": client_id,
            "Content-Type": "application/zip",
        },
        method="POST",
    )
    with urlopen(req, timeout=120) as resp:
        return resp.headers.get("Location", "")


def publish_submission(product_id: str, client_id: str, api_key: str, notes: str = "",
                       urlopen=urllib.request.urlopen) -> str:
    payload = json.dumps({"notes": notes or "Automated release submission from ROMarr CI."}).encode("utf-8")
    req = urllib.request.Request(
        f"{EDGE_API_BASE}/{urllib.parse.quote(product_id, safe='')}/submissions",
        data=payload,
        headers={
            "Authorization": f"ApiKey {api_key}",
            "X-ClientID": client_id,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urlopen(req, timeout=60) as resp:
        return resp.headers.get("Location", "")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Publish ROMarr to Microsoft Edge Add-ons.")
    parser.add_argument("--zip", required=True, help="Path to MV3 extension ZIP")
    parser.add_argument("--notes", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    zip_path = Path(args.zip)
    if not zip_path.is_file():
        raise FileNotFoundError(f"Extension ZIP not found: {zip_path}")
    if args.dry_run:
        print(f"Dry run OK for Edge Add-ons package {zip_path}")
        return 0

    product_id = os.environ.get("EDGE_PRODUCT_ID", "").strip()
    client_id = os.environ.get("EDGE_CLIENT_ID", "").strip()
    api_key = os.environ.get("EDGE_API_KEY", "").strip()
    if not (product_id and client_id and api_key):
        print("::notice::Edge Add-ons secrets (EDGE_PRODUCT_ID, EDGE_CLIENT_ID, EDGE_API_KEY) not set; skipping upload.")
        return 0

    op_upload = upload_draft(product_id, client_id, api_key, zip_path)
    print(f"Uploaded Edge Add-ons draft: {op_upload}")
    op_pub = publish_submission(product_id, client_id, api_key, notes=args.notes)
    print(f"Submitted Edge Add-ons release: {op_pub}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
