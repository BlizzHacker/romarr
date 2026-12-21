"""Fail-closed first-party companion discovery and fixed host registration."""
from dataclasses import dataclass
import hashlib
import hmac
import re
from pathlib import Path
from threading import Lock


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


class CompanionRegistry:
    """Host-internal persistence. The production caller supplies trusted principal role.

    The local administrative HTTP handler calls this component; it never executes an adapter.
    """

    def __init__(self, data_dir):
        from pathlib import Path
        from threading import Lock

        self._state = Path(data_dir) / "romarr-reviewed-host-companion-v1.json"
        self._lock = Lock()

    def _pins(self):
        return _REVIEWED_PACKAGE_DIGESTS

    def _read(self, digest):
        import json

        try:
            with self._state.open("rb") as source:
                data = source.read(513)
            if len(data) > 512:
                raise ValueError("Oversized state")
            record = json.loads(data)
        except FileNotFoundError:
            return "available"
        except (OSError, ValueError) as error:
            raise CompanionUnavailable("Unreadable companion state") from error
        if (type(record) is not dict or set(record) != {"adapter", "digest", "status"}
                or record["adapter"] != "romm-on-demand"
                or record["status"] not in ("installed", "enabled")):
            raise CompanionUnavailable("Invalid persisted companion state")
        if record["digest"] != digest:
            return "available"     # a new package requires renewed review and consent
        return record["status"]

    def _write(self, digest, status):
        import json
        import os
        import tempfile

        fd, path = tempfile.mkstemp(prefix=".romarr-companion-", dir=self._state.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"adapter": "romm-on-demand", "digest": digest, "status": status}, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(path, self._state)
        finally:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass

    def admin_action(self, *, role: str, artifact: bytes, action: str = "discover") -> CompanionOffer:
        """Return only descriptor status and a fixed setup affordance after enable.

        The handler authenticates the supplied role. Never bind it to request data.
        The packaged artifact must come from independently verified local provenance.
        """
        if role != "admin":
            raise PermissionError("Administrator required")
        if action not in ("discover", "install", "enable", "disable"):
            raise CompanionUnavailable("Unsupported companion action")
        digest = _reviewed(artifact, self._pins())
        _register_reviewed(artifact, pins=self._pins(), opted_in=False)
        with self._lock:
            status = self._read(digest)
            if action == "install" and status == "available":
                self._write(digest, "installed")
                status = "installed"
            if action == "enable":
                if status == "available":
                    raise CompanionUnavailable("Install the reviewed companion first")
                if status == "installed":
                    self._write(digest, "enabled")
                    status = "enabled"
            if action == "disable":
                if status == "available":
                    raise CompanionUnavailable("Install the reviewed companion first")
                if status == "enabled":
                    self._write(digest, "installed")
                    status = "installed"
        return CompanionOffer("romm-on-demand", status,
                              "open-romm-on-demand-setup" if status == "enabled" else None)


_REGISTRY_LOCK = Lock()


def read_shipped_artifact() -> bytes | None:
    """Fixed packaged bytes only; no catalog, user path, or environment input."""
    if not _REVIEWED_PACKAGE_DIGESTS:
        return None
    try:
        with Path(__file__).with_name("romm-on-demand.host-companion.json").open("rb") as f:
            return f.read(1025)
    except OSError:
        return None


def reviewed_package_available() -> bool:
    """Recognize only the fixed, shipped companion before native setup."""
    artifact = read_shipped_artifact()
    if artifact is None:
        return False
    try:
        discover_shipped_companion(artifact)
    except CompanionUnavailable:
        return False
    return True


def on_demand_enabled(data_dir) -> bool:
    """Return local consent for the fixed adapter, not a launch grant."""
    artifact = read_shipped_artifact()
    if artifact is None:
        return False
    with _REGISTRY_LOCK:
        try:
            offer = CompanionRegistry(data_dir).admin_action(role="admin", artifact=artifact)
        except (CompanionUnavailable, OSError):
            return False
    return (offer.adapter_id == "romm-on-demand" and offer.status == "enabled"
            and offer.action == "open-romm-on-demand-setup")
