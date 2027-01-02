"""Security and input validation helpers for FuelApp."""

from __future__ import annotations

import ipaddress
import re
from typing import Any, Optional
from urllib.parse import urlparse

ALLOWED_WEBAUTHN_TRANSPORTS = frozenset({
    "usb",
    "nfc",
    "ble",
    "hybrid",
    "internal",
    "smart-card",
})

_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*\.?$"
)


def sanitize_webauthn_transports(raw_transports: Any) -> list[str]:
    """Filter client-supplied WebAuthn transports to valid W3C enum values."""
    if not isinstance(raw_transports, list):
        return []
    return [
        t for t in raw_transports
        if isinstance(t, str) and t in ALLOWED_WEBAUTHN_TRANSPORTS
    ]


def is_link_local_or_unspecified_host(hostname: str) -> bool:
    """Return True if hostname is a link-local (cloud metadata) or unspecified IP."""
    if not hostname:
        return True
    cleaned = hostname.strip().strip("[]")
    try:
        ip = ipaddress.ip_address(cleaned)
        return ip.is_link_local or ip.is_unspecified
    except ValueError:
        return False


def is_valid_http_url(url: str) -> bool:
    """Validate an http/https URL, blocking CLI flag injection and link-local metadata IPs."""
    if not url or not isinstance(url, str):
        return False
    stripped = url.strip()
    if stripped.startswith("-") or any(c.isspace() or ord(c) < 32 for c in stripped):
        return False
    try:
        parsed = urlparse(stripped)
        if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
            return False
        if is_link_local_or_unspecified_host(parsed.hostname):
            return False
        return True
    except Exception:
        return False


def is_valid_mqtt_broker(broker: str) -> bool:
    """Validate an MQTT broker hostname or IP address, rejecting metadata IPs and control chars."""
    if not broker or not isinstance(broker, str):
        return False
    stripped = broker.strip()
    if not stripped or stripped.startswith("-"):
        return False
    if any(c.isspace() or ord(c) < 32 for c in stripped):
        return False
    cleaned = stripped.strip("[]")
    try:
        ip = ipaddress.ip_address(cleaned)
        return not (ip.is_link_local or ip.is_unspecified)
    except ValueError:
        return bool(_HOSTNAME_RE.match(stripped))


def get_expected_webauthn_origin(host_url: str, rp_id: str) -> Optional[str]:
    """Validate request host_url against configured WebAuthn RP ID and return normalized origin."""
    if not host_url or not rp_id:
        return None
    try:
        origin = host_url.rstrip("/")
        parsed = urlparse(origin)
        hostname = (parsed.hostname or "").lower()
        rp_domain = rp_id.strip().lower()
        if not hostname or not rp_domain:
            return None
        if parsed.scheme not in ("http", "https"):
            return None
        if hostname == rp_domain or hostname.endswith("." + rp_domain):
            return origin
        return None
    except Exception:
        return None
