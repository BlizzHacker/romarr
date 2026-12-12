"""Home Assistant: fire an event on Home Assistant's bus for each ROMarr event.

Uses the REST API with a long-lived access token. Every event becomes
``POST /api/events/romarr_<event>`` (``romarr_grab``, ``romarr_import``,
``romarr_bad_dump`` ...) carrying the structured event as its data, so an
automation can trigger on ``romarr_import`` and read
``trigger.event.data.title``. With an entity id set, ROMarr also writes that
entity's state through ``POST /api/states/<entity_id>``: the title as the
state and the whole event as attributes, for a dashboard card.

Home Assistant lets only administrators fire events and set states, so the
token must belong to an administrator account. Neither call talks to a
device; they change what Home Assistant shows and what automations see.
"""

from __future__ import annotations

import dataclasses
import re

from . import Connector
from ._base import as_dict, base_url, fail, ok, quote, reason, request, require, test_message, value

#: Home Assistant refuses a state longer than this (``MAX_LENGTH_STATE_STATE``).
MAX_STATE = 255

#: ``homeassistant.core.VALID_ENTITY_ID``: ``<domain>.<object_id>``, both
#: lowercase slugs without leading, trailing or doubled underscores.
_ENTITY = re.compile(r"^(?!.+__)(?!_)[\da-z_]+(?<!_)\.(?!_)[\da-z_]+(?<!_)\Z")

_LABELS = {"url": "server URL", "token": "long-lived access token"}


def event_type(event: str) -> str:
    """The Home Assistant event type for a ROMarr event: ``romarr_<event>``.

    Dashes become underscores (``bad-dump`` -> ``romarr_bad_dump``), and
    anything that is not a lowercase letter, digit or underscore is dropped.
    """
    slug = re.sub(r"[^a-z0-9_]", "", str(event or "").lower().replace("-", "_"))
    return f"romarr_{slug or 'event'}"


def state_text(title: str) -> str:
    """The title as a state Home Assistant accepts: at most 255 characters."""
    text = " ".join(str(title or "").split())
    return text if len(text) <= MAX_STATE else text[:MAX_STATE - 1] + "…"


def _base(cfg: dict) -> str:
    base = base_url(cfg)
    # People paste the API root (http://ha:8123/api) as often as the server.
    return base[:-4] if base.endswith("/api") else base


def _entity(cfg: dict) -> str:
    return value(cfg, "entity").lower()


def _headers(cfg: dict) -> dict:
    return {"Authorization": f"Bearer {value(cfg, 'token')}"}


def _check(cfg: dict) -> str:
    """Why this configuration cannot be used, or ''."""
    missing = require(cfg, "url", "token")
    if missing:
        return f"Home Assistant needs its {_LABELS[missing]}"
    if not _base(cfg):
        return ("enter Home Assistant's address as an http:// or https:// URL, "
                "e.g. http://homeassistant.local:8123")
    entity = _entity(cfg)
    if entity and not _ENTITY.match(entity):
        return ("the entity must be an entity id like sensor.romarr: lowercase letters, "
                "digits and underscores, one dot between the domain and the name")
    return ""


def _refused(status: int, doing: str) -> bool:
    """Reword a failed request, keeping the HTTP status in the reason."""
    detail = reason()
    if status == 401:
        detail += (". Check the token, and that its user is an administrator: Home Assistant "
                   "lets only administrators fire events and set states")
    elif status == 403:
        detail += (". Home Assistant may have banned ROMarr's address after failed logins "
                   "(ip_bans.yaml), or a reverse proxy is in the way")
    return fail(f"Home Assistant did not {doing}: {detail}", status)


def send(cfg: dict, message) -> bool:
    problem = _check(cfg)
    if problem:
        return fail(problem)
    base, headers, payload = _base(cfg), _headers(cfg), as_dict(message)
    kind = event_type(message.event)
    done, status, _ = request("POST", f"{base}/api/events/{quote(kind)}",
                              payload=payload, headers=headers)
    if not done:
        return _refused(status, f"fire {kind}")
    entity = _entity(cfg)
    if entity:
        state = {"state": state_text(message.title or kind), "attributes": payload}
        done, status, _ = request("POST", f"{base}/api/states/{quote(entity)}",
                                  payload=state, headers=headers)
        if not done:
            return _refused(status, f"update {entity} (the {kind} event was fired)")
    return ok()


def test(cfg: dict) -> tuple[bool, str]:
    """Check the address and token, then fire ``romarr_test``.

    The test fires its own event type rather than ``romarr_grab`` so that
    pressing Test does not run the automations built for real grabs. Firing
    it also proves the token's user may fire events, which ``GET /api/``
    alone does not.
    """
    problem = _check(cfg)
    if problem:
        return False, problem[0].upper() + problem[1:] + "."
    done, status, body = request("GET", f"{_base(cfg)}/api/", headers=_headers(cfg))
    if not done:
        hint = " Check the long-lived access token." if status == 401 else ""
        return False, "Home Assistant did not answer: " + reason() + "." + hint
    if not (isinstance(body, dict) and body.get("message") == "API running."):
        return False, ("That address answered, but not like Home Assistant: /api/ should "
                       "say \"API running.\". Enter the address you open Home Assistant at.")
    message = dataclasses.replace(test_message(), event="test")
    if not send(cfg, message):
        return False, "The API is running, but " + reason()
    entity = _entity(cfg)
    shown = f" and set {entity}" if entity else ""
    return True, (f"Connected. Fired romarr_test{shown}; listen for it under "
                  "Developer tools > Events.")


CONNECTORS = (
    Connector(
        type="homeassistant", label="Home Assistant", category="home-automation",
        summary="Fires a romarr_<event> event in Home Assistant for every grab, import and "
                "failure, so automations can react, and can keep a sensor with the latest one.",
        help="The address you open Home Assistant at, e.g. http://homeassistant.local:8123.",
        fields=("url", "token", "entity"),
        required=("url", "token"),
        field_labels={"url": "Server URL", "token": "Long-Lived Access Token",
                      "entity": "Entity ID"},
        field_help={
            "token": "In Home Assistant open your user profile > Security > Long-lived access "
                     "tokens > Create token. The user must be an administrator, because only "
                     "administrators may fire events.",
            "entity": "Optional, e.g. sensor.romarr. ROMarr sets its state to the latest event's "
                      "title, with the details as attributes. Use an id no integration owns; "
                      "Home Assistant forgets it on restart until the next event.",
        },
        send=send, test=test,
        upstream_url="https://developers.home-assistant.io/docs/api/rest/",
        credit="Home Assistant is an open-source project of the Open Home Foundation.",
    ),
)
