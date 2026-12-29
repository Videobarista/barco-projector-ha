"""Config flow for the Barco Cinema Projector integration."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import (
    CONF_DEVICE,
    CONF_HOST,
    CONF_MAC,
    CONF_MODEL,
    CONF_NAME,
    CONF_PORT,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.helpers.typing import DiscoveryInfoType

from .const import (
    CONF_MEDIA_BLOCK,
    CONF_MEDIA_BLOCK_HOST,
    CONF_MEDIA_BLOCK_PORT,
    CONF_SCAN_INTERVAL_SECONDS,
    DEFAULT_ICMP_PORT,
    DEFAULT_NAME,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DISCOVERY_HOSTNAME,
    DOMAIN,
    MANUAL_ENTRY,
    MAX_SCAN_INTERVAL,
    MEDIA_BLOCK_ICMP,
    MEDIA_BLOCK_NONE,
    MIN_SCAN_INTERVAL,
    PORT_SERIES_1,
)
from .discovery import MAX_FIELD_LENGTH, DiscoveredProjector, async_discover, async_discover_model
from .icmp import IcmpClient, IcmpError
from .protocol import BarcoClient, BarcoError, BarcoProjector, clean_text
from .validation import is_ip_address, is_valid_host, normalise_mac

MEDIA_BLOCK_OPTIONS = [MEDIA_BLOCK_NONE, MEDIA_BLOCK_ICMP]

PORT_SELECTOR = NumberSelector(
    NumberSelectorConfig(min=1, max=65535, step=1, mode=NumberSelectorMode.BOX)
)

MEDIA_BLOCK_SELECTOR = SelectSelector(
    SelectSelectorConfig(
        options=MEDIA_BLOCK_OPTIONS,
        translation_key="media_block",
        mode=SelectSelectorMode.DROPDOWN,
    )
)


def _manual_schema(defaults: dict[str, Any]) -> vol.Schema:
    """Return the schema of the manual entry form."""
    return vol.Schema(
        {
            vol.Required(CONF_NAME, default=defaults.get(CONF_NAME, DEFAULT_NAME)): TextSelector(),
            vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, "")): TextSelector(),
            vol.Required(CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_PORT)): PORT_SELECTOR,
            vol.Required(
                CONF_MEDIA_BLOCK, default=defaults.get(CONF_MEDIA_BLOCK, MEDIA_BLOCK_NONE)
            ): MEDIA_BLOCK_SELECTOR,
        }
    )


def _media_block_schema(defaults: dict[str, Any]) -> vol.Schema:
    """Return the schema of the ICMP form."""
    return vol.Schema(
        {
            vol.Optional(
                CONF_MEDIA_BLOCK_HOST, default=defaults.get(CONF_MEDIA_BLOCK_HOST, "")
            ): TextSelector(),
            vol.Required(
                CONF_MEDIA_BLOCK_PORT,
                default=defaults.get(CONF_MEDIA_BLOCK_PORT, DEFAULT_ICMP_PORT),
            ): PORT_SELECTOR,
        }
    )


async def _async_test_projector(host: str, port: int) -> str | None:
    """Return an error key when the projector cannot be reached."""
    projector = BarcoProjector(BarcoClient(host=host, port=port, timeout=6.0))
    try:
        await projector.async_get_lamp()
    except BarcoError:
        return "cannot_connect"
    finally:
        await projector.async_close()
    return None


async def _async_find_port(host: str) -> int | None:
    """Return the control port the projector at ``host`` answers on, if any.

    Series 2 is tried first, as it is by far the most common.
    """
    for port in (DEFAULT_PORT, PORT_SERIES_1):
        if await _async_test_projector(host, port) is None:
            return port
    return None


async def _async_test_icmp(host: str, port: int) -> str | None:
    """Return an error key when the ICMP cannot be reached."""
    client = IcmpClient(host=host, port=port, timeout=6.0)
    try:
        await client.async_connect()
    except IcmpError:
        return "cannot_connect_icmp"
    finally:
        await client.async_close()
    return None


class BarcoConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the configuration of a projector."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialise the flow."""
        self._data: dict[str, Any] = {}
        self._discovered: list[DiscoveredProjector] = []
        self._selected: DiscoveredProjector | None = None
        self._port = DEFAULT_PORT

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Look for projectors on the network before asking anything."""
        entries = self._async_current_entries(include_ignore=False)
        configured_hosts = {entry.data.get(CONF_HOST) for entry in entries}
        configured_macs = {entry.data[CONF_MAC] for entry in entries if entry.data.get(CONF_MAC)}
        self._discovered = [
            item
            for item in await async_discover(self.hass)
            if item.host not in configured_hosts and item.mac not in configured_macs
        ]
        if self._discovered:
            return await self.async_step_pick()
        return await self.async_step_manual()

    async def async_step_dhcp(self, discovery_info: DhcpServiceInfo) -> ConfigFlowResult:
        """Handle a device Home Assistant saw on the network with a Barco MAC address.

        Barco also uses these MAC addresses for other products, such as ClickShare,
        so the device is only offered when it answers the projector protocol.
        """
        return await self._async_step_discovered(
            discovery_info.ip,
            mac=normalise_mac(discovery_info.macaddress),
            hostname=clean_text(discovery_info.hostname, MAX_FIELD_LENGTH),
            verify=True,
        )

    async def async_step_integration_discovery(
        self, discovery_info: DiscoveryInfoType
    ) -> ConfigFlowResult:
        """Handle a projector that answered the background discovery broadcast."""
        mac = discovery_info.get(CONF_MAC)
        return await self._async_step_discovered(
            str(discovery_info[CONF_HOST]),
            mac=normalise_mac(mac) if mac else None,
            hostname=discovery_info.get(DISCOVERY_HOSTNAME),
            model=discovery_info.get(CONF_MODEL),
            verify=False,
        )

    async def _async_step_discovered(
        self,
        host: str,
        *,
        mac: str | None,
        hostname: str | None = None,
        model: str | None = None,
        verify: bool,
    ) -> ConfigFlowResult:
        """Offer a discovered projector, unless it is set up already.

        ``verify`` means the device has not proven to be a projector yet, so it has
        to answer the projector protocol before it is offered. The form that
        follows is the manual one, filled in with what was found, so the user
        confirms the projector before it is added.
        """
        if not is_valid_host(host):
            return self.async_abort(reason="not_barco_projector")
        if (entry := self._async_configured_entry(host, mac)) is not None:
            await self._async_update_configured(entry, host, mac, follow=verify)
            return self.async_abort(reason="already_configured")

        await self.async_set_unique_id(f"{host}:{DEFAULT_PORT}")
        self._abort_if_unique_id_configured()
        if verify:
            port = await _async_find_port(host)
            if port is None:
                return self.async_abort(reason="not_barco_projector")
            if port != DEFAULT_PORT:
                await self.async_set_unique_id(f"{host}:{port}")
                self._abort_if_unique_id_configured()
            self._port = port
            model = model or await async_discover_model(self.hass, host)

        self._selected = DiscoveredProjector(host=host, hostname=hostname, model=model, mac=mac)
        self._discovered = [self._selected]
        self.context["title_placeholders"] = {"name": self._selected.label}
        return await self.async_step_manual()

    @callback
    def _async_configured_entry(self, host: str, mac: str | None) -> ConfigEntry | None:
        """Return the entry of a projector with this MAC address or IP address."""
        entries = self._async_current_entries(include_ignore=False)
        if mac:
            for entry in entries:
                if entry.data.get(CONF_MAC) == mac:
                    return entry
        for entry in entries:
            if entry.data.get(CONF_HOST) == host:
                return entry
        return None

    async def _async_update_configured(
        self, entry: ConfigEntry, host: str, mac: str | None, *, follow: bool
    ) -> None:
        """Bring a configured projector up to date with what was discovered.

        A projector that did not know its MAC address learns it. One that shows up
        with its MAC address on a new IP address got a new address from DHCP, and
        its entry follows it when ``follow`` is set and the new address answers the
        projector protocol. A hostname entered by the user is never replaced.
        """
        current = entry.data.get(CONF_HOST)
        if current == host:
            if mac and not entry.data.get(CONF_MAC):
                self.hass.config_entries.async_update_entry(
                    entry, data={**entry.data, CONF_MAC: mac}
                )
            return
        if not follow or not current or not is_ip_address(current):
            return
        port = int(entry.data.get(CONF_PORT, DEFAULT_PORT))
        if await _async_test_projector(host, port) is not None:
            return
        self.hass.config_entries.async_update_entry(
            entry, unique_id=f"{host}:{port}", data={**entry.data, CONF_HOST: host}
        )

    async def async_step_pick(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Let the user pick one of the discovered projectors."""
        if user_input is not None:
            choice = user_input[CONF_DEVICE]
            self._selected = next((item for item in self._discovered if item.host == choice), None)
            return await self.async_step_manual()

        options = [SelectOptionDict(value=item.host, label=item.label) for item in self._discovered]
        options.append(SelectOptionDict(value=MANUAL_ENTRY, label="Other - enter an address"))
        return self.async_show_form(
            step_id="pick",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_DEVICE, default=options[0]["value"]): SelectSelector(
                        SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST)
                    )
                }
            ),
        )

    async def async_step_manual(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the projector connection details."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            port = int(user_input[CONF_PORT])
            if not is_valid_host(host):
                errors[CONF_HOST] = "invalid_host"
            else:
                await self.async_set_unique_id(f"{host}:{port}")
                self._abort_if_unique_id_configured()
                if error := await _async_test_projector(host, port):
                    errors["base"] = error
            if not errors:
                self._data = {
                    CONF_NAME: user_input[CONF_NAME],
                    CONF_HOST: host,
                    CONF_PORT: port,
                    CONF_MEDIA_BLOCK: user_input[CONF_MEDIA_BLOCK],
                }
                if found := self._found_at(host):
                    if found.model:
                        self._data[CONF_MODEL] = found.model
                    if found.mac:
                        self._data[CONF_MAC] = found.mac
                if user_input[CONF_MEDIA_BLOCK] == MEDIA_BLOCK_ICMP:
                    return await self.async_step_media_block()
                return self.async_create_entry(title=user_input[CONF_NAME], data=self._data)

        return self.async_show_form(
            step_id="manual",
            data_schema=_manual_schema(user_input or self._defaults()),
            errors=errors,
        )

    async def async_step_media_block(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the ICMP automation connection details."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = (user_input.get(CONF_MEDIA_BLOCK_HOST) or "").strip()
            port = int(user_input[CONF_MEDIA_BLOCK_PORT])
            if host and not is_valid_host(host):
                errors[CONF_MEDIA_BLOCK_HOST] = "invalid_host"
            elif error := await _async_test_icmp(host or self._data[CONF_HOST], port):
                errors["base"] = error
            if not errors:
                self._data[CONF_MEDIA_BLOCK_HOST] = host
                self._data[CONF_MEDIA_BLOCK_PORT] = port
                return self.async_create_entry(title=self._data[CONF_NAME], data=self._data)

        return self.async_show_form(
            step_id="media_block",
            data_schema=_media_block_schema(user_input or {}),
            errors=errors,
        )

    def _defaults(self) -> dict[str, Any]:
        """Prefill the manual form with what discovery found."""
        if self._selected is None:
            return {}
        return {
            CONF_NAME: self._selected.model or self._selected.hostname or DEFAULT_NAME,
            CONF_HOST: self._selected.host,
            CONF_PORT: self._port,
        }

    def _found_at(self, host: str) -> DiscoveredProjector | None:
        """Return what discovery found at this address, if anything."""
        for item in self._discovered:
            if item.host == host:
                return item
        return None

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address or port of a projector that is set up already."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            port = int(user_input[CONF_PORT])
            unique_id = f"{host}:{port}"
            if not is_valid_host(host):
                errors[CONF_HOST] = "invalid_host"
            elif any(
                other.unique_id == unique_id and other.entry_id != entry.entry_id
                for other in self._async_current_entries(include_ignore=False)
            ):
                return self.async_abort(reason="already_configured")
            elif error := await _async_test_projector(host, port):
                errors["base"] = error
            if not errors:
                data = {**entry.data, CONF_HOST: host, CONF_PORT: port}
                if host != entry.data.get(CONF_HOST):
                    # Another address may be another projector, so its MAC address
                    # is learned again rather than carried over.
                    data.pop(CONF_MAC, None)
                return self.async_update_reload_and_abort(entry, unique_id=unique_id, data=data)

        current = {**entry.data, **(user_input or {})}
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST, default=current.get(CONF_HOST, "")): TextSelector(),
                    vol.Required(
                        CONF_PORT, default=current.get(CONF_PORT, DEFAULT_PORT)
                    ): PORT_SELECTOR,
                }
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return BarcoOptionsFlow()


class BarcoOptionsFlow(OptionsFlow):
    """Handle the options of an existing entry."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage the options."""
        current = {**self.config_entry.data, **self.config_entry.options}
        errors: dict[str, str] = {}

        if user_input is not None:
            media_block = user_input[CONF_MEDIA_BLOCK]
            icmp_host = (user_input.get(CONF_MEDIA_BLOCK_HOST) or "").strip()
            icmp_port = int(user_input[CONF_MEDIA_BLOCK_PORT])

            if icmp_host and not is_valid_host(icmp_host):
                errors[CONF_MEDIA_BLOCK_HOST] = "invalid_host"
            elif media_block == MEDIA_BLOCK_ICMP and (
                # Not every projector holds an ICMP, so check before saving
                # instead of creating entities that can only fail.
                error := await _async_test_icmp(icmp_host or current[CONF_HOST], icmp_port)
            ):
                errors["base"] = error
            if not errors:
                options = {
                    CONF_SCAN_INTERVAL_SECONDS: int(user_input[CONF_SCAN_INTERVAL_SECONDS]),
                    CONF_MEDIA_BLOCK: media_block,
                    CONF_MEDIA_BLOCK_HOST: icmp_host,
                    CONF_MEDIA_BLOCK_PORT: icmp_port,
                }
                await self._async_fill_in_model(options)
                return self.async_create_entry(data=options)

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SCAN_INTERVAL_SECONDS,
                    default=current.get(CONF_SCAN_INTERVAL_SECONDS, DEFAULT_SCAN_INTERVAL),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_SCAN_INTERVAL,
                        max=MAX_SCAN_INTERVAL,
                        step=1,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="s",
                    )
                ),
                vol.Required(
                    CONF_MEDIA_BLOCK,
                    default=current.get(CONF_MEDIA_BLOCK, MEDIA_BLOCK_NONE),
                ): MEDIA_BLOCK_SELECTOR,
                vol.Optional(
                    CONF_MEDIA_BLOCK_HOST,
                    default=current.get(CONF_MEDIA_BLOCK_HOST, ""),
                ): TextSelector(),
                vol.Required(
                    CONF_MEDIA_BLOCK_PORT,
                    default=current.get(CONF_MEDIA_BLOCK_PORT, DEFAULT_ICMP_PORT),
                ): PORT_SELECTOR,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)

    async def _async_fill_in_model(self, options: dict[str, Any]) -> None:
        """Look the model up once for entries created before discovery existed.

        Data and options are written in one update, so the entry reloads once.
        """
        entry = self.config_entry
        if entry.data.get(CONF_MODEL):
            return
        model = await async_discover_model(self.hass, entry.data[CONF_HOST])
        if model:
            self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_MODEL: model}, options=options
            )
