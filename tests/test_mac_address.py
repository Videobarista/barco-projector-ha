"""Tests for reading a MAC address from the ARP cache of the host."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from custom_components.barco_projector import mac_address
from custom_components.barco_projector.mac_address import (
    async_lookup_mac,
    async_resolve_host,
    lookup_mac,
    parse_arp_table,
)
from homeassistant.core import HomeAssistant

ARP_TABLE = """\
IP address       HW type     Flags       HW address            Mask     Device
192.0.2.1        0x1         0x2         02:00:00:00:00:01     *        eth0
192.0.2.10       0x1         0x2         00:0D:0A:12:34:56     *        eth0
192.0.2.11       0x1         0x0         00:00:00:00:00:00     *        eth0
192.0.2.12       0x1         0x2         not-a-mac-address     *        eth0
192.0.2.13       0x1         nonsense    00:0d:0a:65:43:21     *        eth0
"""


def test_complete_entry() -> None:
    """A complete entry gives its MAC address in the usual form."""
    assert parse_arp_table(ARP_TABLE, "192.0.2.10") == "00:0d:0a:12:34:56"


@pytest.mark.parametrize("address", ["192.0.2.11", "192.0.2.12", "192.0.2.13", "192.0.2.99"])
def test_no_usable_entry(address: str) -> None:
    """Incomplete, malformed and missing entries give nothing."""
    assert parse_arp_table(ARP_TABLE, address) is None


def test_lookup_reads_the_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The lookup reads the ARP cache file for the projector's address."""
    table = tmp_path / "arp"
    table.write_text(ARP_TABLE)
    monkeypatch.setattr(mac_address, "ARP_TABLE", table)
    assert lookup_mac("192.0.2.10") == "00:0d:0a:12:34:56"


def test_lookup_without_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A host without an ARP cache file finds nothing, without raising."""
    monkeypatch.setattr(mac_address, "ARP_TABLE", tmp_path / "missing")
    assert lookup_mac("192.0.2.10") is None


def test_unresolvable_host() -> None:
    """A hostname that does not resolve has no MAC address to look up."""
    with patch("socket.gethostbyname", side_effect=OSError("Name or service not known")):
        assert lookup_mac("dp2k-6e.invalid") is None


async def test_async_helpers(
    hass: HomeAssistant, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The async helpers run the blocking lookups in the executor."""
    table = tmp_path / "arp"
    table.write_text(ARP_TABLE)
    monkeypatch.setattr(mac_address, "ARP_TABLE", table)
    assert await async_lookup_mac(hass, "192.0.2.10") == "00:0d:0a:12:34:56"
    assert await async_resolve_host(hass, "192.0.2.10") == "192.0.2.10"
