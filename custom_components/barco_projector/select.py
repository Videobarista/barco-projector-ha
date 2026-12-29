"""Select entities for the Barco Cinema Projector integration."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import BarcoConfigEntry
from .entity import BarcoProjectorEntity
from .errors import command_failed, invalid_input
from .protocol import BarcoError, BarcoInvalidInput

# Commands go out one at a time over a blocking protocol; the client queues them.
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BarcoConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the macro select."""
    async_add_entities([BarcoMacroSelect(entry.runtime_data.coordinator, entry)])


class BarcoMacroSelect(BarcoProjectorEntity, SelectEntity):
    """The macros on the projector keypad, as a dropdown.

    The Barco protocol has no command to pick an input or a format directly:
    source, aspect ratio, lens position and processing all live inside a macro.
    Running a macro is therefore the way to switch between HDMI, DVI, SDI and
    the media block.
    """

    _attr_translation_key = "macro"

    def __init__(self, coordinator, entry) -> None:
        """Initialise the macro select."""
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_macro"

    @property
    def options(self) -> list[str]:
        """Return the macros bound to the keypad buttons."""
        return self.coordinator.data.macros

    @property
    def current_option(self) -> str | None:
        """Return the last executed macro, if it is one of the options."""
        last = self.coordinator.data.last_macro
        if last and last in self.coordinator.data.macros:
            return last
        return None

    async def async_select_option(self, option: str) -> None:
        """Execute the selected macro."""
        try:
            await self.coordinator.projector.async_execute_macro(option)
        except BarcoInvalidInput as err:
            raise invalid_input("macro_invalid", err, macro=option) from err
        except BarcoError as err:
            raise command_failed("macro_failed", err, macro=option) from err
        self.coordinator.async_schedule_followups()
