"""Tests for the device info helpers on old and new Home Assistant releases."""

from __future__ import annotations

from dataclasses import KW_ONLY, dataclass
from types import SimpleNamespace
from typing import Any, TypedDict

import pytest

from custom_components.barco_projector import entity
from custom_components.barco_projector.const import DOMAIN, MANUFACTURER, MEDIA_BLOCK_MODEL
from homeassistant.const import CONF_HOST, CONF_MODEL

ENTRY_ID = "entry"


class _DeprecatedKeys:
    """Fail the test when the TypedDict key attributes are read."""

    def __get__(self, instance: object, owner: type) -> frozenset[str]:
        pytest.fail("the TypedDict keys of a dataclass DeviceInfo were read")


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
    via_device: Any = None


# Home Assistant keeps these as deprecated attributes; reading them logs a warning.
_DataclassDeviceInfo.__required_keys__ = _DeprecatedKeys()  # type: ignore[attr-defined]
_DataclassDeviceInfo.__optional_keys__ = _DeprecatedKeys()  # type: ignore[attr-defined]


class _TypedDictDeviceInfo(TypedDict, total=False):
    """DeviceInfo as Home Assistant 2026.8 up to 2026.11 define it."""

    identifiers: set[tuple[str, str]]
    manufacturer: str
    model: str
    name: str
    configuration_url: str
    via_device_id: str


class _OldTypedDictDeviceInfo(TypedDict, total=False):
    """DeviceInfo as Home Assistant releases before 2026.8 define it."""

    identifiers: set[tuple[str, str]]
    manufacturer: str
    model: str
    name: str
    configuration_url: str
    via_device: tuple[str, str]


def _entry(projector_device_id: str | None = "projector-device") -> SimpleNamespace:
    """Return a stand-in for a loaded config entry."""
    return SimpleNamespace(
        entry_id=ENTRY_ID,
        title="DP2K-10S",
        data={CONF_HOST: "192.0.2.10", CONF_MODEL: "DP2K-10S"},
        runtime_data=SimpleNamespace(projector_device_id=projector_device_id),
    )


@pytest.mark.parametrize(
    ("device_info", "supports_via_device_id"),
    [
        (_DataclassDeviceInfo, True),
        (_TypedDictDeviceInfo, True),
        (_OldTypedDictDeviceInfo, False),
    ],
)
def test_device_info_fields(
    monkeypatch: pytest.MonkeyPatch, device_info: type, supports_via_device_id: bool
) -> None:
    """The fields are read without the deprecated TypedDict keys when possible."""
    monkeypatch.setattr(entity, "DeviceInfo", device_info)
    fields = entity.device_info_fields()
    assert "identifiers" in fields
    assert ("via_device_id" in fields) is supports_via_device_id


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
    monkeypatch.setattr(entity, "SUPPORTS_VIA_DEVICE_ID", True)
    info = entity.media_block_device_info(_entry())
    assert isinstance(info, _DataclassDeviceInfo)
    assert info.identifiers == {(DOMAIN, f"{ENTRY_ID}_icmp")}
    assert info.model == MEDIA_BLOCK_MODEL
    assert info.via_device_id == "projector-device"
    assert info.via_device is None


def test_media_block_without_a_projector_device(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a registered projector the media block is left unlinked."""
    monkeypatch.setattr(entity, "DeviceInfo", _TypedDictDeviceInfo)
    monkeypatch.setattr(entity, "SUPPORTS_VIA_DEVICE_ID", True)
    info = entity.media_block_device_info(_entry(projector_device_id=None))
    assert "via_device_id" not in info
    assert "via_device" not in info


def test_media_block_on_an_old_release(monkeypatch: pytest.MonkeyPatch) -> None:
    """Releases before 2026.8 link the media block by the projector's identifier."""
    monkeypatch.setattr(entity, "DeviceInfo", _OldTypedDictDeviceInfo)
    monkeypatch.setattr(entity, "SUPPORTS_VIA_DEVICE_ID", False)
    info = entity.media_block_device_info(_entry())
    assert info["via_device"] == (DOMAIN, ENTRY_ID)
    assert "via_device_id" not in info
