"""Tests for the UDP discovery answers, which anyone on the network can send."""

from __future__ import annotations

from ipaddress import IPv4Address
from typing import Any
from unittest.mock import patch

from custom_components.barco_projector.discovery import (
    MAX_ANSWERS,
    MAX_FIELD_LENGTH,
    DiscoveredProjector,
    _DiscoveryProtocol,
    async_discover,
    async_discover_model,
    parse_answer,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError


def _answer(**fields: str) -> bytes:
    """Build an answer the way a projector sends it."""
    return b"".join(f"{key}={value}".encode() + b"\x00" for key, value in fields.items())


def test_series_2_answer() -> None:
    """A series 2 answer gives model and hostname; the label shows both."""
    found: dict[str, DiscoveredProjector] = {}
    _DiscoveryProtocol(found).datagram_received(
        _answer(hostname="zaal1", **{"ip-address": "192.0.2.10"}, type="DP2K-6E"),
        ("192.0.2.10", 40961),
    )
    assert found == {
        "192.0.2.10": DiscoveredProjector(host="192.0.2.10", hostname="zaal1", model="DP2K-6E")
    }
    assert found["192.0.2.10"].label == "DP2K-6E - 192.0.2.10 (zaal1)"


def test_sender_address_wins() -> None:
    """An answer cannot point the form at another address than its sender."""
    found: dict[str, DiscoveredProjector] = {}
    _DiscoveryProtocol(found).datagram_received(
        _answer(**{"ip-address": "198.51.100.66"}, type="DP2K-6E"), ("192.0.2.10", 40961)
    )
    assert list(found) == ["192.0.2.10"]


def test_series_1_mac_address() -> None:
    """A series 1 answer gives its MAC address, which is kept in the usual form."""
    found: dict[str, DiscoveredProjector] = {}
    answer = _answer(
        hostname="dp100", **{"ip-address": "192.0.2.10", "mac-address": "00-0D-0A-12-34-56"}
    )
    _DiscoveryProtocol(found).datagram_received(answer, ("192.0.2.10", 40961))
    assert found["192.0.2.10"].mac == "00:0d:0a:12:34:56"
    assert found["192.0.2.10"].discovery_data() == {
        "host": "192.0.2.10",
        "hostname": "dp100",
        "mac": "00:0d:0a:12:34:56",
    }


def test_invalid_mac_address_is_dropped() -> None:
    """A MAC address that is not six bytes is not kept."""
    values = parse_answer(
        _answer(hostname="dp100", **{"ip-address": "192.0.2.10", "mac-address": "00:11:22:33"})
    )
    assert values == {"hostname": "dp100", "ip-address": "192.0.2.10"}


def test_fields_are_cleaned_and_capped() -> None:
    """Control characters go, and oversized fields are dropped."""
    values = parse_answer(_answer(hostname="zaal\t1\x7f", type="X" * (MAX_FIELD_LENGTH + 1)))
    assert values == {"hostname": "zaal1"}


def test_number_of_answers_is_capped() -> None:
    """A flood of answers cannot grow the list without limit."""
    found: dict[str, DiscoveredProjector] = {}
    protocol = _DiscoveryProtocol(found)
    for index in range(MAX_ANSWERS + 10):
        protocol.datagram_received(_answer(type="DP2K-6E"), (f"192.0.2.{index + 1}", 40961))
    assert len(found) == MAX_ANSWERS
    # A projector already in the list may still update its answer.
    protocol.datagram_received(_answer(type="DP4K-32B"), ("192.0.2.1", 40961))
    assert found["192.0.2.1"].model == "DP4K-32B"


class _FakeTransport:
    """Records what the discovery socket sends; one address refuses."""

    def __init__(self) -> None:
        """Start with nothing sent."""
        self.sent: list[tuple[bytes, tuple[str, int]]] = []
        self.closed = False

    def sendto(self, data: bytes, address: tuple[str, int]) -> None:
        """Send one datagram, or fail like an interface that went down."""
        if address[0] == "198.51.100.255":
            raise OSError("network is unreachable")
        self.sent.append((data, address))

    def close(self) -> None:
        """Close the socket."""
        self.closed = True


async def test_broadcast_on_every_interface(hass: HomeAssistant) -> None:
    """The request goes to every interface; answers come back sorted."""
    transport = _FakeTransport()

    async def _endpoint(factory: Any, **kwargs: Any) -> tuple[_FakeTransport, Any]:
        protocol = factory()
        protocol.datagram_received(_answer(type="DP2K-10S"), ("192.0.2.49", 40961))
        protocol.datagram_received(_answer(type="DP2K-6E"), ("192.0.2.31", 40961))
        protocol.error_received(OSError("connection refused"))
        return transport, protocol

    with (
        patch.object(hass.loop, "create_datagram_endpoint", side_effect=_endpoint),
        patch(
            "homeassistant.components.network.async_get_ipv4_broadcast_addresses",
            return_value={IPv4Address("192.0.2.255"), IPv4Address("198.51.100.255")},
        ),
    ):
        found = await async_discover(hass, timeout=0)
        model = await async_discover_model(hass, "192.0.2.49")
        missing = await async_discover_model(hass, "192.0.2.99")
    assert [projector.host for projector in found] == ["192.0.2.31", "192.0.2.49"]
    assert (b"\x3f", ("192.0.2.255", 40961)) in transport.sent
    assert transport.closed
    assert model == "DP2K-10S"
    assert missing is None


async def test_without_network_adapters(hass: HomeAssistant) -> None:
    """Without adapter information the global broadcast address is used."""
    transport = _FakeTransport()

    async def _endpoint(factory: Any, **kwargs: Any) -> tuple[_FakeTransport, Any]:
        return transport, factory()

    with (
        patch.object(hass.loop, "create_datagram_endpoint", side_effect=_endpoint),
        patch(
            "homeassistant.components.network.async_get_ipv4_broadcast_addresses",
            side_effect=HomeAssistantError("network is not set up"),
        ),
    ):
        assert await async_discover(hass, timeout=0) == []
    assert transport.sent == [(b"\x3f", ("255.255.255.255", 40961))]


async def test_no_broadcast_possible(hass: HomeAssistant) -> None:
    """A host that cannot open the socket finds nothing instead of failing."""
    with patch.object(
        hass.loop, "create_datagram_endpoint", side_effect=OSError("permission denied")
    ):
        assert await async_discover(hass, timeout=0) == []
