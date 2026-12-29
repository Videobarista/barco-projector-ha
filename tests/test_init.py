"""Tests for setting up, running and unloading the Barco Cinema Projector integration."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.barco_projector.const import (
    CONF_MEDIA_BLOCK,
    DISCOVERY_INTERVAL,
    DOMAIN,
    MEDIA_BLOCK_NONE,
)
from custom_components.barco_projector.coordinator import storage_key
from custom_components.barco_projector.diagnostics import async_get_config_entry_diagnostics
from custom_components.barco_projector.discovery import DiscoveredProjector
from custom_components.barco_projector.protocol import BarcoProtocolError
from homeassistant.components.diagnostics import REDACTED
from homeassistant.config_entries import SOURCE_INTEGRATION_DISCOVERY, ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_MAC,
    CONF_MODEL,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    EntityCategory,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from .conftest import (
    ENTRY_DATA,
    ENTRY_ID,
    HOST,
    ICMP_ENTRY_DATA,
    MAC,
    MACROS,
    PORT,
    FakeIcmp,
    FakeProjector,
    stored_capabilities,
)

SERVICES = ("execute_macro", "send_raw", "send_automation", "gpio_pulse", "gpio_set")


def _entity_id(hass: HomeAssistant, platform: str, key: str) -> str:
    """Look an entity up by its unique ID, independent of its name."""
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{ENTRY_ID}_{key}")
    assert entity_id is not None, f"{platform} {key} was not created"
    return entity_id


def _state(hass: HomeAssistant, platform: str, key: str) -> str:
    """Return the state of an entity looked up by its unique ID."""
    state = hass.states.get(_entity_id(hass, platform, key))
    assert state is not None
    return state.state


def _exists(hass: HomeAssistant, platform: str, key: str) -> bool:
    """Return whether an entity with this key is in the registry."""
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{ENTRY_ID}_{key}") is not None


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Add and set up the entry."""
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Poll the projector once."""
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()


async def test_setup_and_unload(
    hass: HomeAssistant,
    projector: FakeProjector,
    mock_config_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """The entry loads, creates the device and its entities, and unloads cleanly."""
    await _setup(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, ENTRY_ID), ENTRY_ID)
    assert device is not None
    assert device.manufacturer == "Barco"
    assert device.model == "Digital cinema projector"

    assert _state(hass, "media_player", "projector") == STATE_OFF
    assert _state(hass, "binary_sensor", "lamp") == STATE_OFF
    assert _state(hass, "binary_sensor", "connectivity") == STATE_ON
    assert _state(hass, "switch", "dowser") == STATE_OFF
    assert _state(hass, "sensor", "dowser_state") == "closed"
    assert _state(hass, "sensor", "errors") == "1"
    assert _state(hass, "sensor", "warnings") == "0"
    assert _state(hass, "sensor", "notifications") == "1"
    select = hass.states.get(_entity_id(hass, "select", "macro"))
    assert select is not None
    assert select.attributes["options"] == MACROS
    assert _entity_id(hass, "button", "lens_zoom_in")

    # What the projector reported is kept for a restart while it is off.
    assert hass_storage[storage_key(ENTRY_ID)]["data"] == {
        "macros": MACROS,
        "unsupported": ["sleep"],
    }

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    projector.async_close.assert_awaited()


async def test_discovered_model_on_device(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """A model found by discovery names the device."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_MODEL: "DP2K-6E"}
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, ENTRY_ID), ENTRY_ID)
    assert device is not None
    assert device.model == "DP2K-6E"


async def test_sleep_mode_when_supported(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """Projectors that answer the sleep mode read get the sleep switch."""
    projector.sleep_supported = True
    await _setup(hass, mock_config_entry)
    assert _state(hass, "switch", "sleep") == STATE_OFF

    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: _entity_id(hass, "switch", "sleep")},
        blocking=True,
    )
    projector.async_set_sleep.assert_awaited_once_with(True)


async def test_asleep_projector_is_off(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """A projector in sleep mode is off; the sleep switch tells it apart."""
    projector.sleep_supported = True
    projector.asleep = True
    await _setup(hass, mock_config_entry)
    assert _state(hass, "media_player", "projector") == STATE_OFF
    assert _state(hass, "switch", "sleep") == STATE_ON


async def test_sleep_mode_not_supported(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """The 6E acknowledges the sleep mode read without an answer: no switch."""
    await _setup(hass, mock_config_entry)
    assert not _exists(hass, "switch", "sleep")


async def test_never_answered_waits(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """A projector that has never answered keeps the entry waiting."""
    projector.online = False
    await _setup(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_offline_setup_from_memory(
    hass: HomeAssistant,
    projector: FakeProjector,
    mock_config_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """A projector that answered before is set up while off, entities unavailable."""
    stored_capabilities(hass_storage, macros=MACROS, unsupported=["sleep"])
    projector.online = False
    await _setup(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert _state(hass, "media_player", "projector") == STATE_UNAVAILABLE
    assert _state(hass, "switch", "dowser") == STATE_UNAVAILABLE
    assert _state(hass, "binary_sensor", "connectivity") == STATE_OFF
    assert _state(hass, "select", "macro") == STATE_UNAVAILABLE
    assert not _exists(hass, "switch", "sleep")

    projector.online = True
    await _refresh(hass, mock_config_entry)
    assert _state(hass, "media_player", "projector") == STATE_OFF
    assert _state(hass, "binary_sensor", "connectivity") == STATE_ON
    assert _state(hass, "switch", "dowser") == STATE_OFF


async def test_last_seen_disabled_by_default(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """Last seen changes on every poll, so it does not fill the recorder unasked."""
    await _setup(hass, mock_config_entry)
    entry = er.async_get(hass).async_get(_entity_id(hass, "sensor", "last_seen"))
    assert entry is not None
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(entry.entity_id) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_goes_offline_while_running(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """Losing the projector makes the entities unavailable instead of failing."""
    await _setup(hass, mock_config_entry)
    last_seen = _state(hass, "sensor", "last_seen")

    projector.online = False
    await _refresh(hass, mock_config_entry)
    assert mock_config_entry.runtime_data.coordinator.last_update_success
    assert _state(hass, "media_player", "projector") == STATE_UNAVAILABLE
    assert _state(hass, "binary_sensor", "connectivity") == STATE_OFF
    assert _state(hass, "sensor", "last_seen") == last_seen

    await _refresh(hass, mock_config_entry)
    assert _state(hass, "binary_sensor", "connectivity") == STATE_OFF

    projector.online = True
    await _refresh(hass, mock_config_entry)
    assert _state(hass, "binary_sensor", "connectivity") == STATE_ON
    assert _state(hass, "media_player", "projector") == STATE_OFF


async def test_unsupported_entity_removed(
    hass: HomeAssistant,
    projector: FakeProjector,
    mock_config_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """A sleep switch left from a setup while the projector was off is cleaned up."""
    # Stored before the sleep mode read had been tried.
    stored_capabilities(hass_storage, macros=MACROS, unsupported=[])
    projector.online = False
    await _setup(hass, mock_config_entry)
    assert _exists(hass, "switch", "sleep")

    projector.online = True
    await _refresh(hass, mock_config_entry)
    assert not _exists(hass, "switch", "sleep")
    assert hass_storage[storage_key(ENTRY_ID)]["data"]["unsupported"] == ["sleep"]


async def test_stale_entity_removed_at_setup(
    hass: HomeAssistant,
    projector: FakeProjector,
    mock_config_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """Entities an earlier version created for unanswered commands are dropped."""
    stored_capabilities(hass_storage, macros=MACROS, unsupported=["sleep"])
    mock_config_entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "switch", DOMAIN, f"{ENTRY_ID}_sleep", config_entry=mock_config_entry
    )
    projector.online = False
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert not _exists(hass, "switch", "sleep")


async def test_projector_controls(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """Power, dowser, macro select and lens buttons reach the projector."""
    await _setup(hass, mock_config_entry)
    media_player = _entity_id(hass, "media_player", "projector")

    await hass.services.async_call(
        "media_player", "turn_on", {ATTR_ENTITY_ID: media_player}, blocking=True
    )
    projector.async_set_lamp.assert_awaited_with(True)
    await _refresh(hass, mock_config_entry)
    assert _state(hass, "media_player", "projector") == STATE_ON

    await hass.services.async_call(
        "media_player", "turn_off", {ATTR_ENTITY_ID: media_player}, blocking=True
    )
    projector.async_set_lamp.assert_awaited_with(False)

    await hass.services.async_call(
        "switch", "turn_on", {ATTR_ENTITY_ID: _entity_id(hass, "switch", "dowser")}, blocking=True
    )
    projector.async_set_shutter.assert_awaited_with(True)
    await _refresh(hass, mock_config_entry)
    assert _state(hass, "switch", "dowser") == STATE_ON

    await hass.services.async_call(
        "select",
        "select_option",
        {ATTR_ENTITY_ID: _entity_id(hass, "select", "macro"), "option": "DCI 239"},
        blocking=True,
    )
    projector.async_execute_macro.assert_awaited_with("DCI 239")
    await _refresh(hass, mock_config_entry)
    assert _state(hass, "select", "macro") == "DCI 239"
    assert _state(hass, "sensor", "last_macro") == "DCI 239"

    await hass.services.async_call(
        "media_player",
        "select_source",
        {ATTR_ENTITY_ID: media_player, "source": "PAUZE"},
        blocking=True,
    )
    projector.async_execute_macro.assert_awaited_with("PAUZE")

    await hass.services.async_call(
        "button",
        "press",
        {ATTR_ENTITY_ID: _entity_id(hass, "button", "lens_zoom_in")},
        blocking=True,
    )
    projector.async_lens.assert_awaited_once()

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()


async def test_command_while_offline(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """A command that cannot reach the projector raises a readable error."""
    await _setup(hass, mock_config_entry)
    projector.online = False
    with pytest.raises(HomeAssistantError, match="Moving the dowser failed"):
        await hass.services.async_call(
            "switch",
            "turn_on",
            {ATTR_ENTITY_ID: _entity_id(hass, "switch", "dowser")},
            blocking=True,
        )


async def test_actions(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """The actions are registered once and reach the projector."""
    await _setup(hass, mock_config_entry)
    media_player = _entity_id(hass, "media_player", "projector")
    for action in SERVICES:
        assert hass.services.has_service(DOMAIN, action)

    await hass.services.async_call(
        DOMAIN, "execute_macro", {ATTR_ENTITY_ID: media_player, "macro": "DCI 185"}, blocking=True
    )
    projector.async_execute_macro.assert_awaited_with("DCI 185")

    await hass.services.async_call(
        DOMAIN,
        "send_raw",
        {ATTR_ENTITY_ID: media_player, "command": "76 9a", "data": ""},
        blocking=True,
    )
    projector.async_send_raw.assert_awaited_with(b"\x76\x9a", b"")

    await hass.services.async_call(
        DOMAIN,
        "send_raw",
        {ATTR_ENTITY_ID: media_player, "command": "0x761a", "data": "01"},
        blocking=True,
    )
    projector.async_send_raw.assert_awaited_with(b"\x76\x1a", b"\x01")

    with pytest.raises(HomeAssistantError, match="not valid hex"):
        await hass.services.async_call(
            DOMAIN, "send_raw", {ATTR_ENTITY_ID: media_player, "command": "zz"}, blocking=True
        )
    with pytest.raises(HomeAssistantError, match="whole number of bytes"):
        await hass.services.async_call(
            DOMAIN, "send_raw", {ATTR_ENTITY_ID: media_player, "command": "761"}, blocking=True
        )
    with pytest.raises(HomeAssistantError, match="only works on the ICMP"):
        await hass.services.async_call(
            DOMAIN,
            "send_automation",
            {ATTR_ENTITY_ID: media_player, "command": "PLAYER.Play"},
            blocking=True,
        )


async def test_icmp(
    hass: HomeAssistant,
    projector: FakeProjector,
    icmp: FakeIcmp,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """With an ICMP the player gets its own device, linked to the projector."""
    entry = MockConfigEntry(
        domain=DOMAIN, title="DP2K-6E", entry_id=ENTRY_ID, data=dict(ICMP_ENTRY_DATA)
    )
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    # Home Assistant 2026.12 logs dictionary-style use of DeviceInfo as deprecated.
    assert "device infos are dataclasses" not in caplog.text

    registry = dr.async_get(hass)
    projector_device = registry.async_get_device_by_identifier((DOMAIN, ENTRY_ID), ENTRY_ID)
    icmp_device = registry.async_get_device_by_identifier((DOMAIN, f"{ENTRY_ID}_icmp"), ENTRY_ID)
    assert projector_device is not None
    assert icmp_device is not None
    assert icmp_device.via_device_id == projector_device.id

    player = _entity_id(hass, "media_player", "icmp_player")
    await hass.services.async_call(
        "media_player", "media_play", {ATTR_ENTITY_ID: player}, blocking=True
    )
    icmp.async_player.assert_awaited_with("Play")
    await hass.services.async_call(
        "media_player", "media_pause", {ATTR_ENTITY_ID: player}, blocking=True
    )
    icmp.async_player.assert_awaited_with("Pause")
    await hass.services.async_call(
        "media_player", "media_play", {ATTR_ENTITY_ID: player}, blocking=True
    )
    icmp.async_player.assert_awaited_with("Resume")
    player_state = hass.states.get(player)
    assert player_state is not None
    assert player_state.state == "playing"

    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: _entity_id(hass, "switch", "icmp_schedule")},
        blocking=True,
    )
    icmp.async_player.assert_awaited_with("Enable Schedule")
    await hass.services.async_call(
        "button",
        "press",
        {ATTR_ENTITY_ID: _entity_id(hass, "button", "icmp_emergency_stop")},
        blocking=True,
    )
    icmp.async_player.assert_awaited_with("Emergency Stop")

    await hass.services.async_call(
        DOMAIN, "gpio_pulse", {ATTR_ENTITY_ID: player, "output": 2}, blocking=True
    )
    icmp.async_gpio.assert_awaited_with("Pulse Up", "2", "500")
    await hass.services.async_call(
        DOMAIN, "gpio_set", {ATTR_ENTITY_ID: player, "mask": "1=Up,2=Down"}, blocking=True
    )
    icmp.async_gpio.assert_awaited_with("Set Outputs", '"1=Up,2=Down"')
    await hass.services.async_call(
        DOMAIN, "execute_macro", {ATTR_ENTITY_ID: player, "macro": "2D_FLAT"}, blocking=True
    )
    icmp.async_projector.assert_awaited_with("Execute Macro", '"2D_FLAT"')
    await hass.services.async_call(
        DOMAIN,
        "send_automation",
        {ATTR_ENTITY_ID: player, "command": "PLAYER.Pause (seconds),10"},
        blocking=True,
    )
    icmp.async_send.assert_awaited_with("PLAYER.Pause (seconds),10")

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    icmp.async_close.assert_awaited()


async def test_remove_entry_forgets_projector(
    hass: HomeAssistant,
    projector: FakeProjector,
    mock_config_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """Deleting the entry deletes what was stored about the projector."""
    await _setup(hass, mock_config_entry)
    assert storage_key(ENTRY_ID) in hass_storage

    assert await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert storage_key(ENTRY_ID) not in hass_storage


async def test_invalid_projector_input(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """Values the projector cannot take as given are refused with a clear error."""
    await _setup(hass, mock_config_entry)
    media_player = _entity_id(hass, "media_player", "projector")

    with pytest.raises(ServiceValidationError, match="printable ASCII"):
        await hass.services.async_call(
            DOMAIN, "execute_macro", {ATTR_ENTITY_ID: media_player, "macro": "Café"}, blocking=True
        )
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "media_player",
            "select_source",
            {ATTR_ENTITY_ID: media_player, "source": "DCI 185\r\nPAUZE"},
            blocking=True,
        )
    with pytest.raises(ServiceValidationError, match="1 to 8 bytes"):
        await hass.services.async_call(
            DOMAIN, "send_raw", {ATTR_ENTITY_ID: media_player, "command": "00" * 9}, blocking=True
        )
    assert projector.last_macro is None


async def test_invalid_icmp_input(
    hass: HomeAssistant, projector: FakeProjector, icmp: FakeIcmp
) -> None:
    """The ICMP actions refuse values the automation protocol does not define."""
    entry = MockConfigEntry(
        domain=DOMAIN, title="DP2K-6E", entry_id=ENTRY_ID, data=dict(ICMP_ENTRY_DATA)
    )
    await _setup(hass, entry)
    player = _entity_id(hass, "media_player", "icmp_player")

    with pytest.raises(ServiceValidationError, match="=Up or =Down"):
        await hass.services.async_call(
            DOMAIN, "gpio_set", {ATTR_ENTITY_ID: player, "mask": "1=Sideways"}, blocking=True
        )
    icmp.async_gpio.assert_not_awaited()

    await hass.services.async_call(
        DOMAIN, "gpio_set", {ATTR_ENTITY_ID: player, "mask": "2=down, 1=up"}, blocking=True
    )
    icmp.async_gpio.assert_awaited_with("Set Outputs", '"2=Down,1=Up"')

    with pytest.raises(ServiceValidationError, match="printable ASCII"):
        await hass.services.async_call(
            DOMAIN, "execute_macro", {ATTR_ENTITY_ID: player, "macro": "Café"}, blocking=True
        )
    icmp.async_projector.assert_not_awaited()

    with pytest.raises(ServiceValidationError, match="printable ASCII"):
        await hass.services.async_call(
            DOMAIN,
            "send_automation",
            {ATTR_ENTITY_ID: player, "command": "PLAYER.Play\nPLAYER.Stop"},
            blocking=True,
        )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_diagnostics_are_redacted(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """Diagnostics leave out the address and the name of the projector."""
    await _setup(hass, mock_config_entry)
    diagnostics = await async_get_config_entry_diagnostics(hass, mock_config_entry)
    data = diagnostics["entry"]["data"]
    assert data["host"] == REDACTED
    assert data["name"] == REDACTED
    assert data["port"] == 43728
    assert diagnostics["coordinator"]["data"]["macros"] == MACROS


def _projector_device(hass: HomeAssistant) -> dr.DeviceEntry:
    """Return the device of the projector."""
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, ENTRY_ID), ENTRY_ID)
    assert device is not None
    return device


async def test_ip_address_sensor(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """The address of the projector is shown, also while it is switched off."""
    await _setup(hass, mock_config_entry)
    entity_id = _entity_id(hass, "sensor", "ip_address")
    registry_entry = er.async_get(hass).async_get(entity_id)
    assert registry_entry is not None
    assert registry_entry.entity_category is EntityCategory.DIAGNOSTIC
    assert _state(hass, "sensor", "ip_address") == HOST

    projector.online = False
    await _refresh(hass, mock_config_entry)
    assert _state(hass, "sensor", "ip_address") == HOST


async def test_mac_address_on_device(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """A known MAC address is shown on the device page."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_MAC: MAC}
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert (dr.CONNECTION_NETWORK_MAC, MAC) in _projector_device(hass).connections


async def test_mac_address_learned(
    hass: HomeAssistant,
    projector: FakeProjector,
    mock_config_entry: MockConfigEntry,
    background_lookups: SimpleNamespace,
) -> None:
    """The MAC address is read from the ARP cache once, without a reload."""
    background_lookups.lookup_mac.return_value = MAC
    with patch.object(hass.config_entries, "async_reload") as reload:
        await _setup(hass, mock_config_entry)
        await hass.async_block_till_done(wait_background_tasks=True)
    background_lookups.lookup_mac.assert_awaited_once_with(hass, HOST)
    assert mock_config_entry.data[CONF_MAC] == MAC
    assert (dr.CONNECTION_NETWORK_MAC, MAC) in _projector_device(hass).connections
    reload.assert_not_called()

    await _refresh(hass, mock_config_entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    background_lookups.lookup_mac.assert_awaited_once()


async def test_mac_address_lookup_waits_for_projector(
    hass: HomeAssistant,
    projector: FakeProjector,
    mock_config_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    background_lookups: SimpleNamespace,
) -> None:
    """A projector that is off at start is looked up once it answers."""
    stored_capabilities(hass_storage, macros=MACROS, unsupported=["sleep"])
    projector.online = False
    await _setup(hass, mock_config_entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    background_lookups.lookup_mac.assert_not_awaited()

    projector.online = True
    await _refresh(hass, mock_config_entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    background_lookups.lookup_mac.assert_awaited_once_with(hass, HOST)


async def test_settings_change_reloads(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """A changed setting still reloads the entry."""
    await _setup(hass, mock_config_entry)
    with patch.object(hass.config_entries, "async_reload") as reload:
        hass.config_entries.async_update_entry(
            mock_config_entry, data={**mock_config_entry.data, "port": 43680}
        )
        await hass.async_block_till_done()
    reload.assert_called_once_with(ENTRY_ID)


async def test_background_discovery(
    hass: HomeAssistant,
    projector: FakeProjector,
    mock_config_entry: MockConfigEntry,
    background_lookups: SimpleNamespace,
) -> None:
    """New projectors are offered as discovered; configured ones are not."""
    background_lookups.discover.return_value = [
        DiscoveredProjector(host=HOST, model="DP2K-6E"),
        DiscoveredProjector(host="192.0.2.30", model="DP2K-10S"),
    ]
    await _setup(hass, mock_config_entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_INTEGRATION_DISCOVERY
    assert flows[0]["context"]["unique_id"] == f"192.0.2.30:{PORT}"

    # The broadcast is repeated, without offering the same projector twice.
    async_fire_time_changed(hass, dt_util.utcnow() + DISCOVERY_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert background_lookups.discover.await_count == 2
    assert len(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == 1


async def test_diagnostics_redact_mac_address(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """Diagnostics leave out the MAC address."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_MAC: MAC}
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    diagnostics = await async_get_config_entry_diagnostics(hass, mock_config_entry)
    assert diagnostics["entry"]["data"][CONF_MAC] == REDACTED


async def test_icmp_device_removed_with_the_option(
    hass: HomeAssistant, projector: FakeProjector, icmp: FakeIcmp
) -> None:
    """Switching the ICMP option off removes the ICMP device and its entities."""
    entry = MockConfigEntry(
        domain=DOMAIN, title="DP2K-6E", entry_id=ENTRY_ID, data=dict(ICMP_ENTRY_DATA)
    )
    await _setup(hass, entry)
    registry = dr.async_get(hass)
    icmp_id = (DOMAIN, f"{ENTRY_ID}_icmp")
    assert registry.async_get_device_by_identifier(icmp_id, ENTRY_ID) is not None
    assert _exists(hass, "button", "icmp_clear")

    hass.config_entries.async_update_entry(entry, options={CONF_MEDIA_BLOCK: MEDIA_BLOCK_NONE})
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert registry.async_get_device_by_identifier(icmp_id, ENTRY_ID) is None
    assert not _exists(hass, "button", "icmp_clear")
    assert registry.async_get_device_by_identifier((DOMAIN, ENTRY_ID), ENTRY_ID) is not None


async def test_mac_address_replaced(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """A projector has one network card, so a new MAC address replaces the old one."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_MAC: MAC}
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    new_mac = "00:0d:0a:65:43:21"
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_MAC: new_mac}
    )
    await hass.async_block_till_done()
    connections = _projector_device(hass).connections
    assert (dr.CONNECTION_NETWORK_MAC, new_mac) in connections
    assert (dr.CONNECTION_NETWORK_MAC, MAC) not in connections


async def test_mac_address_owned_by_another_device(
    hass: HomeAssistant,
    projector: FakeProjector,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A MAC address another device holds is left off, without failing the setup."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_MAC: MAC}
    )
    with patch.object(
        dr.DeviceRegistry,
        "async_update_device",
        side_effect=dr.DeviceConnectionCollisionError(
            {(dr.CONNECTION_NETWORK_MAC, MAC)}, SimpleNamespace(id="router")
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert "already registered to another device" in caplog.text
    assert MAC not in caplog.text


async def test_background_discovery_knows_hostnames(
    hass: HomeAssistant, projector: FakeProjector, background_lookups: SimpleNamespace
) -> None:
    """A projector set up by hostname is not offered again under its IP address."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="DP2K-6E",
        entry_id=ENTRY_ID,
        data={**ENTRY_DATA, "host": "dp2k-6e.local"},
    )
    background_lookups.discover.return_value = [DiscoveredProjector(host="192.0.2.30")]
    with patch("custom_components.barco_projector.async_resolve_host", return_value="192.0.2.30"):
        await _setup(hass, entry)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []


async def test_follow_up_polls_after_a_command(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """After a command the projector is polled again, so the new state shows quickly."""
    await _setup(hass, mock_config_entry)
    await hass.services.async_call(
        "media_player",
        "turn_on",
        {ATTR_ENTITY_ID: _entity_id(hass, "media_player", "projector")},
        blocking=True,
    )
    projector.lamp = True
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3))
    await hass.async_block_till_done()
    assert _state(hass, "binary_sensor", "lamp") == STATE_ON


async def test_unexpected_answer(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """A malformed answer fails the poll with a translated message."""
    await _setup(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.coordinator
    with patch.object(projector, "async_get_lamp", side_effect=BarcoProtocolError("garbage")):
        await _refresh(hass, mock_config_entry)
    assert not coordinator.last_update_success
    assert str(coordinator.last_exception) == "The projector sent an unexpected answer: garbage"
    assert _state(hass, "binary_sensor", "lamp") == STATE_UNAVAILABLE


async def test_never_answered_message(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """A projector that never answered keeps the entry waiting with a clear reason."""
    projector.online = False
    await _setup(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.reason is not None
    assert "has not answered yet" in mock_config_entry.reason
