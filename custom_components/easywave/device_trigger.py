"""Device triggers for the Easywave integration."""

from typing import Any

import voluptuous as vol

from homeassistant.components.device_automation import DEVICE_TRIGGER_BASE_SCHEMA
from homeassistant.components.homeassistant.triggers import event as event_trigger
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_DOMAIN,
    CONF_EVENT,
    CONF_PLATFORM,
    CONF_TYPE,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.trigger import TriggerActionType, TriggerInfo
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_BUTTON_COUNT,
    CONF_DETECTED_BUTTON_TYPE,
    CONF_ENTRY_TYPE,
    CONF_OPERATING_TYPE,
    CONF_SWITCH_MODE,
    CONF_USAGE_TYPE,
    DOMAIN,
    ENTRY_TYPE_TRANSMITTER,
    EVENT_EASYWAVE,
    EVENT_TYPE_BATTERY_LOW,
    EVENT_TYPE_BATTERY_NORMAL,
    EVENT_TYPE_BUTTON_PRESS,
    EVENT_TYPE_BUTTON_RELEASE,
    EVENT_TYPE_CLOSED,
    EVENT_TYPE_GATEWAY_CONNECTED,
    EVENT_TYPE_GATEWAY_DISCONNECTED,
    EVENT_TYPE_OPENED,
    EVENT_TYPE_STOPPED,
    EVENT_TYPE_TURNED_OFF,
    EVENT_TYPE_TURNED_ON,
    TRANSMITTER_SWITCH_IMPULSE,
)
from .devices import get_device_data

CONF_SUBTYPE = "subtype"

_BUTTON_SUBTYPES = ("a", "b", "c", "d")
_BATTERY_TRIGGER_TYPES = (EVENT_TYPE_BATTERY_LOW, EVENT_TYPE_BATTERY_NORMAL)
_GATEWAY_TRIGGER_TYPES = (
    EVENT_TYPE_GATEWAY_CONNECTED,
    EVENT_TYPE_GATEWAY_DISCONNECTED,
)
_TRANSMITTER_TRIGGER_TYPES = (
    EVENT_TYPE_BUTTON_PRESS,
    EVENT_TYPE_BUTTON_RELEASE,
    EVENT_TYPE_TURNED_ON,
    EVENT_TYPE_TURNED_OFF,
    EVENT_TYPE_OPENED,
    EVENT_TYPE_CLOSED,
    EVENT_TYPE_STOPPED,
    *_BATTERY_TRIGGER_TYPES,
)

TRIGGER_SCHEMA = DEVICE_TRIGGER_BASE_SCHEMA.extend(
    {
        vol.Required(CONF_TYPE): vol.In(
            _GATEWAY_TRIGGER_TYPES + _TRANSMITTER_TRIGGER_TYPES
        ),
        vol.Required(CONF_SUBTYPE): str,
    }
)


class _GatewayMarker:
    """Sentinel value for the RX11 gateway device."""


_GATEWAY_MARKER = _GatewayMarker()


def _subentry_data(entry: ConfigEntry, easywave_id: str) -> dict[str, Any] | None:
    """Return subentry data for a child device identifier."""
    return get_device_data(entry, easywave_id)


def _easywave_entry_for_device(
    hass: HomeAssistant, device: dr.DeviceEntry
) -> ConfigEntry | None:
    """Return the Easywave config entry that owns this device."""
    entry_id = device.config_entry_id
    if entry_id is None:
        return None
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is not None and entry.domain == DOMAIN:
        return entry
    return None


def _find_easywave_config_entry(
    hass: HomeAssistant,
    device: dr.DeviceEntry,
    easywave_id: str,
) -> ConfigEntry | None:
    """Return the Easywave config entry linked to a device."""
    if (entry := _easywave_entry_for_device(hass, device)) is not None:
        return entry

    device_registry = dr.async_get(hass)
    if device.via_device_id and (
        via_device := device_registry.async_get(device.via_device_id)
    ):
        if (entry := _easywave_entry_for_device(hass, via_device)) is not None:
            return entry

    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        if easywave_id == entry.entry_id:
            return entry
        if _subentry_data(entry, easywave_id) is not None:
            return entry

    return None


def _get_device_data(
    hass: HomeAssistant,
    device: dr.DeviceEntry,
    easywave_id: str,
) -> dict[str, Any] | _GatewayMarker | None:
    """Return device data from config subentries, or gateway marker."""
    entry = _find_easywave_config_entry(hass, device, easywave_id)
    if entry is None:
        return None
    if easywave_id == entry.entry_id:
        return _GATEWAY_MARKER

    if device_data := _subentry_data(entry, easywave_id):
        return device_data
    return None


async def async_get_triggers(
    hass: HomeAssistant, device_id: str
) -> list[dict[str, Any]]:
    """List device triggers for a gateway, transmitter, or neo sensor."""
    device_registry = dr.async_get(hass)
    device = device_registry.async_get(device_id)
    if device is None:
        return []

    easywave_id: str | None = None
    for domain, identifier in device.identifiers:
        if domain == DOMAIN:
            easywave_id = identifier
            break
    if easywave_id is None:
        return []

    device_data = _get_device_data(hass, device, easywave_id)
    if device_data is None:
        return []

    if device_data is _GATEWAY_MARKER:
        return [
            {
                CONF_PLATFORM: "device",
                CONF_DOMAIN: DOMAIN,
                CONF_DEVICE_ID: device_id,
                CONF_TYPE: EVENT_TYPE_GATEWAY_CONNECTED,
                CONF_SUBTYPE: "connected",
            },
            {
                CONF_PLATFORM: "device",
                CONF_DOMAIN: DOMAIN,
                CONF_DEVICE_ID: device_id,
                CONF_TYPE: EVENT_TYPE_GATEWAY_DISCONNECTED,
                CONF_SUBTYPE: "disconnected",
            },
        ]

    assert isinstance(device_data, dict)
    entry_type = device_data.get(CONF_ENTRY_TYPE)
    if entry_type != ENTRY_TYPE_TRANSMITTER:
        return []

    operating_type = str(device_data.get(CONF_OPERATING_TYPE, "1"))
    usage = str(device_data.get(CONF_USAGE_TYPE, "switch"))
    triggers: list[dict[str, Any]] = []
    if operating_type == "2" and usage == "cover":
        triggers.extend(
            _device_trigger(device_id, event_type, subtype)
            for event_type, subtype in (
                (EVENT_TYPE_OPENED, "up"),
                (EVENT_TYPE_CLOSED, "down"),
            )
        )
    elif operating_type == "2":
        triggers.extend(
            _device_trigger(device_id, event_type, subtype)
            for event_type, subtype in (
                (EVENT_TYPE_TURNED_ON, "on"),
                (EVENT_TYPE_TURNED_OFF, "off"),
            )
        )
    elif operating_type == "3":
        triggers.extend(
            _device_trigger(device_id, event_type, subtype)
            for event_type, subtype in (
                (EVENT_TYPE_OPENED, "up"),
                (EVENT_TYPE_CLOSED, "down"),
                (EVENT_TYPE_STOPPED, "stop"),
            )
        )
    else:
        button_count = min(int(device_data.get(CONF_BUTTON_COUNT, 4)), 4)
        detected = device_data.get(CONF_DETECTED_BUTTON_TYPE)
        buttons = _BUTTON_SUBTYPES[:button_count]
        if button_count == 1 and isinstance(detected, str):
            letter = detected.strip().lower()
            if letter in _BUTTON_SUBTYPES:
                buttons = (letter,)
        switch_mode = device_data.get(CONF_SWITCH_MODE, TRANSMITTER_SWITCH_IMPULSE)
        triggers.extend(
            _device_trigger(device_id, EVENT_TYPE_BUTTON_PRESS, button)
            for button in buttons
        )
        if switch_mode == TRANSMITTER_SWITCH_IMPULSE:
            triggers.append(
                _device_trigger(device_id, EVENT_TYPE_BUTTON_RELEASE, "released")
            )
    return triggers


def _device_trigger(device_id: str, trigger_type: str, subtype: str) -> dict[str, Any]:
    """Build a device-trigger descriptor."""
    return {
        CONF_PLATFORM: "device",
        CONF_DOMAIN: DOMAIN,
        CONF_DEVICE_ID: device_id,
        CONF_TYPE: trigger_type,
        CONF_SUBTYPE: subtype,
    }


async def async_attach_trigger(
    hass: HomeAssistant,
    config: ConfigType,
    action: TriggerActionType,
    trigger_info: TriggerInfo,
) -> CALLBACK_TYPE:
    """Attach a device trigger to an Easywave event."""
    event_data: dict[str, Any] = {
        "device_id": config[CONF_DEVICE_ID],
        "type": config[CONF_TYPE],
    }
    if CONF_SUBTYPE in config:
        event_data[CONF_SUBTYPE] = config[CONF_SUBTYPE]

    return await event_trigger.async_attach_trigger(
        hass,
        event_trigger.TRIGGER_SCHEMA(
            {
                event_trigger.CONF_PLATFORM: CONF_EVENT,
                event_trigger.CONF_EVENT_TYPE: EVENT_EASYWAVE,
                event_trigger.CONF_EVENT_DATA: event_data,
            }
        ),
        action,
        trigger_info,
        platform_type="device",
    )


async def async_get_trigger_capabilities(
    hass: HomeAssistant, config: ConfigType
) -> dict[str, vol.Schema]:
    """Return trigger capabilities."""
    return {}
