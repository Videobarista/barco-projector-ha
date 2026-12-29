"""Tests for the device info helpers on the TypedDict and dataclass DeviceInfo."""

from __future__ import annotations

from dataclasses import KW_ONLY, dataclass
from types import SimpleNamespace
from typing import Any, TypedDict

import pytest

from custom_components.barco_projector import entity
from custom_components.barco_projector.const import DOMAIN, MANUFACTURER, MEDIA_BLOCK_MODEL
from homeassistant.const import CONF_HOST, CONF_MODEL

ENTRY_ID = "entry"


@dataclass(slots=True)
class _DataclassDeviceInfo:
    """DeviceInfo as Home Assistant 2026.12 and later define it."""

    _: KW_ONLY
    identifiers: Any = None
    manufacturer: Any = None
    model: Any = None
    name: Any = None
    configuration_url: Any = None
    via_device_id: Any = None


class _TypedDictDeviceInfo(TypedDict, total=False):
    """DeviceInfo as Home Assistant 2026.9 up to 2026.11 define it."""

    identifiers: set[tuple[str, str]]
    manufacturer: str
    model: str
    name: str
    configuration_url: str
    via_device_id: str


def _entry(projector_device_id: str | None = "projector-device") -> SimpleNamespace:
    """Return a stand-in for a loaded config entry."""
    return SimpleNamespace(
        entry_id=ENTRY_ID,
        title="DP2K-10S",
        data={CONF_HOST: "192.0.2.10", CONF_MODEL: "DP2K-10S"},
        runtime_data=SimpleNamespace(projector_device_id=projector_device_id),
    )


def test_projector_fields_are_a_plain_dict() -> None:
    """The registry gets a plain dictionary, never an unpacked DeviceInfo."""
    fields = entity.projector_device_fields(_entry())
    assert type(fields) is dict
    assert fields == {
        "identifiers": {(DOMAIN, ENTRY_ID)},
        "manufacturer": MANUFACTURER,
        "name": "DP2K-10S",
        "model": "DP2K-10S",
        "configuration_url": "http://192.0.2.10",
    }


def test_media_block_on_a_dataclass(monkeypatch: pytest.MonkeyPatch) -> None:
    """On Home Assistant 2026.12 the link is passed to the dataclass constructor."""
    monkeypatch.setattr(entity, "DeviceInfo", _DataclassDeviceInfo)
    info = entity.media_block_device_info(_entry())
    assert isinstance(info, _DataclassDeviceInfo)
    assert info.identifiers == {(DOMAIN, f"{ENTRY_ID}_icmp")}
    assert info.model == MEDIA_BLOCK_MODEL
    assert info.via_device_id == "projector-device"


def test_media_block_on_a_typeddict(monkeypatch: pytest.MonkeyPatch) -> None:
    """Before Home Assistant 2026.12 the same fields make up a TypedDict."""
    monkeypatch.setattr(entity, "DeviceInfo", _TypedDictDeviceInfo)
    info = entity.media_block_device_info(_entry())
    assert info["via_device_id"] == "projector-device"


def test_media_block_without_a_projector_device(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a registered projector the media block is left unlinked."""
    monkeypatch.setattr(entity, "DeviceInfo", _TypedDictDeviceInfo)
    info = entity.media_block_device_info(_entry(projector_device_id=None))
    assert "via_device_id" not in info
