"""Look up the MAC address of a projector in the ARP cache of the Home Assistant host.

Series 2 projectors leave the MAC address out of their discovery answer, and the Barco
protocol has no command to read it. Once Home Assistant has talked to the projector,
the operating system knows the address anyway: it is in the ARP cache that Linux shows
in /proc/net/arp. Nothing is sent to the projector to find it.

The cache only holds devices in the same network segment. A projector behind a router
has no entry of its own (traffic to it goes through the router), so the lookup finds
nothing rather than the address of the router. On systems without /proc/net/arp the
lookup finds nothing either, and the device simply shows no MAC address.
"""

from __future__ import annotations

import logging
from pathlib import Path
import re
import socket

from homeassistant.core import HomeAssistant

from .validation import normalise_mac

_LOGGER = logging.getLogger(__name__)

ARP_TABLE = Path("/proc/net/arp")
# Flag of an ARP entry whose MAC address is known (ATF_COM in the Linux headers).
ARP_COMPLETE = 0x2
_HEX_FLAGS = re.compile(r"^0x[0-9a-fA-F]+$")


def parse_arp_table(text: str, ip_address: str) -> str | None:
    """Return the MAC address of ``ip_address`` in the text of /proc/net/arp.

    The file has a header line, then one line per entry:
    IP address, HW type, flags, HW address, mask and device.
    """
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 4 or fields[0] != ip_address:
            continue
        if not _HEX_FLAGS.match(fields[2]) or not int(fields[2], 16) & ARP_COMPLETE:
            continue
        if mac := normalise_mac(fields[3]):
            return mac
    return None


def resolve_host(host: str) -> str | None:
    """Return the IPv4 address of ``host``, or None when it does not resolve. Blocking."""
    try:
        return socket.gethostbyname(host)
    except OSError as err:
        _LOGGER.debug("Cannot resolve %s: %s", host, err)
        return None


def lookup_mac(host: str) -> str | None:
    """Return the MAC address of ``host`` from the ARP cache. Blocking."""
    if (ip_address := resolve_host(host)) is None:
        return None
    try:
        text = ARP_TABLE.read_text(encoding="ascii", errors="replace")
    except OSError as err:
        _LOGGER.debug("No ARP cache to read the MAC address from: %s", err)
        return None
    return parse_arp_table(text, ip_address)


async def async_lookup_mac(hass: HomeAssistant, host: str) -> str | None:
    """Return the MAC address of ``host`` from the ARP cache, if it is there."""
    return await hass.async_add_executor_job(lookup_mac, host)


async def async_resolve_host(hass: HomeAssistant, host: str) -> str | None:
    """Return the IPv4 address of ``host``, or None when it does not resolve."""
    return await hass.async_add_executor_job(resolve_host, host)
