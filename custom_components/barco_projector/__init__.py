"""The Barco Cinema Projector integration."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import logging
from typing import Any

import voluptuous as vol

from homeassistant.components.media_player import DOMAIN as MEDIA_PLAYER_DOMAIN
from homeassistant.config_entries import SOURCE_INTEGRATION_DISCOVERY, ConfigEntry
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_PORT, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    discovery_flow,
    service,
)
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .const import (
    ATTR_COMMAND,
    ATTR_DATA,
    ATTR_DIRECTION,
    ATTR_DURATION,
    ATTR_MACRO,
    ATTR_MASK,
    ATTR_OUTPUT,
    CONF_MEDIA_BLOCK,
    CONF_MEDIA_BLOCK_HOST,
    CONF_MEDIA_BLOCK_PORT,
    CONF_SCAN_INTERVAL_SECONDS,
    DEFAULT_ICMP_PORT,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DISCOVERY_INTERVAL,
    DOMAIN,
    MEDIA_BLOCK_ICMP,
    MEDIA_BLOCK_NONE,
    SERVICE_EXECUTE_MACRO,
    SERVICE_GPIO_PULSE,
    SERVICE_GPIO_SET,
    SERVICE_SEND_AUTOMATION,
    SERVICE_SEND_RAW,
    STORAGE_VERSION,
)
from .coordinator import BarcoCoordinator, async_remove_unsupported_entities, storage_key
from .discovery import async_discover
from .entity import projector_device_fields
from .icmp import IcmpClient
from .mac_address import async_lookup_mac, async_resolve_host
from .protocol import BarcoClient, BarcoProjector
from .validation import is_ip_address

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.MEDIA_PLAYER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass
class BarcoRuntimeData:
    """Objects shared between the platforms of one config entry."""

    coordinator: BarcoCoordinator
    icmp: IcmpClient | None
    projector_device_id: str | None = None
    # The settings the entry was set up with, to tell a real change from a learned
    # MAC address, which needs no reload.
    settings: dict[str, Any] = field(default_factory=dict)


type BarcoConfigEntry = ConfigEntry[BarcoRuntimeData]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions, which act on the media players of this integration."""
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_EXECUTE_MACRO,
        entity_domain=MEDIA_PLAYER_DOMAIN,
        schema={vol.Required(ATTR_MACRO): cv.string},
        func="async_execute_macro",
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_SEND_RAW,
        # Raw commands reach every setting of the projector, so only administrators
        # may send them.
        admin_only=True,
        entity_domain=MEDIA_PLAYER_DOMAIN,
        schema={
            vol.Required(ATTR_COMMAND): cv.string,
            vol.Optional(ATTR_DATA, default=""): cv.string,
        },
        func="async_send_raw",
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_SEND_AUTOMATION,
        # The same goes for raw Automation over IP commands to the ICMP.
        admin_only=True,
        entity_domain=MEDIA_PLAYER_DOMAIN,
        schema={vol.Required(ATTR_COMMAND): cv.string},
        func="async_send_automation",
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_GPIO_PULSE,
        entity_domain=MEDIA_PLAYER_DOMAIN,
        schema={
            vol.Required(ATTR_OUTPUT): vol.All(vol.Coerce(int), vol.Range(min=1, max=8)),
            vol.Optional(ATTR_DURATION, default=500): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=60000)
            ),
            vol.Optional(ATTR_DIRECTION, default="up"): vol.In(["up", "down"]),
        },
        func="async_gpio_pulse",
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_GPIO_SET,
        entity_domain=MEDIA_PLAYER_DOMAIN,
        schema={vol.Required(ATTR_MASK): cv.string},
        func="async_gpio_set",
    )
    async_start_background_discovery(hass)
    return True


@callback
def async_start_background_discovery(hass: HomeAssistant) -> None:
    """Repeat the discovery broadcast to offer projectors added to the network later.

    This runs while the integration is loaded, so once at least one projector is
    set up. The first projector is found through DHCP or the setup form instead.
    """

    async def _async_scan(_now: datetime | None = None) -> None:
        configured: set[str] = set()
        for entry in hass.config_entries.async_entries(DOMAIN):
            if not (host := entry.data.get(CONF_HOST)):
                continue
            configured.add(host)
            # A projector entered by hostname answers from its IP address.
            if not is_ip_address(host) and (address := await async_resolve_host(hass, host)):
                configured.add(address)
        for projector in await async_discover(hass):
            if projector.host in configured:
                continue
            discovery_flow.async_create_flow(
                hass,
                DOMAIN,
                context={"source": SOURCE_INTEGRATION_DISCOVERY},
                data=projector.discovery_data(),
            )

    hass.async_create_background_task(_async_scan(), f"{DOMAIN} discovery")
    async_track_time_interval(
        hass, _async_scan, DISCOVERY_INTERVAL, name=f"{DOMAIN} discovery", cancel_on_shutdown=True
    )


async def async_setup_entry(hass: HomeAssistant, entry: BarcoConfigEntry) -> bool:
    """Set up a projector from a config entry.

    A projector that does not answer is set up from what it reported last
    time, with its entities unavailable until it does. Only one that has
    never answered keeps the entry waiting.
    """
    options = {**entry.data, **entry.options}

    client = BarcoClient(
        host=options[CONF_HOST],
        port=options.get(CONF_PORT, DEFAULT_PORT),
    )
    coordinator = BarcoCoordinator(
        hass,
        entry,
        BarcoProjector(client),
        scan_interval=options.get(CONF_SCAN_INTERVAL_SECONDS, DEFAULT_SCAN_INTERVAL),
    )
    await coordinator.async_load_stored()
    await coordinator.async_config_entry_first_refresh()
    async_remove_unsupported_entities(hass, entry.entry_id, coordinator.unsupported)

    icmp: IcmpClient | None = None
    if options.get(CONF_MEDIA_BLOCK, MEDIA_BLOCK_NONE) == MEDIA_BLOCK_ICMP:
        icmp = IcmpClient(
            host=options.get(CONF_MEDIA_BLOCK_HOST) or options[CONF_HOST],
            port=options.get(CONF_MEDIA_BLOCK_PORT, DEFAULT_ICMP_PORT),
        )

    entry.runtime_data = BarcoRuntimeData(
        coordinator=coordinator, icmp=icmp, settings=_settings(entry)
    )

    # Register the projector before the platforms add entities, so the media
    # block can be linked to it by device id.
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **projector_device_fields(entry)
    )
    entry.runtime_data.projector_device_id = device.id
    async_link_mac_address(hass, entry)
    if icmp is None:
        _async_remove_media_block_device(hass, entry)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(async_update_listener))
    _async_learn_mac_address(hass, entry, coordinator)
    return True


def _settings(entry: BarcoConfigEntry) -> dict[str, Any]:
    """Return the settings the entry runs with; a learned MAC address is not one.

    The title is included, as the device takes its name from it.
    """
    settings = {**entry.data, **entry.options}
    settings.pop(CONF_MAC, None)
    return {"title": entry.title, **settings}


@callback
def async_link_mac_address(hass: HomeAssistant, entry: BarcoConfigEntry) -> None:
    """Show the projector's MAC address on its device page, once it is known.

    Before Home Assistant 2026.12, a MAC address that another integration already
    registered (a router, for instance) cannot be added to this device. The device
    then shows no MAC address; nothing else depends on it.
    """
    mac = entry.data.get(CONF_MAC)
    device_id = entry.runtime_data.projector_device_id
    if not mac or device_id is None:
        return
    registry = dr.async_get(hass)
    device = registry.async_get(device_id)
    if not isinstance(device, dr.DeviceEntry):
        return
    # A projector has one network card: a MAC address learned earlier, for a
    # projector since replaced at the same entry, is replaced rather than kept.
    connections = {
        connection
        for connection in device.connections
        if connection[0] != dr.CONNECTION_NETWORK_MAC
    } | {(dr.CONNECTION_NETWORK_MAC, mac)}
    if connections == device.connections:
        return
    try:
        # Home Assistant 2026.12 deprecated merge_connections: pass the full set.
        registry.async_update_device(device_id, new_connections=connections)
    except dr.DeviceConnectionCollisionError:
        # The error names the other device and the address; neither belongs in a log
        # that may end up in an issue report.
        _LOGGER.info(
            "The MAC address of %s is already registered to another device in Home "
            "Assistant, so it is not shown on the projector device",
            entry.title,
        )


@callback
def _async_remove_media_block_device(hass: HomeAssistant, entry: BarcoConfigEntry) -> None:
    """Remove the ICMP device, with its entities, once the ICMP option is off."""
    registry = dr.async_get(hass)
    identifier = (DOMAIN, f"{entry.entry_id}_icmp")
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        if identifier in device.identifiers:
            _LOGGER.debug("Removing the ICMP device of %s, the option is off", entry.title)
            registry.async_remove_device(device.id)


@callback
def _async_learn_mac_address(
    hass: HomeAssistant, entry: BarcoConfigEntry, coordinator: BarcoCoordinator
) -> None:
    """Look the MAC address up in the ARP cache once the projector has answered.

    Only one lookup is done per start. The address is stored in the entry, which
    the update listener turns into a device connection without a reload.
    """
    if entry.data.get(CONF_MAC):
        return
    started = False

    async def _async_lookup() -> None:
        mac = await async_lookup_mac(hass, entry.data[CONF_HOST])
        if mac is None:
            _LOGGER.debug("No MAC address found for %s in the ARP cache", entry.title)
            return
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_MAC: mac})

    @callback
    def _async_check() -> None:
        nonlocal started
        if started or coordinator.data is None or not coordinator.data.reachable:
            return
        started = True
        entry.async_create_background_task(hass, _async_lookup(), f"{DOMAIN} MAC lookup")

    entry.async_on_unload(coordinator.async_add_listener(_async_check))
    _async_check()


async def async_unload_entry(hass: HomeAssistant, entry: BarcoConfigEntry) -> bool:
    """Unload a config entry.

    The coordinator shuts itself down and closes the projector socket when the
    entry unloads; only the media block connection is closed here.
    """
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok and entry.runtime_data.icmp is not None:
        await entry.runtime_data.icmp.async_close()
    return unload_ok


async def async_update_listener(hass: HomeAssistant, entry: BarcoConfigEntry) -> None:
    """Reload the entry when its settings change.

    A MAC address learned from the network changes no setting, so it is only
    added to the device.
    """
    if _settings(entry) != entry.runtime_data.settings:
        await hass.config_entries.async_reload(entry.entry_id)
        return
    async_link_mac_address(hass, entry)


async def async_remove_entry(hass: HomeAssistant, entry: BarcoConfigEntry) -> None:
    """Forget what the projector reported once its entry is deleted."""
    await Store(hass, STORAGE_VERSION, storage_key(entry.entry_id)).async_remove()
