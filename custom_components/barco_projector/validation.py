"""Validation of the addresses entered in the forms or reported on the network."""

from __future__ import annotations

import ipaddress
import re

# One DNS label: letters, digits and hyphens, not starting or ending with a hyphen.
_LABEL = re.compile(r"^(?!-)[A-Za-z0-9-]{1,63}(?<!-)$")
MAX_HOSTNAME_LENGTH = 253

# Twelve hex digits, once the usual separators are removed.
_MAC_DIGITS = re.compile(r"^[0-9a-f]{12}$")
_MAC_SEPARATORS = re.compile(r"[:\-.]")
# Addresses that never belong to a network card.
_NO_MAC = {"000000000000", "ffffffffffff"}


def is_ip_address(value: str) -> bool:
    """Return whether ``value`` is an IPv4 or IPv6 address."""
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def is_valid_host(value: str) -> bool:
    """Return whether ``value`` is a bare IP address or hostname.

    Anything else, such as a URL, a path or an address with a port, can only
    fail to connect, so the form says so straight away.
    """
    if is_ip_address(value):
        return True
    hostname = value[:-1] if value.endswith(".") else value
    if not hostname or len(hostname) > MAX_HOSTNAME_LENGTH:
        return False
    labels = hostname.split(".")
    # An all-numeric last label is a mistyped IP address, not a hostname.
    if labels[-1].isdigit():
        return False
    return all(_LABEL.match(label) for label in labels)


def normalise_mac(value: str) -> str | None:
    """Return a MAC address as lowercase pairs joined by colons, or None.

    Accepts the usual spellings (00:0D:0A:12:34:56, 00-0d-0a-12-34-56, 000d0a123456).
    MAC addresses come from discovery answers anyone on the network can send, so
    anything that is not exactly six bytes is refused rather than repaired.
    """
    digits = _MAC_SEPARATORS.sub("", value.strip().lower())
    if not _MAC_DIGITS.match(digits) or digits in _NO_MAC:
        return None
    return ":".join(digits[index : index + 2] for index in range(0, 12, 2))
