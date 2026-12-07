"""Base entities for the Barco Cinema Projector integration."""

from __future__ import annotations

import dataclasses
from typing import Any

from homeassistant.const import CONF_HOST, CONF_MODEL
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, MEDIA_BLOCK_MODEL, PROJECTOR_MODEL
from .coordinator import BarcoCoordinator


def device_info_fields() -> frozenset[str]:
    """Return the field names DeviceInfo accepts on the running Home Assistant.

    Home Assistant 2026.12 turned DeviceInfo from a TypedDict into a dataclass and
    deprecated the TypedDict key attributes, so read the dataclass fields when they
    exist and only fall back to the TypedDict keys on older releases.
    """
    if dataclasses.is_dataclass(DeviceInfo):
        return frozenset(field.name for field in dataclasses.fields(DeviceInfo))
    keys: frozenset[str] = DeviceInfo.__required_keys__ | DeviceInfo.__optional_keys__
    return keys


# Home Assistant 2026.8 replaced the "via_device" field with "via_device_id".
SUPPORTS_VIA_DEVICE_ID = "via_device_id" in device_info_fields()


def projector_device_fields(entry) -> dict[str, Any]:
    """Return the projector's device fields as a plain dictionary.

    A plain dictionary can be unpacked into the device registry on every supported
    Home Assistant release; unpacking a DeviceInfo is deprecated since 2026.12.
    """
    return {
        "identifiers": {(DOMAIN, entry.entry_id)},
        "manufacturer": MANUFACTURER,
        "name": entry.title,
        "model": entry.data.get(CONF_MODEL) or PROJECTOR_MODEL,
        "configuration_url": f"http://{entry.data[CONF_HOST]}",
    }


def projector_device_info(entry) -> DeviceInfo:
    """Return the device info of the projector itself."""
    return DeviceInfo(**projector_device_fields(entry))


def media_block_device_info(entry) -> DeviceInfo:
    """Return the device info of the media block inside the projector.

    All fields are collected first and passed to the constructor, as setting
    fields afterwards works differently on a TypedDict and on a dataclass.
    """
    fields: dict[str, Any] = {
        "identifiers": {(DOMAIN, f"{entry.entry_id}_icmp")},
        "manufacturer": MANUFACTURER,
        "name": f"{entry.title} ICMP",
        "model": MEDIA_BLOCK_MODEL,
    }
    if SUPPORTS_VIA_DEVICE_ID:
        device_id = getattr(entry.runtime_data, "projector_device_id", None)
        if device_id:
            fields["via_device_id"] = device_id
    else:
        fields["via_device"] = (DOMAIN, entry.entry_id)
    return DeviceInfo(**fields)


class BarcoProjectorEntity(CoordinatorEntity[BarcoCoordinator]):
    """Entity tied to the projector controller."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: BarcoCoordinator, entry) -> None:
        """Initialise the entity."""
        super().__init__(coordinator)
        self._entry = entry
        self._attr_device_info = projector_device_info(entry)

    @property
    def available(self) -> bool:
        """Return whether the projector answered the last poll."""
        return self.coordinator.last_update_success and self.coordinator.data.reachable


class BarcoMediaBlockEntity(Entity):
    """Entity tied to the media block; the protocol has no status feedback."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, icmp, entry) -> None:
        """Initialise the entity."""
        self._icmp = icmp
        self._entry = entry
        self._attr_device_info = media_block_device_info(entry)
