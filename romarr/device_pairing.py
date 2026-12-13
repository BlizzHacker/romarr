"""Create and encode address-only companion invitations locally."""
from __future__ import annotations

import re
from urllib.parse import quote, urlsplit

from .vendor.qrcodegen import QrCode

LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"


def invitation(address: str) -> str:
    """Normalize a shareable HTTPS origin and encode it in the companion URI."""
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


def qr_invitation(address: str) -> dict:
    """Return the invitation with its QR matrix and standard quiet zone."""
    link = invitation(address)
    qr = QrCode.encode_text(link, QrCode.Ecc.MEDIUM)
    size = qr.get_size()
    margin = 4
    rows = [
        "".join("1" if qr.get_module(x - margin, y - margin) else "0"
                for x in range(size + 2 * margin))
        for y in range(size + 2 * margin)
    ]
    return {"link": link, "rows": rows}
