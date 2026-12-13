"""Grafana Loki: push each event as a log line.

POSTs Loki's JSON push format to ``/loki/api/v1/push``: one stream labelled
``app="romarr"`` and ``event="<event>"``, one line per event, stamped with a
nanosecond Unix time as a string. The line itself is a small JSON object
(level, title, body, reasons, platform, url), so LogQL's ``| json`` turns it
back into fields and Grafana colours it by level, while the label set stays
small, as Loki asks.

Works with a plain Loki, a multi-tenant one (``X-Scope-OrgID``), one behind a
proxy that wants a bearer token, and Grafana Cloud (basic auth with the
stack's numeric user and an access-policy token as the password).
"""

from __future__ import annotations

import base64
import json
import re
import time
import urllib.parse

from . import Connector
from .. import notify
from ..notify import Message
from ._base import base_url, fail, reason, request, require, secure_endpoint, value

PUSH_PATH = "/loki/api/v1/push"
#: Every stream ROMarr writes carries this label.
APP_LABEL = "romarr"
#: Log level per event, read by Grafana's log views; the rest are "info".
LEVELS = {notify.ON_FAILURE: "error", notify.ON_BAD_DUMP: "warning"}
#: Loki answers a push it is told to block (``block_ingestion_until``) with
#: this 2xx code, so a 2xx alone does not prove the line was stored.
BLOCKED = 260
#: Tenant ids: up to 150 of these characters, never "." or "..".
_TENANT = re.compile(r"[A-Za-z0-9!_.*'()-]{1,150}")
TEST = Message("test", "ROMarr test notification",
               body="If you can read this, the connection works.")


def push_url(cfg: dict) -> str:
    """The push endpoint: the address as given if it is one, else address + path."""
    base = base_url(cfg)
    if not base:
        return ""
    return base if urllib.parse.urlsplit(base).path.endswith(PUSH_PATH) else base + PUSH_PATH


def _headers(cfg: dict) -> tuple[dict, str]:
    """Auth and tenant headers, or ``({}, why the settings do not fit)``."""
    user, password, token = value(cfg, "user"), value(cfg, "password"), value(cfg, "token")
    tenant = value(cfg, "tenant")
    headers = {}
    if (user or password) and token:
        return {}, "fill in either the user and password or the token, not both"
    if user or password:
        if not (user and password):
            return {}, "basic auth needs both the user and the password"
        if ":" in user:
            return {}, "the user may not contain a colon"
        pair = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {pair}"
    elif token:
        headers["Authorization"] = f"Bearer {token}"
    if tenant:
        if not _TENANT.fullmatch(tenant) or tenant in (".", ".."):
            return {}, ("the tenant id may use letters, digits and ! - _ . * ' ( ) only, "
                        "up to 150 characters")
        headers["X-Scope-OrgID"] = tenant
    return headers, ""


def log_line(message) -> str:
    """The event as a one-line JSON object; empty values are left out."""
    record = {"level": LEVELS.get(message.event, "info"), "title": message.title,
              "body": message.body, "reasons": "; ".join(message.reasons),
              "platform": message.platform, "url": message.url}
    return json.dumps({k: v for k, v in record.items() if v}, ensure_ascii=False)


def payload(message, stamp_ns: int | None = None) -> dict:
    """Loki's push body: one stream, one value of ``[ns timestamp, line]``."""
    stamp = time.time_ns() if stamp_ns is None else stamp_ns
    return {"streams": [{
        "stream": {"app": APP_LABEL, "event": message.event or "event"},
        "values": [[str(stamp), log_line(message)]],
    }]}


def send(cfg: dict, message) -> bool:
    if require(cfg, "url"):
        return fail("Loki needs its address, e.g. http://loki:3100")
    url = push_url(cfg)
    if not url:
        return fail("enter Loki's address as an http:// or https:// address")
    headers, problem = _headers(cfg)
    if problem:
        return fail(problem)
    authenticated = "Authorization" in headers
    if authenticated and not secure_endpoint(urllib.parse.urlsplit(url)):
        return fail("use HTTPS when sending Loki credentials")
    delivered, status, _body = request("POST", url, payload=payload(message), headers=headers,
                                        follow_redirects=False, include_error_detail=not authenticated)
    if not delivered:
        if status == 401 and not value(cfg, "tenant") and "org id" in reason().lower():
            return fail("this Loki is multi-tenant: enter the tenant id "
                        f"({reason()})", status)
        return False
    if status == BLOCKED:
        return fail("Loki is blocking ingestion for this tenant (HTTP 260); see "
                    "block_ingestion_until in its limits", status)
    return True


def test(cfg: dict) -> tuple[bool, str]:
    """Push one line labelled ``event="test"``, so no grab count includes it."""
    if require(cfg, "url"):
        return False, "Enter the Loki URL first."
    if not send(cfg, TEST):
        return False, "Not delivered: " + reason()
    return True, 'Loki took a test line; find it with {app="romarr", event="test"}'


CONNECTORS = (
    Connector(
        type="loki", label="Grafana Loki", category="monitoring",
        summary="Pushes each event to Grafana Loki as a JSON log line labelled "
                "app=\"romarr\" and the event name, ready for Grafana.",
        help="Your Loki address, e.g. http://loki:3100, or the full push URL. Grafana "
             "Cloud: use the URL and numeric user from your stack's Loki details page, "
             "with an access policy token scoped to logs:write as the password.",
        fields=("url", "user", "password", "token", "tenant"),
        required=("url",),
        field_labels={"url": "Loki URL", "user": "User", "password": "Password",
                      "token": "Bearer Token", "tenant": "Tenant ID"},
        field_help={
            "user": "Optional, for basic auth. Grafana Cloud: the numeric User on your "
                    "stack's Loki details page.",
            "password": "Optional. The password for the Loki user above.",
            "token": "Optional. A bearer token for a Loki behind a proxy that asks for one. "
                     "Use either this or the user and password.",
            "tenant": "Optional. The tenant id sent as X-Scope-OrgID, for a multi-tenant "
                      "Loki. Leave empty for a single-tenant Loki and for Grafana Cloud.",
        },
        send=send, test=test,
        upstream_url="https://grafana.com/docs/loki/latest/reference/loki-http-api/",
        credit="Grafana Loki is an open-source log aggregation system by Grafana Labs.",
    ),
)
