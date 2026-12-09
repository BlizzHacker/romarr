"""Prove the Google Play service account can still publish ORG_PACKAGE. Publishes nothing.

Opens a Play edit, reads the release track, and deletes the edit. Reads
PLAY_SERVICE_ACCOUNT_JSON, PLAY_PACKAGE and PLAY_TRACK. Standard library plus
the openssl binary, so it runs on any runner without installing anything.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/androidpublisher"


def b64(data: bytes) -> bytes:
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def assertion(account: dict, now: int) -> str:
    header = b64(json.dumps({"alg": "RS256", "typ": "JWT", "kid": account["private_key_id"]}).encode())
    claims = b64(json.dumps({"iss": account["client_email"], "scope": SCOPE, "aud": TOKEN_URL,
                             "iat": now, "exp": now + 600}).encode())
    payload = header + b"." + claims
    with tempfile.TemporaryDirectory() as tmp:
        key = Path(tmp) / "key.pem"
        fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as out:
            out.write(account["private_key"])
        signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(key)], input=payload,
                                   check=True, capture_output=True).stdout
    return (payload + b"." + b64(signature)).decode()


def main() -> int:
    account = json.loads(os.environ["PLAY_SERVICE_ACCOUNT_JSON"])
    package = os.environ.get("PLAY_PACKAGE") or "org.romarr.android"
    track = os.environ.get("PLAY_TRACK") or "alpha"
    form = urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                      "assertion": assertion(account, int(time.time()))}).encode()
    try:
        with urlopen(Request(TOKEN_URL, data=form), timeout=30) as response:
            token = json.load(response)["access_token"]
    except HTTPError as error:
        print(f"::error::Google rejected the service account key: {error.code} {error.read()[:300]!r}")
        return 1
    base = f"https://androidpublisher.googleapis.com/androidpublisher/v3/applications/{package}/edits"
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}

    def call(path: str = "", method: str = "GET", body: bytes | None = None) -> dict:
        with urlopen(Request(base + path, data=body, headers=headers, method=method), timeout=30) as response:
            data = response.read()
            return json.loads(data) if data else {}

    edit = ""
    try:
        edit = "/" + call(method="POST", body=b"{}")["id"]
        releases = call(f"{edit}/tracks/{track}").get("releases", [])
        codes = sorted({int(c) for r in releases for c in r.get("versionCodes", [])})
    except HTTPError as error:
        detail = json.loads(error.read() or b"{}").get("error", {})
        print(f"::error::Play API refused {account.get('client_email')}: {error.code} "
              f"{detail.get('status')} {detail.get('message')}")
        return 1
    finally:
        if edit:
            try:
                call(edit, method="DELETE")
            except HTTPError:
                pass
    print(f"PASS: {account['client_email']} can edit {package}; track {track} holds versionCodes {codes}.")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as out:
            out.write(f"- **Google Play**: service account can edit `{package}`; `{track}` holds {codes}.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
