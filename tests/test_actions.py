"""Tests for the entity actions: permissions, failures and translated errors."""

from __future__ import annotations

from typing import Any

import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.barco_projector.const import DOMAIN
from custom_components.barco_projector.icmp import IcmpConnectionError
from custom_components.barco_projector.protocol import BarcoConnectionError
from homeassistant.auth.models import User
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers import entity_registry as er

from .conftest import ENTRY_ID, ICMP_ENTRY_DATA, MACROS, FakeIcmp, FakeProjector

OFFLINE = BarcoConnectionError("cannot connect to 192.0.2.10:43728: [Errno 113]")
ICMP_OFFLINE = IcmpConnectionError("cannot connect to 192.0.2.10:43748: [Errno 113]")


def _entity_id(hass: HomeAssistant, platform: str, key: str) -> str:
    """Look an entity up by its unique ID."""
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{ENTRY_ID}_{key}")
    assert entity_id is not None, f"{platform} {key} was not created"
    return entity_id


async def _setup(hass: HomeAssistant, data: dict[str, Any] | None = None) -> MockConfigEntry:
    """Set up the projector, with the ICMP unless other data is given."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="DP2K-6E",
        entry_id=ENTRY_ID,
        data=dict(data or ICMP_ENTRY_DATA),
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _call(
    hass: HomeAssistant, domain: str, service: str, entity_id: str, **data: Any
) -> None:
    """Call an action on one entity and wait for it."""
    await hass.services.async_call(
        domain, service, {ATTR_ENTITY_ID: entity_id, **data}, blocking=True
    )


async def test_raw_actions_are_admin_only(
    hass: HomeAssistant,
    projector: FakeProjector,
    icmp: FakeIcmp,
    hass_admin_user: User,
) -> None:
    """Raw commands reach every setting, so only administrators may send them."""
    await _setup(hass)
    projector_player = _entity_id(hass, "media_player", "projector")
    icmp_player = _entity_id(hass, "media_player", "icmp_player")
    # A regular user: allowed to control devices, not an administrator.
    regular = await hass.auth.async_create_user("Regular", group_ids=["system-users"])
    user = Context(user_id=regular.id)

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            "send_raw",
            {ATTR_ENTITY_ID: projector_player, "command": "76 9a"},
            blocking=True,
            context=user,
        )
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            "send_automation",
            {ATTR_ENTITY_ID: icmp_player, "command": "PLAYER.Play"},
            blocking=True,
            context=user,
        )
    projector.async_send_raw.assert_not_awaited()
    icmp.async_send.assert_not_awaited()

    # Administrators can, and the everyday actions stay open to every user.
    await hass.services.async_call(
        DOMAIN,
        "send_raw",
        {ATTR_ENTITY_ID: projector_player, "command": "76 9a"},
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )
    projector.async_send_raw.assert_awaited_once()
    await hass.services.async_call(
        DOMAIN,
        "execute_macro",
        {ATTR_ENTITY_ID: projector_player, "macro": MACROS[0]},
        blocking=True,
        context=user,
    )
    projector.async_execute_macro.assert_awaited_with(MACROS[0])


async def test_turn_on_wakes_a_sleeping_projector(
    hass: HomeAssistant, projector: FakeProjector, icmp: FakeIcmp
) -> None:
    """Turning on a projector in sleep mode wakes it before the lamp is lit."""
    projector.sleep_supported = True
    projector.asleep = True
    await _setup(hass)
    await _call(hass, "media_player", "turn_on", _entity_id(hass, "media_player", "projector"))
    projector.async_set_sleep.assert_awaited_once_with(False)
    projector.async_set_lamp.assert_awaited_once_with(True)


@pytest.mark.parametrize(
    ("domain", "service", "key", "data", "message"),
    [
        ("media_player", "turn_on", "projector", {}, "Turning the projector on failed"),
        ("media_player", "turn_off", "projector", {}, "Turning the projector off failed"),
        ("switch", "turn_off", "dowser", {}, "Moving the dowser failed"),
        ("button", "press", "lens_zoom_in", {}, "The lens command failed"),
        ("select", "select_option", "macro", {"option": MACROS[1]}, f'Macro "{MACROS[1]}"'),
        (DOMAIN, "execute_macro", "projector", {"macro": MACROS[1]}, "failed"),
        (DOMAIN, "send_raw", "projector", {"command": "76 9a"}, "The raw command failed"),
    ],
)
async def test_projector_command_failures(
    hass: HomeAssistant,
    projector: FakeProjector,
    icmp: FakeIcmp,
    domain: str,
    service: str,
    key: str,
    data: dict[str, Any],
    message: str,
) -> None:
    """A command the projector does not take raises a translated error."""
    await _setup(hass)
    platform = "media_player" if domain == DOMAIN else domain
    projector.online = False
    projector.async_lens.side_effect = OFFLINE
    with pytest.raises(HomeAssistantError, match=message):
        await _call(hass, domain, service, _entity_id(hass, platform, key), **data)


async def test_sleep_switch_failure(
    hass: HomeAssistant, projector: FakeProjector, icmp: FakeIcmp
) -> None:
    """Sleep mode that cannot be changed raises a translated error."""
    projector.sleep_supported = True
    await _setup(hass)
    sleep = _entity_id(hass, "switch", "sleep")
    await _call(hass, "switch", "turn_on", sleep)
    projector.async_set_sleep.assert_awaited_with(True)
    await _call(hass, "switch", "turn_off", sleep)
    projector.async_set_sleep.assert_awaited_with(False)

    projector.async_set_sleep.side_effect = OFFLINE
    with pytest.raises(HomeAssistantError, match="Changing sleep mode failed"):
        await _call(hass, "switch", "turn_on", sleep)


async def test_invalid_macro_in_select(
    hass: HomeAssistant, projector: FakeProjector, icmp: FakeIcmp
) -> None:
    """A macro name the protocol cannot carry is refused before it is sent."""
    await _setup(hass)
    projector.macros = ["Café"]
    entry = hass.config_entries.async_get_entry(ENTRY_ID)
    assert entry is not None
    entry.runtime_data.coordinator.data.macros = ["Café"]
    with pytest.raises(ServiceValidationError, match='Macro "Café" cannot be sent'):
        await _call(
            hass, "select", "select_option", _entity_id(hass, "select", "macro"), option="Café"
        )


@pytest.mark.parametrize(
    ("service", "data"),
    [
        ("send_automation", {"command": "PLAYER.Play"}),
        ("gpio_pulse", {"output": 1}),
        ("gpio_set", {"mask": "1=Up"}),
    ],
)
async def test_icmp_actions_on_the_projector(
    hass: HomeAssistant,
    projector: FakeProjector,
    icmp: FakeIcmp,
    hass_admin_user: User,
    service: str,
    data: dict[str, Any],
) -> None:
    """ICMP actions sent to the projector's media player say where they belong."""
    await _setup(hass)
    with pytest.raises(ServiceValidationError, match="only works on the ICMP media player"):
        await hass.services.async_call(
            DOMAIN,
            service,
            {ATTR_ENTITY_ID: _entity_id(hass, "media_player", "projector"), **data},
            blocking=True,
            context=Context(user_id=hass_admin_user.id),
        )


async def test_send_raw_on_the_icmp(
    hass: HomeAssistant, projector: FakeProjector, icmp: FakeIcmp
) -> None:
    """A raw projector command sent to the ICMP player says where it belongs."""
    await _setup(hass)
    with pytest.raises(ServiceValidationError, match="only works on the projector media player"):
        await _call(
            hass,
            DOMAIN,
            "send_raw",
            _entity_id(hass, "media_player", "icmp_player"),
            command="76 9a",
        )


async def test_icmp_player_controls(
    hass: HomeAssistant, projector: FakeProjector, icmp: FakeIcmp
) -> None:
    """The ICMP player sends pause, stop and the track buttons."""
    await _setup(hass)
    player = _entity_id(hass, "media_player", "icmp_player")
    await _call(hass, "media_player", "media_pause", player)
    assert hass.states.get(player).state == "paused"
    await _call(hass, "media_player", "media_stop", player)
    assert hass.states.get(player).state == "idle"
    await _call(hass, "media_player", "media_next_track", player)
    await _call(hass, "media_player", "media_previous_track", player)
    sent = [call.args[0] for call in icmp.async_player.await_args_list]
    assert sent == ["Pause", "Stop", "Next", "Previous"]


async def test_icmp_player_goes_unavailable_on_failure(
    hass: HomeAssistant, projector: FakeProjector, icmp: FakeIcmp
) -> None:
    """An ICMP that stops answering makes its player unavailable until it answers."""
    await _setup(hass)
    player = _entity_id(hass, "media_player", "icmp_player")
    icmp.async_player.side_effect = ICMP_OFFLINE
    with pytest.raises(HomeAssistantError, match='ICMP command "Play" failed'):
        await _call(hass, "media_player", "media_play", player)
    assert hass.states.get(player).state == "unavailable"

    icmp.async_player.side_effect = None
    await hass.config_entries.async_reload(ENTRY_ID)
    await hass.async_block_till_done()
    await _call(hass, "media_player", "media_play", player)
    assert hass.states.get(player).state == "playing"


@pytest.mark.parametrize(
    ("service", "data", "mock", "message"),
    [
        ("send_automation", {"command": "PLAYER.Play"}, "async_send", "automation command failed"),
        ("gpio_pulse", {"output": 2, "direction": "down"}, "async_gpio", "GPIO command failed"),
        ("gpio_set", {"mask": "1=Up"}, "async_gpio", "GPIO command failed"),
        ("execute_macro", {"macro": "DCI 185"}, "async_projector", 'Macro "DCI 185" failed'),
    ],
)
async def test_icmp_action_failures(
    hass: HomeAssistant,
    projector: FakeProjector,
    icmp: FakeIcmp,
    hass_admin_user: User,
    service: str,
    data: dict[str, Any],
    mock: str,
    message: str,
) -> None:
    """An ICMP that does not take an action raises a translated error."""
    await _setup(hass)
    getattr(icmp, mock).side_effect = ICMP_OFFLINE
    with pytest.raises(HomeAssistantError, match=message):
        await hass.services.async_call(
            DOMAIN,
            service,
            {ATTR_ENTITY_ID: _entity_id(hass, "media_player", "icmp_player"), **data},
            blocking=True,
            context=Context(user_id=hass_admin_user.id),
        )


async def test_icmp_button_and_switch_failures(
    hass: HomeAssistant, projector: FakeProjector, icmp: FakeIcmp
) -> None:
    """ICMP buttons and switches raise a translated error and keep their state."""
    await _setup(hass)
    repeat = _entity_id(hass, "switch", "icmp_repeat")
    await _call(hass, "switch", "turn_on", repeat)
    assert hass.states.get(repeat).state == STATE_ON
    await _call(hass, "switch", "turn_off", repeat)
    assert hass.states.get(repeat).state == STATE_OFF

    icmp.async_player.side_effect = ICMP_OFFLINE
    with pytest.raises(HomeAssistantError, match='ICMP command "Clear" failed'):
        await _call(hass, "button", "press", _entity_id(hass, "button", "icmp_clear"))
    with pytest.raises(HomeAssistantError, match='ICMP command "Enable Repeat" failed'):
        await _call(hass, "switch", "turn_on", repeat)
    assert hass.states.get(repeat).state == STATE_OFF
