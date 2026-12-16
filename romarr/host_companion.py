"""Fail-closed first-party companion discovery prototype; deliberately not routed."""
from dataclasses import dataclass
import hashlib
import hmac
import re


class CompanionUnavailable(ValueError):
    """The local host cannot register this reviewed companion."""


# Reviewed package-artifact pin(s), compiled into ROMarr on coordinated release.
# No production digest or parser/registry release has passed release review yet.
# Catalog entries, HTTP/browser requests, environment and settings cannot amend this.
_REVIEWED_PACKAGE_DIGESTS: frozenset[str] = frozenset()


@dataclass(frozen=True)
class CompanionOffer:
    adapter_id: str
    status: str
    action: str | None


def _reviewed(blob: bytes, pins: frozenset[str]) -> str:
    if type(blob) is not bytes or not 0 < len(blob) <= 1024:
        raise CompanionUnavailable("Invalid companion descriptor size")
    digest = hashlib.sha256(blob).hexdigest()
    if not any(re.fullmatch(r"[0-9a-f]{64}", approved) and hmac.compare_digest(digest, approved)
               for approved in pins):
        raise CompanionUnavailable("Companion is not approved by this ROMarr build")
    return digest


def _register_reviewed(blob: bytes, *, pins: frozenset[str], opted_in: bool) -> CompanionOffer:
    """Private/internal fixture seam; not an authority to launch or run code."""
    _reviewed(blob, pins)  # before parsing/loading anything
    try:
        from rom_hub.host_companion import parse_host_companion
        companion = parse_host_companion(blob)
    except (ImportError, ValueError) as error:
        raise CompanionUnavailable("A supported ROM Hub descriptor validator is required") from error
    if not companion.compatible_with(client_id="romarr", client_contract=1):
        raise CompanionUnavailable("ROMarr companion contract is not supported")
    if companion.adapter.value != "romm-on-demand":
        raise CompanionUnavailable("Native adapter not reviewed")
    # Registration only unlocks the reviewed capability affordance. Native host
    # readiness and a per-action launch grant remain mandatory, not implied here.
    if opted_in is not True:
        return CompanionOffer("romm-on-demand", "available", None)
    return CompanionOffer("romm-on-demand", "registered", "open-romm-on-demand-setup")


def discover_shipped_companion(blob: bytes, *, opted_in: bool = False) -> CompanionOffer:
    """Inert discovery. No production pins yet, so this always fails closed."""
    return _register_reviewed(blob, pins=_REVIEWED_PACKAGE_DIGESTS, opted_in=opted_in)
