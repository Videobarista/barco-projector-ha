"""Media player entities for the Barco Cinema Projector integration."""

from __future__ import annotations

import logging

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import BarcoConfigEntry
from .entity import BarcoMediaBlockEntity, BarcoProjectorEntity
from .icmp import IcmpError, IcmpInvalidInput, normalise_gpio_mask, quote
from .protocol import BarcoError, BarcoInvalidInput, parse_hex

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BarcoConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the media players."""
    data = entry.runtime_data
    entities: list[MediaPlayerEntity] = [BarcoProjectorMediaPlayer(data.coordinator, entry)]
    if data.icmp is not None:
        entities.append(BarcoIcmpMediaPlayer(data.icmp, entry))
    async_add_entities(entities)


class BarcoProjectorMediaPlayer(BarcoProjectorEntity, MediaPlayerEntity):
    """The projector itself: power, and macros as sources."""

    _attr_name = None
    _attr_device_class = MediaPlayerDeviceClass.TV
    _attr_supported_features = (
        MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.SELECT_SOURCE
    )

    def __init__(self, coordinator, entry) -> None:
        """Initialise the projector media player."""
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_projector"

    @property
    def state(self) -> MediaPlayerState | None:
        """Return on when the light source is running.

        A projector in sleep mode is off as well; the sleep mode switch tells the
        two apart. Home Assistant 2026.12 removed the media player standby state.
        """
        lamp = self.coordinator.data.lamp
        if lamp is None:
            return None
        if lamp:
            return MediaPlayerState.ON
        return MediaPlayerState.OFF

    @property
    def source_list(self) -> list[str] | None:
        """Return the macros stored on the projector keypad."""
        return self.coordinator.data.macros or None

    @property
    def source(self) -> str | None:
        """Return the macro that was executed last."""
        return self.coordinator.data.last_macro

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Expose the raw dowser position next to the state."""
        return {"dowser": self.coordinator.data.shutter}

    async def async_turn_on(self) -> None:
        """Wake the projector if needed and ignite the light source."""
        try:
            if self.coordinator.data.sleep:
                await self.coordinator.projector.async_set_sleep(False)
            await self.coordinator.projector.async_set_lamp(True)
        except BarcoError as err:
            raise HomeAssistantError(f"Turning the projector on failed: {err}") from err
        self.coordinator.async_schedule_followups()

    async def async_turn_off(self) -> None:
        """Extinguish the light source."""
        try:
            await self.coordinator.projector.async_set_lamp(False)
        except BarcoError as err:
            raise HomeAssistantError(f"Turning the projector off failed: {err}") from err
        self.coordinator.async_schedule_followups()

    async def async_select_source(self, source: str) -> None:
        """Execute the macro with this name."""
        await self.async_execute_macro(source)

    async def async_execute_macro(self, macro: str) -> None:
        """Execute a macro by name (also exposed as a service)."""
        try:
            await self.coordinator.projector.async_execute_macro(macro)
        except BarcoInvalidInput as err:
            raise ServiceValidationError(f"Macro '{macro}' cannot be sent: {err}") from err
        except BarcoError as err:
            raise HomeAssistantError(f"Macro '{macro}' failed: {err}") from err
        self.coordinator.async_schedule_followups()

    async def async_send_raw(self, command: str, data: str = "") -> None:
        """Send an arbitrary Barco command (service)."""
        try:
            command_bytes = parse_hex(command)
            data_bytes = parse_hex(data) if data else b""
            await self.coordinator.projector.async_send_raw(command_bytes, data_bytes)
        except BarcoInvalidInput as err:
            raise ServiceValidationError(f"Raw command cannot be sent: {err}") from err
        except BarcoError as err:
            raise HomeAssistantError(f"Raw command failed: {err}") from err
        self.coordinator.async_schedule_followups()

    async def async_send_automation(self, command: str) -> None:
        """Reject automation commands on the projector entity."""
        raise HomeAssistantError("send_automation only works on the ICMP media player entity")

    async def async_gpio_pulse(self, output: int, duration: int, direction: str) -> None:
        """Reject GPIO commands on the projector entity."""
        raise HomeAssistantError("GPIO services only work on the ICMP entity")

    async def async_gpio_set(self, mask: str) -> None:
        """Reject GPIO commands on the projector entity."""
        raise HomeAssistantError("GPIO services only work on the ICMP entity")


class BarcoIcmpMediaPlayer(BarcoMediaBlockEntity, MediaPlayerEntity):
    """The ICMP player; optimistic because the protocol reports no status."""

    _attr_name = None
    _attr_device_class = MediaPlayerDeviceClass.RECEIVER
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.NEXT_TRACK
        | MediaPlayerEntityFeature.PREVIOUS_TRACK
    )

    def __init__(self, icmp, entry) -> None:
        """Initialise the ICMP media player."""
        super().__init__(icmp, entry)
        self._attr_unique_id = f"{entry.entry_id}_icmp_player"
        self._attr_state = MediaPlayerState.IDLE

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Make the optimistic nature of this entity visible."""
        return {"state_is_optimistic": True}

    async def _send(self, action: str, *params: str) -> None:
        try:
            await self._icmp.async_player(action, *params)
        except IcmpError as err:
            self._attr_available = False
            self.async_write_ha_state()
            raise HomeAssistantError(f"ICMP command '{action}' failed: {err}") from err
        self._attr_available = True

    async def async_media_play(self) -> None:
        """Start playback, or resume when the player was paused."""
        action = "Resume" if self._attr_state == MediaPlayerState.PAUSED else "Play"
        await self._send(action)
        self._attr_state = MediaPlayerState.PLAYING
        self.async_write_ha_state()

    async def async_media_pause(self) -> None:
        """Pause playback."""
        await self._send("Pause")
        self._attr_state = MediaPlayerState.PAUSED
        self.async_write_ha_state()

    async def async_media_stop(self) -> None:
        """Stop playback."""
        await self._send("Stop")
        self._attr_state = MediaPlayerState.IDLE
        self.async_write_ha_state()

    async def async_media_next_track(self) -> None:
        """Jump to the next clip."""
        await self._send("Next")

    async def async_media_previous_track(self) -> None:
        """Jump to the previous clip."""
        await self._send("Previous")

    async def async_send_automation(self, command: str) -> None:
        """Send a raw automation command (service)."""
        try:
            await self._icmp.async_send(command)
        except IcmpInvalidInput as err:
            raise ServiceValidationError(f"Automation command cannot be sent: {err}") from err
        except IcmpError as err:
            raise HomeAssistantError(f"Automation command failed: {err}") from err

    async def async_gpio_pulse(self, output: int, duration: int, direction: str) -> None:
        """Pulse a GPIO output (service)."""
        action = "Pulse Up" if direction == "up" else "Pulse Down"
        try:
            await self._icmp.async_gpio(action, str(output), str(duration))
        except IcmpError as err:
            raise HomeAssistantError(f"GPIO pulse failed: {err}") from err

    async def async_gpio_set(self, mask: str) -> None:
        """Set GPIO outputs, e.g. ``1=Up,2=Down`` (service)."""
        try:
            await self._icmp.async_gpio("Set Outputs", quote(normalise_gpio_mask(mask)))
        except IcmpInvalidInput as err:
            raise ServiceValidationError(f"GPIO outputs cannot be set: {err}") from err
        except IcmpError as err:
            raise HomeAssistantError(f"GPIO set failed: {err}") from err

    async def async_execute_macro(self, macro: str) -> None:
        """Execute a projector macro through the ICMP (service)."""
        try:
            await self._icmp.async_projector("Execute Macro", quote(macro))
        except IcmpInvalidInput as err:
            raise ServiceValidationError(f"Macro '{macro}' cannot be sent: {err}") from err
        except IcmpError as err:
            raise HomeAssistantError(f"Macro '{macro}' failed: {err}") from err

    async def async_send_raw(self, command: str, data: str = "") -> None:
        """Reject binary projector commands on the ICMP entity."""
        raise HomeAssistantError("send_raw only works on the projector media player")
