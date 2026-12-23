"""Opt-in, address-only ROMarr discovery on one explicitly chosen LAN interface.

Discovery does not pair a device, construct a public URL, or grant authority.
The announcer publishes a numeric private address and the actual HTTP listener
port, and advertises no account, library, API key or session information.
"""

from __future__ import annotations

from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network
import logging

SERVICE_TYPE = "_romarr._tcp.local."
TTL_SECONDS = 120
# RFC 1918 private LAN ranges (10/8, 172.16/12, 192.168/16) as IPv4Network objects.
_PRIVATE_LAN = (
    IPv4Network((0x0A000000, 8)),
    IPv4Network((0xAC100000, 12)),
    IPv4Network((0xC0A80000, 16)),
)
_TRUE = {"1", "true", "yes", "on"}
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Record:
    """The strictly bounded payload made visible to the selected LAN."""

    address: IPv4Address
    port: int
    scheme: str

    @property
    def instance(self) -> str:
        """Use an anonymous label unique to the explicitly advertised listener."""
        return f"ROMarr-{self.address.packed.hex()}-{self.port}.{SERVICE_TYPE}"

    @property
    def server(self) -> str:
        """Use a LAN-only DNS host label, independent of the machine hostname."""
        return f"romarr-{self.address.packed.hex()}.local."


def enabled(env) -> bool:
    """Check the administrator's opt-in without inspecting the listener or auth state."""
    return str(env.get("ROMARR_MDNS", "")).strip().lower() in _TRUE


def configuration(env, listener, *, scheme: str, authenticated: bool,
                  tls_requested: bool = False) -> Record | None:
    """Return a record only when the administrator opted in to a valid setup."""
    if not enabled(env):
        return None
    if not authenticated:
        raise ValueError("ROMarr authentication is required for LAN discovery")
    if scheme not in ("http", "https") or (tls_requested and scheme != "https"):
        raise ValueError("the configured TLS listener did not start")
    raw = str(env.get("ROMARR_MDNS_ADDRESS", "")).strip()
    try:
        address = IPv4Address(raw)
    except ValueError:
        raise ValueError("set ROMARR_MDNS_ADDRESS to the server's private LAN IPv4 address") from None
    if not any(address in lan for lan in _PRIVATE_LAN):
        raise ValueError("ROMARR_MDNS_ADDRESS must be an RFC1918 LAN address")
    host, port = listener[:2]
    if host not in ("0.0.0.0", str(address)) or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("the HTTP listener must accept connections on that interface")
    return Record(address, port, scheme)


def _backend():
    """Import the optional provider only when discovery is enabled."""
    from zeroconf import IPVersion, ServiceInfo, Zeroconf

    return Zeroconf, ServiceInfo, IPVersion.V4Only


@dataclass
class Advertisement:
    """Close only the Zeroconf instance this server registered."""

    client: object
    info: object
    closed: bool = False

    def close(self) -> None:
        """Withdraw the record and close the socket, even if withdrawal fails."""
        if self.closed:
            return
        self.closed = True
        try:
            self.client.unregister_service(self.info)
        except Exception as exc:  # optional transport, never break server shutdown
            log.warning("Could not withdraw ROMarr LAN discovery (%s)", type(exc).__name__)
        finally:
            _close(self.client)


def _close(client) -> None:
    """Treat optional multicast shutdown as best effort."""
    try:
        client.close()
    except Exception as exc:
        log.warning("Could not close ROMarr LAN discovery (%s)", type(exc).__name__)


def advertise(env, listener, *, scheme: str, authenticated: bool,
              tls_requested: bool = False) -> Advertisement | None:
    """Register a single IPv4-only DNS-SD service without changing HTTP access."""
    try:
        record = configuration(env, listener, scheme=scheme, authenticated=authenticated,
                               tls_requested=tls_requested)
    except ValueError as exc:
        log.warning("ROMarr LAN discovery was not started: %s", exc)
        return None
    if record is None:
        return None
    client = None
    try:
        zeroconf, service_info, ipv4_only = _backend()
        info = service_info(
            SERVICE_TYPE,
            record.instance,
            addresses=[record.address.packed],
            port=record.port,
            properties={"scheme": record.scheme, "path": "/"},
            server=record.server,
            host_ttl=TTL_SECONDS,
            other_ttl=TTL_SECONDS,
        )
        client = zeroconf(interfaces=[str(record.address)], ip_version=ipv4_only)
        client.register_service(info, ttl=TTL_SECONDS, allow_name_change=True)
    except ImportError:
        if client is not None:
            _close(client)
        log.warning("LAN discovery needs the optional requirements-mdns.txt dependency")
        return None
    except Exception as exc:
        if client is not None:
            _close(client)
        log.warning("ROMarr LAN discovery was not started (%s); HTTP is unchanged",
                    type(exc).__name__)
        return None
    log.info("ROMarr LAN discovery registered %s on one IPv4 interface", SERVICE_TYPE)
    return Advertisement(client, info)
