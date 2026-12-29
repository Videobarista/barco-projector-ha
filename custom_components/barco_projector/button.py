"""Button entities for the Barco Cinema Projector integration."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import BarcoConfigEntry
from .entity import BarcoMediaBlockEntity, BarcoProjectorEntity
from .errors import command_failed
from .icmp import IcmpError
from .protocol import (
    CMD_LENS_FOCUS,
    CMD_LENS_SHIFT,
    CMD_LENS_ZOOM,
    LENS_FOCUS_FAR,
    LENS_FOCUS_NEAR,
    LENS_SHIFT_DOWN,
    LENS_SHIFT_LEFT,
    LENS_SHIFT_RIGHT,
    LENS_SHIFT_UP,
    LENS_ZOOM_IN,
    LENS_ZOOM_OUT,
    BarcoError,
)

# Commands go out one at a time over a blocking protocol; the clients queue them.
PARALLEL_UPDATES = 1

# The translation keys start with "lens_" so the buttons sort together on the
# device page, which groups entities by category and then by name. Their icons are
# in icons.json.
LENS_BUTTONS: tuple[tuple[str, bytes, int], ...] = (
    ("lens_focus_near", CMD_LENS_FOCUS, LENS_FOCUS_NEAR),
    ("lens_focus_far", CMD_LENS_FOCUS, LENS_FOCUS_FAR),
    ("lens_zoom_in", CMD_LENS_ZOOM, LENS_ZOOM_IN),
    ("lens_zoom_out", CMD_LENS_ZOOM, LENS_ZOOM_OUT),
    ("lens_shift_up", CMD_LENS_SHIFT, LENS_SHIFT_UP),
    ("lens_shift_down", CMD_LENS_SHIFT, LENS_SHIFT_DOWN),
    ("lens_shift_left", CMD_LENS_SHIFT, LENS_SHIFT_LEFT),
    ("lens_shift_right", CMD_LENS_SHIFT, LENS_SHIFT_RIGHT),
)

ICMP_BUTTONS: tuple[tuple[str, str], ...] = (
    ("icmp_play_scheduled_show", "Play Scheduled Show"),
    ("icmp_emergency_stop", "Emergency Stop"),
    ("icmp_jump_to_clip_end", "Jump To Clip End"),
    ("icmp_recover", "Recover"),
    ("icmp_recover_and_play", "Recover And Play"),
    ("icmp_ignore_recovery", "Ignore Recovery"),
    ("icmp_clear", "Clear"),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BarcoConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the buttons."""
    data = entry.runtime_data
    entities: list[ButtonEntity] = [
        BarcoLensButton(data.coordinator, entry, key, command, direction)
        for key, command, direction in LENS_BUTTONS
    ]
    if data.icmp is not None:
        entities.extend(
            IcmpActionButton(data.icmp, entry, key, action) for key, action in ICMP_BUTTONS
        )
    async_add_entities(entities)


class BarcoLensButton(BarcoProjectorEntity, ButtonEntity):
    """One step of lens focus, zoom or shift."""

    def __init__(self, coordinator, entry, key, command, direction) -> None:
        """Initialise the lens button."""
        super().__init__(coordinator, entry)
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._command = command
        self._direction = direction

    async def async_press(self) -> None:
        """Send one lens step."""
        try:
            await self.coordinator.projector.async_lens(self._command, self._direction)
        except BarcoError as err:
            raise command_failed("lens_failed", err) from err


class IcmpActionButton(BarcoMediaBlockEntity, ButtonEntity):
    """A one-shot PLAYER action on the ICMP."""

    def __init__(self, icmp, entry, key: str, action: str) -> None:
        """Initialise the ICMP button."""
        super().__init__(icmp, entry)
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._action = action

    async def async_press(self) -> None:
        """Send the action."""
        try:
            await self._icmp.async_player(self._action)
        except IcmpError as err:
            raise command_failed("icmp_command_failed", err, action=self._action) from err
