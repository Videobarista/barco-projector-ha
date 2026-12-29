"""Tests for the Barco Cinema Projector config and options flow."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.barco_projector.const import (
    CONF_MEDIA_BLOCK,
    CONF_MEDIA_BLOCK_HOST,
    CONF_MEDIA_BLOCK_PORT,
    CONF_SCAN_INTERVAL_SECONDS,
    DEFAULT_NAME,
    DOMAIN,
    MANUAL_ENTRY,
    MEDIA_BLOCK_ICMP,
    MEDIA_BLOCK_NONE,
    PORT_SERIES_1,
)
from custom_components.barco_projector.discovery import DiscoveredProjector
from homeassistant.config_entries import (
    SOURCE_DHCP,
    SOURCE_IGNORE,
    SOURCE_INTEGRATION_DISCOVERY,
    SOURCE_USER,
    ConfigFlowResult,
)
from homeassistant.const import (
    CONF_DEVICE,
    CONF_HOST,
    CONF_MAC,
    CONF_MODEL,
    CONF_NAME,
    CONF_PORT,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .conftest import ENTRY_DATA, HOST, MAC, PORT, FakeIcmp, FakeProjector

pytestmark = pytest.mark.usefixtures("mock_setup_entry", "mock_discovery")

USER_INPUT: dict[str, Any] = dict(ENTRY_DATA)
DISCOVERED = DiscoveredProjector(host=HOST, hostname="zaal1", model="DP2K-6E")
OPTIONS_INPUT: dict[str, Any] = {
    CONF_SCAN_INTERVAL_SECONDS: 20,
    CONF_MEDIA_BLOCK: MEDIA_BLOCK_NONE,
    CONF_MEDIA_BLOCK_HOST: "",
    CONF_MEDIA_BLOCK_PORT: 43748,
}


def _default(result: ConfigFlowResult, key: str) -> Any:
    """Return the value a form field is prefilled with."""
    schema = result["data_schema"]
    assert schema is not None
    for marker in schema.schema:
        if marker == key:
            return marker.default()
    raise AssertionError(f"{key} is not on the form")


async def _start(hass: HomeAssistant) -> ConfigFlowResult:
    """Open the user step."""
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})


def _dhcp_info(ip: str = HOST) -> DhcpServiceInfo:
    """Return what Home Assistant reports for a device with a Barco MAC address."""
    return DhcpServiceInfo(ip=ip, hostname="dp2k-6e", macaddress=MAC.replace(":", ""))


async def _dhcp(hass: HomeAssistant, ip: str = HOST) -> ConfigFlowResult:
    """Start a flow the way DHCP discovery does."""
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_DHCP}, data=_dhcp_info(ip)
    )


async def _integration_discovery(
    hass: HomeAssistant, projector: DiscoveredProjector = DISCOVERED
) -> ConfigFlowResult:
    """Start a flow the way the background discovery broadcast does."""
    return await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_INTEGRATION_DISCOVERY},
        data=projector.discovery_data(),
    )


async def test_manual_flow(hass: HomeAssistant, projector: FakeProjector) -> None:
    """Without discovery results the address is entered by hand."""
    result = await _start(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    assert result["errors"] == {}
    assert _default(result, CONF_NAME) == DEFAULT_NAME
    assert _default(result, CONF_PORT) == PORT

    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "DP2K-6E"
    assert result["data"] == USER_INPUT
    assert result["result"].unique_id == f"{HOST}:{PORT}"
    projector.async_close.assert_awaited()


async def test_manual_flow_cannot_connect(hass: HomeAssistant, projector: FakeProjector) -> None:
    """A projector that does not answer shows an error, and the flow recovers."""
    projector.online = False
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert _default(result, CONF_HOST) == HOST

    projector.online = True
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_manual_flow_strips_host(hass: HomeAssistant, projector: FakeProjector) -> None:
    """Spaces around the address do not end up in the entry."""
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_HOST: f"  {HOST} "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_HOST] == HOST


async def test_already_configured(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """The same address and port are not added twice, and are not contacted."""
    mock_config_entry.add_to_hass(hass)
    projector.online = False
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_discovered_projector(
    hass: HomeAssistant, projector: FakeProjector, mock_discovery: AsyncMock
) -> None:
    """Picking a discovered projector prefills the form and stores its model."""
    mock_discovery.return_value = [DISCOVERED]
    result = await _start(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pick"
    assert _default(result, CONF_DEVICE) == HOST

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_DEVICE: HOST})
    assert result["step_id"] == "manual"
    assert _default(result, CONF_NAME) == "DP2K-6E"
    assert _default(result, CONF_HOST) == HOST

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_NAME: "Screen 1"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Screen 1"
    assert result["data"][CONF_MODEL] == "DP2K-6E"


async def test_discovered_without_type(
    hass: HomeAssistant, projector: FakeProjector, mock_discovery: AsyncMock
) -> None:
    """A series 1 projector reports no type, so its hostname becomes the name."""
    mock_discovery.return_value = [DiscoveredProjector(host=HOST, hostname="dp100")]
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_DEVICE: HOST})
    assert _default(result, CONF_NAME) == "dp100"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_MODEL not in result["data"]


async def test_discovered_other_address(
    hass: HomeAssistant, projector: FakeProjector, mock_discovery: AsyncMock
) -> None:
    """The last option of the list leads to an empty form."""
    mock_discovery.return_value = [DISCOVERED]
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE: MANUAL_ENTRY}
    )
    assert result["step_id"] == "manual"
    assert _default(result, CONF_HOST) == ""
    assert _default(result, CONF_NAME) == DEFAULT_NAME

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_HOST: "192.0.2.20"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_MODEL not in result["data"]


async def test_discovery_skips_configured(
    hass: HomeAssistant,
    projector: FakeProjector,
    mock_discovery: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A projector that is already set up is not offered again."""
    mock_config_entry.add_to_hass(hass)
    mock_discovery.return_value = [DISCOVERED]
    result = await _start(hass)
    assert result["step_id"] == "manual"


async def test_discovery_skips_configured_mac(
    hass: HomeAssistant,
    projector: FakeProjector,
    mock_discovery: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A configured projector found on another address is not offered again."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_MAC: MAC}
    )
    mock_discovery.return_value = [DiscoveredProjector(host="192.0.2.20", mac=MAC)]
    result = await _start(hass)
    assert result["step_id"] == "manual"


async def test_dhcp_discovery(hass: HomeAssistant, projector: FakeProjector) -> None:
    """A projector seen through DHCP is confirmed on the filled-in form."""
    result = await _dhcp(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    assert _default(result, CONF_HOST) == HOST
    assert _default(result, CONF_PORT) == PORT
    assert _default(result, CONF_NAME) == "dp2k-6e"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {**USER_INPUT, CONF_MAC: MAC}
    assert result["result"].unique_id == f"{HOST}:{PORT}"


async def test_dhcp_not_a_projector(hass: HomeAssistant, projector: FakeProjector) -> None:
    """A Barco device that does not answer the projector protocol is not offered."""
    projector.online = False
    result = await _dhcp(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_barco_projector"


async def test_dhcp_series_1_port(hass: HomeAssistant) -> None:
    """A projector that only answers on the series 1 port gets that port."""

    async def _answers_on_series_1(host: str, port: int) -> str | None:
        return None if port == PORT_SERIES_1 else "cannot_connect"

    with patch(
        "custom_components.barco_projector.config_flow._async_test_projector",
        side_effect=_answers_on_series_1,
    ):
        result = await _dhcp(hass)
    assert result["step_id"] == "manual"
    assert _default(result, CONF_PORT) == PORT_SERIES_1


async def test_dhcp_learns_mac_of_configured(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """A configured projector seen through DHCP learns its MAC address."""
    mock_config_entry.add_to_hass(hass)
    result = await _dhcp(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_MAC] == MAC


async def test_dhcp_follows_new_address(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """A configured projector that got a new address from DHCP is followed."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_MAC: MAC}
    )
    result = await _dhcp(hass, ip="192.0.2.20")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == "192.0.2.20"
    assert mock_config_entry.unique_id == f"192.0.2.20:{PORT}"


async def test_dhcp_new_address_must_answer(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """The address is only changed when the projector answers there."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_MAC: MAC}
    )
    projector.online = False
    result = await _dhcp(hass, ip="192.0.2.20")
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == HOST


async def test_dhcp_keeps_hostname(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """A hostname entered by the user is not replaced by an IP address."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_HOST: "dp2k-6e.local", CONF_MAC: MAC},
    )
    result = await _dhcp(hass, ip="192.0.2.20")
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == "dp2k-6e.local"


async def test_integration_discovery(hass: HomeAssistant, projector: FakeProjector) -> None:
    """A projector found by the background broadcast is offered with its model."""
    result = await _integration_discovery(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    assert _default(result, CONF_NAME) == "DP2K-6E"
    assert _default(result, CONF_HOST) == HOST
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flows[0]["context"]["title_placeholders"] == {"name": DISCOVERED.label}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {**USER_INPUT, CONF_MODEL: "DP2K-6E"}


async def test_integration_discovery_configured(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """A configured projector is not offered again."""
    mock_config_entry.add_to_hass(hass)
    result = await _integration_discovery(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_integration_discovery_ignored(hass: HomeAssistant, projector: FakeProjector) -> None:
    """A projector the user chose to ignore stays ignored."""
    MockConfigEntry(
        domain=DOMAIN, source=SOURCE_IGNORE, unique_id=f"{HOST}:{PORT}", data={}
    ).add_to_hass(hass)
    result = await _integration_discovery(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_integration_discovery_once(hass: HomeAssistant, projector: FakeProjector) -> None:
    """A projector that is already offered is not offered twice."""
    result = await _integration_discovery(hass)
    assert result["type"] is FlowResultType.FORM
    result = await _integration_discovery(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_in_progress"


async def test_icmp_flow(hass: HomeAssistant, projector: FakeProjector, icmp: FakeIcmp) -> None:
    """Choosing the ICMP adds a step, which checks the automation port."""
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_MEDIA_BLOCK: MEDIA_BLOCK_ICMP}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "media_block"
    assert _default(result, CONF_MEDIA_BLOCK_PORT) == 43748

    icmp.reachable = False
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MEDIA_BLOCK_HOST: "", CONF_MEDIA_BLOCK_PORT: 43748}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect_icmp"}

    icmp.reachable = True
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MEDIA_BLOCK_HOST: " 192.0.2.11 ", CONF_MEDIA_BLOCK_PORT: 43748}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_MEDIA_BLOCK] == MEDIA_BLOCK_ICMP
    assert result["data"][CONF_MEDIA_BLOCK_HOST] == "192.0.2.11"
    assert result["data"][CONF_MEDIA_BLOCK_PORT] == 43748
    icmp.async_close.assert_awaited()


async def test_options_flow(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    """The poll interval and the media block are stored as options."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert _default(result, CONF_SCAN_INTERVAL_SECONDS) == 30

    result = await hass.config_entries.options.async_configure(result["flow_id"], OPTIONS_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == OPTIONS_INPUT
    assert CONF_MODEL not in mock_config_entry.data


async def test_options_flow_icmp(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, icmp: FakeIcmp
) -> None:
    """Turning the ICMP on is only saved once it answers."""
    mock_config_entry.add_to_hass(hass)
    icmp.reachable = False
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**OPTIONS_INPUT, CONF_MEDIA_BLOCK: MEDIA_BLOCK_ICMP}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect_icmp"}
    assert mock_config_entry.options == {}

    icmp.reachable = True
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**OPTIONS_INPUT, CONF_MEDIA_BLOCK: MEDIA_BLOCK_ICMP}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options[CONF_MEDIA_BLOCK] == MEDIA_BLOCK_ICMP


async def test_options_flow_fills_in_model(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """An entry created without discovery picks up its model when the options are saved."""
    mock_config_entry.add_to_hass(hass)
    with patch(
        "custom_components.barco_projector.config_flow.async_discover_model",
        new=AsyncMock(return_value="DP2K-6E"),
    ) as discover_model:
        result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
        result = await hass.config_entries.options.async_configure(result["flow_id"], OPTIONS_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    discover_model.assert_awaited_once_with(hass, HOST)
    assert mock_config_entry.data[CONF_MODEL] == "DP2K-6E"
    assert mock_config_entry.options == OPTIONS_INPUT


async def test_options_flow_keeps_known_model(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """An entry that knows its model does not broadcast again."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_MODEL: "DP4K-32B"}
    )
    with patch(
        "custom_components.barco_projector.config_flow.async_discover_model",
        new=AsyncMock(return_value="DP2K-6E"),
    ) as discover_model:
        result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
        result = await hass.config_entries.options.async_configure(result["flow_id"], OPTIONS_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    discover_model.assert_not_awaited()
    assert mock_config_entry.data[CONF_MODEL] == "DP4K-32B"


@pytest.mark.parametrize("host", ["http://192.0.2.10", "192.0.2.10:43728", "projector name"])
async def test_manual_flow_invalid_host(
    hass: HomeAssistant, projector: FakeProjector, host: str
) -> None:
    """Something that is not a bare address is refused before connecting."""
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_HOST: host}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "invalid_host"}
    projector.async_close.assert_not_awaited()

    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_icmp_flow_invalid_host(
    hass: HomeAssistant, projector: FakeProjector, icmp: FakeIcmp
) -> None:
    """A bad ICMP address is refused before connecting; empty means the projector."""
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_MEDIA_BLOCK: MEDIA_BLOCK_ICMP}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MEDIA_BLOCK_HOST: "http://icmp", CONF_MEDIA_BLOCK_PORT: 43748}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_MEDIA_BLOCK_HOST: "invalid_host"}
    icmp.async_close.assert_not_awaited()

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MEDIA_BLOCK_HOST: "", CONF_MEDIA_BLOCK_PORT: 43748}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_MEDIA_BLOCK_HOST] == ""


async def test_options_flow_invalid_host(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, icmp: FakeIcmp
) -> None:
    """The options refuse a bad ICMP address and save nothing."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {**OPTIONS_INPUT, CONF_MEDIA_BLOCK: MEDIA_BLOCK_ICMP, CONF_MEDIA_BLOCK_HOST: "icmp:80"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_MEDIA_BLOCK_HOST: "invalid_host"}
    assert mock_config_entry.options == {}
    icmp.async_close.assert_not_awaited()


async def test_reconfigure(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """A new address is tested, saved, and the MAC address is learned again."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_MAC: MAC}
    )
    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert _default(result, CONF_HOST) == HOST

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: " 192.0.2.20 ", CONF_PORT: PORT}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == "192.0.2.20"
    assert mock_config_entry.unique_id == f"192.0.2.20:{PORT}"
    assert CONF_MAC not in mock_config_entry.data


async def test_reconfigure_port_keeps_mac(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """A new port on the same address is the same projector, so the MAC stays."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_MAC: MAC}
    )
    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST, CONF_PORT: PORT_SERIES_1}
    )
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_PORT] == PORT_SERIES_1
    assert mock_config_entry.data[CONF_MAC] == MAC


async def test_reconfigure_errors(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """A bad or unreachable address is reported on the form, then corrected."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "http://192.0.2.20", CONF_PORT: PORT}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "invalid_host"}

    projector.online = False
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "192.0.2.20", CONF_PORT: PORT}
    )
    assert result["errors"] == {"base": "cannot_connect"}

    projector.online = True
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "192.0.2.20", CONF_PORT: PORT}
    )
    assert result["reason"] == "reconfigure_successful"


async def test_reconfigure_to_another_projector(
    hass: HomeAssistant, projector: FakeProjector, mock_config_entry: MockConfigEntry
) -> None:
    """The address of another configured projector cannot be taken over."""
    mock_config_entry.add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"192.0.2.20:{PORT}",
        data={**ENTRY_DATA, CONF_HOST: "192.0.2.20"},
    ).add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "192.0.2.20", CONF_PORT: PORT}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == HOST
