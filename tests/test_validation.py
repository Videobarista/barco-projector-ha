"""Tests for the address checks of the forms and of discovered devices."""

from __future__ import annotations

import pytest

from custom_components.barco_projector.validation import (
    is_ip_address,
    is_valid_host,
    normalise_mac,
)


@pytest.mark.parametrize(
    "host",
    [
        "192.0.2.10",
        "2001:db8::10",
        "fe80::1%eth0",
        "projector",
        "dp2k-6e.local",
        "screen1.cinema.example.",
    ],
)
def test_valid_hosts(host: str) -> None:
    """Bare IP addresses and hostnames are accepted."""
    assert is_valid_host(host)


@pytest.mark.parametrize(
    "host",
    [
        "",
        "http://192.0.2.10",
        "192.0.2.10:43728",
        "192.0.2.10/index.html",
        "192.0.2.300",
        "projector name",
        "-projector",
        "projector-",
        "a" * 64,
        ".".join(["a" * 63] * 4) + ".com",
        "[2001:db8::10]",
    ],
)
def test_invalid_hosts(host: str) -> None:
    """URLs, ports, paths, typos and oversized names are refused."""
    assert not is_valid_host(host)


@pytest.mark.parametrize(
    "value",
    ["00:0D:0A:12:34:56", "00-0d-0a-12-34-56", "000d0a123456", " 00:0d:0a:12:34:56 "],
)
def test_mac_spellings(value: str) -> None:
    """The usual spellings of a MAC address end up in one form."""
    assert normalise_mac(value) == "00:0d:0a:12:34:56"


@pytest.mark.parametrize(
    "value",
    ["", "00:11:22:33", "00:0d:0a:12:34:56:78", "zz:0d:0a:12:34:56", "00:00:00:00:00:00"],
)
def test_invalid_macs(value: str) -> None:
    """Anything that is not a six byte hardware address is refused."""
    assert normalise_mac(value) is None


def test_ip_address_or_hostname() -> None:
    """Only real IP addresses count as IP addresses."""
    assert is_ip_address("192.0.2.10")
    assert is_ip_address("2001:db8::10")
    assert not is_ip_address("dp2k-6e.local")
