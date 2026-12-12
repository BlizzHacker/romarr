"""InfluxDB: write one point per event, ready for a Grafana panel.

Uses the v2 write API, ``POST /api/v2/write?org=&bucket=&precision=s`` with
``Authorization: Token``, which InfluxDB 2.x, InfluxDB Cloud and InfluxDB 3
(through its v2 compatibility endpoint) all accept. Each event is one line of
line protocol::

    romarr_event,event=grab,platform=Super\\ Nintendo title="Grabbed Chrono Trigger (USA)",count=1i 1765530000

``count`` is always 1, so ``sum(count)`` grouped by ``event`` or ``platform``
is the number of grabs, imports or failures over any window. Tag values are
escaped as line protocol asks (comma, equals sign, space, and backslash so a
trailing one cannot swallow the next delimiter); a tag with no value is left
out, because line protocol does not allow empty tags; newlines become spaces,
because line protocol has no way to carry them.
"""

from __future__ import annotations

import time
import urllib.parse

from . import Connector
from ..notify import Message
from ._base import base_url, fail, reason, request, require, value

MEASUREMENT = "romarr_event"
#: The Test button's point goes here, so event dashboards never count it.
TEST_MEASUREMENT = "romarr_test"
#: Line protocol caps a string field at 64 KB; a title never comes close.
STRING_LIMIT = 4096
_LABELS = {"url": "URL", "token": "API token", "bucket": "bucket"}


def tag_value(text: str) -> str:
    """A tag value escaped for line protocol, on one line ('' if blank)."""
    text = " ".join(str(text or "").split())
    return (text.replace("\\", "\\\\").replace(",", "\\,")
            .replace("=", "\\=").replace(" ", "\\ "))


def string_field(text: str) -> str:
    """A double-quoted string field value with ``"`` and ``\\`` escaped."""
    text = " ".join(str(text or "").split())[:STRING_LIMIT]
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def line(measurement: str, message, stamp: int) -> str:
    """One line of line protocol for `message` at `stamp` (Unix seconds)."""
    tags = [f"{name}={escaped}" for name, escaped in
            (("event", tag_value(message.event)), ("platform", tag_value(message.platform)))
            if escaped]
    series = ",".join([measurement, *tags])
    return f"{series} title={string_field(message.title)},count=1i {int(stamp)}"


def _write_url(base: str, cfg: dict) -> str:
    query = {}
    if value(cfg, "org"):
        query["org"] = value(cfg, "org")
    query["bucket"] = value(cfg, "bucket")
    query["precision"] = "s"
    return f"{base}/api/v2/write?{urllib.parse.urlencode(query)}"


def _headers(cfg: dict) -> dict:
    return {"Authorization": f"Token {value(cfg, 'token')}",
            "Content-Type": "text/plain; charset=utf-8"}


def _write(base: str, cfg: dict, text: str) -> bool:
    delivered, status, _body = request("POST", _write_url(base, cfg), data=text.encode("utf-8"),
                                       headers=_headers(cfg))
    if not delivered and status == 401:
        return fail(f"InfluxDB refused the API token ({reason()})", status)
    return delivered


def send(cfg: dict, message) -> bool:
    missing = require(cfg, "url", "token", "bucket")
    if missing:
        return fail(f"InfluxDB needs its {_LABELS[missing]}")
    base = base_url(cfg)
    if not base:
        return fail("enter the InfluxDB address as an http:// or https:// address")
    return _write(base, cfg, line(MEASUREMENT, message, int(time.time())))


def test(cfg: dict) -> tuple[bool, str]:
    """Check the server answers /ping, then write one point to romarr_test.

    InfluxDB has no read-only way to check that a token may write to a bucket
    (a write-only token cannot list buckets), so the test writes one point to
    its own measurement, which no ``romarr_event`` panel will count.
    """
    missing = require(cfg, "url", "token", "bucket")
    if missing:
        return False, f"Enter the {_LABELS[missing]} first."
    base = base_url(cfg)
    if not base:
        return False, "Enter the InfluxDB address as an http:// or https:// address."
    if not request("GET", f"{base}/ping", headers=_headers(cfg))[0]:
        return False, "InfluxDB did not answer /ping: " + reason()
    probe = Message("test", "ROMarr test notification")
    if not _write(base, cfg, line(TEST_MEASUREMENT, probe, int(time.time()))):
        return False, "InfluxDB is up but refused the test write: " + reason()
    return True, (f"Wrote a test point to the measurement {TEST_MEASUREMENT} in the "
                  f"bucket {value(cfg, 'bucket')}")


CONNECTORS = (
    Connector(
        type="influxdb", label="InfluxDB", category="monitoring",
        summary="Writes one point per event into an InfluxDB bucket, tagged by event and "
                "platform, so Grafana can graph grabs, imports and failures over time.",
        help="Your InfluxDB address, e.g. http://influxdb.local:8086. InfluxDB Cloud: "
             "your region's URL, e.g. https://us-east-1-1.aws.cloud2.influxdata.com.",
        fields=("url", "token", "org", "bucket"),
        required=("url", "token", "bucket"),
        field_labels={"url": "InfluxDB URL", "token": "API Token", "org": "Organization",
                      "bucket": "Bucket"},
        field_help={
            "token": "A token that may write to the bucket. InfluxDB UI: Load Data > API "
                     "Tokens > Generate > Read/Write Token, with the bucket ticked under Write.",
            "org": "Your organization's name or ID. InfluxDB UI: the Account menu on the "
                   "left > Switch Organizations lists it. Needed for InfluxDB 2 and Cloud; "
                   "InfluxDB 3 ignores it.",
            "bucket": "The bucket to write into (Load Data > Buckets). For InfluxDB 3, "
                      "the database name.",
        },
        send=send, test=test,
        upstream_url="https://docs.influxdata.com/influxdb/v2/api/write/",
        credit="InfluxDB is a time series database by InfluxData.",
    ),
)
