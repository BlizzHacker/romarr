#!/usr/bin/env python3
"""Print a ROMarr address-only Android pairing invitation."""
import argparse
import re
from urllib.parse import quote, urlsplit

LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"


def invitation(address):
    if not isinstance(address, str) or len(address) > 275 or any(c.isspace() or ord(c) < 32 or ord(c) == 127
                                                                  for c in address):
        raise ValueError("An HTTPS server origin is required")
    uri = urlsplit(address)
    host, port = uri.hostname or "", uri.port
    # Reject empty query/fragment markers as well as populated ones.
    if (uri.scheme != "https" or not re.fullmatch(rf"(?:{LABEL}\.)+{LABEL}", host)
            or len(host) > 253 or host.endswith(".localhost") or host.startswith("127.")
            or uri.username is not None or uri.password is not None or port == 0
            or uri.path not in ("", "/") or "?" in address or "#" in address
            or uri.netloc.endswith(":")):
        raise ValueError("An HTTPS server origin without credentials, path, query or fragment is required")
    origin = "https://" + host + (f":{port}" if port is not None and port != 443 else "")
    return "romarr://pair?server=" + quote(origin, safe="")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("https_origin")
    args = parser.parse_args()
    try:
        print(invitation(args.https_origin))
    except ValueError:
        parser.error("Enter a shareable HTTPS server origin without credentials, path, query or fragment.")


if __name__ == "__main__":
    main()
