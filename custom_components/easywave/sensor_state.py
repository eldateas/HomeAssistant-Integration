"""Transmitter and neo measurement sensors.

Button and cover or switch events that these entities fire describe the
semantic state (open, close, on, off). Plain button presses are fired by
the coordinator from the configured device id, including when this entity
is disabled. Battery warnings are a binary sensor, not one of these enum
sensors; they mirror the coordinator tracker.
"""

from typing import Any, override

from easywave_home_control.codec import (
    ButtonPushEvent,
    ButtonReleaseEvent,
    SensorTelegramEvent,
)

from homeassistant.components.sensor import RestoreSensor, SensorDeviceClass
from homeassistant.const import PERCENTAGE, UnitOfTemperature
from homeassistant.core import callback

from . import EasywaveConfigEntry
from .const import (
    CONF_BUTTON_COUNT,
    CONF_SWITCH_MODE,
    EVENT_TYPE_CLOSED,
    EVENT_TYPE_OPENED,
    EVENT_TYPE_STOPPED,
    EVENT_TYPE_TURNED_OFF,
    EVENT_TYPE_TURNED_ON,
    TRANSMITTER_SWITCH_IMPULSE,
    TRANSMITTER_SWITCH_PERMANENT,
    EasywaveTransmitterFeature,
    transmitter_trigger_features,
)
from .entity import (
    EasywaveDeviceEntry,
    EasywaveNeoSensorEntity,
    EasywaveTransmitterEntity,
)

_BUTTON_STATE_A = "a"
_BUTTON_STATE_B = "b"
_BUTTON_STATE_C = "c"
_BUTTON_STATE_D = "d"
_BUTTON_STATE_RELEASED = "released"

_BUTTON_STATES: list[str] = [
    _BUTTON_STATE_A,
    _BUTTON_STATE_B,
    _BUTTON_STATE_C,
    _BUTTON_STATE_D,
]

_ICON_MAP_LAST_BUTTON: dict[str, str] = {
    _BUTTON_STATE_A: "mdi:alpha-a-circle",
    _BUTTON_STATE_B: "mdi:alpha-b-circle",
    _BUTTON_STATE_C: "mdi:alpha-c-circle",
    _BUTTON_STATE_D: "mdi:alpha-d-circle",
    _BUTTON_STATE_RELEASED: "mdi:radiobox-blank",
}


class EasywaveTransmitterLastButtonSensor(EasywaveTransmitterEntity, RestoreSensor):
    """Enum sensor showing the last button pressed on a type-1 group transmitter."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_translation_key = "transmitter_last_button"
    _attr_icon = "mdi:radiobox-marked"

    def __init__(
        self,
        entry: EasywaveConfigEntry,
        device: EasywaveDeviceEntry,
    ) -> None:
        """Initialize the last-button sensor."""
        super().__init__(entry, device, "last_button")
        button_count: int = min(device.data.get(CONF_BUTTON_COUNT, 4), 4)
        switch_mode: str = device.data.get(CONF_SWITCH_MODE, TRANSMITTER_SWITCH_IMPULSE)
        options = list(_BUTTON_STATES[:button_count])
        if switch_mode == TRANSMITTER_SWITCH_IMPULSE:
            options.append(_BUTTON_STATE_RELEASED)
        self._attr_options = options
        self._attr_supported_features = transmitter_trigger_features(
            button_count, switch_mode
        )
        self._switch_mode = switch_mode
        self._native_value: str | None = None

    @override
    async def async_added_to_hass(self) -> None:
        """Restore then subscribe."""
        if (last_data := await self.async_get_last_sensor_data()) is not None:
            native = last_data.native_value
            if native in (self._attr_options or ()):
                self._native_value = str(native)
        await super().async_added_to_hass()

    @override
    @property
    def native_value(self) -> str | None:
        """Return the current state (last button or 'released')."""
        return self._native_value

    @override
    @property
    def icon(self) -> str:
        """Return an icon reflecting the most recent button state."""
        return _ICON_MAP_LAST_BUTTON.get(
            self._native_value or _BUTTON_STATE_RELEASED, "mdi:radiobox-marked"
        )

    @callback
    def handle_telegram(self, event: ButtonPushEvent | ButtonReleaseEvent) -> None:
        """Update the sensor state from an incoming transmitter telegram."""
        if isinstance(event, ButtonPushEvent):
            button_letter = "abcd"[event.button] if event.button < 4 else None
            if button_letter in (self._attr_options or ()):
                self._native_value = button_letter
                self.async_write_ha_state()
        elif (
            isinstance(event, ButtonReleaseEvent)
            and self._switch_mode == TRANSMITTER_SWITCH_IMPULSE
        ):
            if _BUTTON_STATE_RELEASED in (self._attr_options or ()):
                self._native_value = _BUTTON_STATE_RELEASED
                self.async_write_ha_state()


class EasywaveTransmitterButtonEnumSensor(EasywaveTransmitterEntity, RestoreSensor):
    """Per-button pressed/released enum sensor (HACS 1-button individual mode)."""

    _attr_device_class = SensorDeviceClass.ENUM

    def __init__(
        self,
        entry: EasywaveConfigEntry,
        device: EasywaveDeviceEntry,
        button_index: int,
        switch_mode: str,
    ) -> None:
        """Initialize."""
        letter = "abcd"[button_index]
        super().__init__(entry, device, f"button_{letter}")
        self._button_index = button_index
        self._switch_mode = switch_mode
        self._attr_translation_key = f"button_{letter}"
        self._attr_options = ["pressed", "released"]
        features = EasywaveTransmitterFeature(0)
        features |= (
            EasywaveTransmitterFeature.BUTTON_A,
            EasywaveTransmitterFeature.BUTTON_B,
            EasywaveTransmitterFeature.BUTTON_C,
            EasywaveTransmitterFeature.BUTTON_D,
        )[button_index]
        if switch_mode == TRANSMITTER_SWITCH_IMPULSE:
            features |= EasywaveTransmitterFeature.BUTTON_RELEASE
        self._attr_supported_features = int(features)
        self._native_value: str | None = "released"

    @override
    async def async_added_to_hass(self) -> None:
        """Restore then subscribe."""
        if (last_data := await self.async_get_last_sensor_data()) is not None:
            native = last_data.native_value
            if native in (self._attr_options or ()):
                self._native_value = str(native)
        await super().async_added_to_hass()

    @override
    @property
    def native_value(self) -> str | None:
        """Return pressed/released."""
        return self._native_value

    @override
    @property
    def icon(self) -> str:
        """Return icon for pressed vs released."""
        if self._native_value == "pressed":
            return "mdi:gesture-tap-button"
        return "mdi:radiobox-blank"

    @callback
    def handle_telegram(self, event: ButtonPushEvent | ButtonReleaseEvent) -> None:
        """Update pressed/released for this button.

        Impulse: press → pressed, release → released.
        Permanent: each press toggles pressed ↔ released (HACS 0.6.x behavior).
        """
        if isinstance(event, ButtonPushEvent) and event.button == self._button_index:
            if self._switch_mode == TRANSMITTER_SWITCH_PERMANENT:
                self._native_value = (
                    "released" if self._native_value == "pressed" else "pressed"
                )
            else:
                self._native_value = "pressed"
            self.async_write_ha_state()
        elif (
            isinstance(event, ButtonReleaseEvent)
            and self._switch_mode == TRANSMITTER_SWITCH_IMPULSE
        ):
            self._native_value = "released"
            self.async_write_ha_state()


_STATE_ICONS_SWITCH: dict[str, str] = {
    "on": "mdi:light-switch",
    "off": "mdi:light-switch-off",
}
_STATE_ICONS_COVER: dict[str, str] = {
    "up": "mdi:window-shutter-open",
    "down": "mdi:window-shutter",
    "stop": "mdi:stop-circle",
    "on": "mdi:window-shutter-open",  # binary-style cover keys if reused
    "off": "mdi:window-shutter",
}


class EasywaveTransmitterStateSensor(EasywaveTransmitterEntity, RestoreSensor):
    """On/Off or Up/Down/Stop state sensor for op-2/op-3 transmitters."""

    _attr_device_class = SensorDeviceClass.ENUM

    def __init__(
        self,
        entry: EasywaveConfigEntry,
        device: EasywaveDeviceEntry,
        *,
        mode: str,
        pair: str | None,
    ) -> None:
        """Initialize switch or cover3 state sensor."""
        self._mode = mode
        self._pair = pair
        if mode == "cover3":
            suffix = "state"
            self._attr_translation_key = "transmitter_state"
            self._attr_options = ["up", "down", "stop"]
            self._state_icons = _STATE_ICONS_COVER
            self._default_icon = "mdi:window-shutter"
            self._map = {0: "up", 1: "down", 2: "stop", 3: "stop"}
        elif pair == "cd":
            suffix = "state_cd"
            self._attr_translation_key = "state_cd"
            self._attr_options = ["on", "off"]
            self._state_icons = _STATE_ICONS_SWITCH
            self._default_icon = "mdi:light-switch"
            self._map = {2: "on", 3: "off"}
        elif pair == "ab":
            button_count = int(device.data.get(CONF_BUTTON_COUNT, 2))
            if button_count >= 4:
                suffix = "state_ab"
                self._attr_translation_key = "state_ab"
            else:
                suffix = "state"
                self._attr_translation_key = "transmitter_state"
            self._attr_options = ["on", "off"]
            self._state_icons = _STATE_ICONS_SWITCH
            self._default_icon = "mdi:light-switch"
            self._map = {0: "on", 1: "off"}
        else:
            suffix = "state"
            self._attr_translation_key = "transmitter_state"
            self._attr_options = ["on", "off"]
            self._state_icons = _STATE_ICONS_SWITCH
            self._default_icon = "mdi:light-switch"
            self._map = {0: "on", 1: "off"}

        super().__init__(entry, device, suffix)
        if mode == "cover3":
            self._attr_supported_features = int(
                EasywaveTransmitterFeature.COVER_OPEN
                | EasywaveTransmitterFeature.COVER_CLOSE
                | EasywaveTransmitterFeature.COVER_STOP
            )
        else:
            self._attr_supported_features = int(
                EasywaveTransmitterFeature.SWITCH_ON
                | EasywaveTransmitterFeature.SWITCH_OFF
            )
        self._native_value: str | None = None
        self._event_by_state = {
            "on": EVENT_TYPE_TURNED_ON,
            "off": EVENT_TYPE_TURNED_OFF,
            "up": EVENT_TYPE_OPENED,
            "down": EVENT_TYPE_CLOSED,
            "stop": EVENT_TYPE_STOPPED,
        }

    @override
    async def async_added_to_hass(self) -> None:
        """Restore then subscribe."""
        if (last_data := await self.async_get_last_sensor_data()) is not None:
            native = last_data.native_value
            if native in (self._attr_options or ()):
                self._native_value = str(native)
        await super().async_added_to_hass()

    @override
    @property
    def native_value(self) -> str | None:
        """Return semantic state."""
        return self._native_value

    @override
    @property
    def icon(self) -> str:
        """Return icon matching current on/off or up/down/stop state (HACS UX)."""
        if self._native_value is None:
            return self._default_icon
        return self._state_icons.get(self._native_value, self._default_icon)

    @callback
    def handle_telegram(self, event: ButtonPushEvent | ButtonReleaseEvent) -> None:
        """Map button presses to semantic states."""
        if not isinstance(event, ButtonPushEvent):
            return
        value = self._map.get(event.button)
        if value is None or value not in (self._attr_options or ()):
            return
        self._native_value = value
        self.async_write_ha_state()
        if event_type := self._event_by_state.get(value):
            self._coordinator.fire_device_event(
                self._device_id, event_type, subtype=value
            )


class EasywaveNeoSensorTemperatureSensor(EasywaveNeoSensorEntity, RestoreSensor):
    """Temperature measurement from an Easywave neo sensor."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_translation_key = "neo_sensor_temperature"

    def __init__(self, entry: EasywaveConfigEntry, device: EasywaveDeviceEntry) -> None:
        """Initialize the temperature sensor."""
        super().__init__(entry, device, "temperature")
        self._attr_native_value: float | None = None

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the last known temperature."""
        if (last_data := await self.async_get_last_sensor_data()) is not None:
            if isinstance(last_data.native_value, (int, float)):
                self._attr_native_value = float(last_data.native_value)
        await super().async_added_to_hass()

    @override
    @property
    def native_value(self) -> float | None:
        """Return the current temperature."""
        return self._attr_native_value

    @override
    @callback
    def handle_telegram(self, event: SensorTelegramEvent) -> None:
        """Update temperature from a measurement telegram."""
        value = event.payload.temperature_celsius
        if value is None:
            return
        self._attr_native_value = value
        _LOGGER.debug(
            "Updated temperature for sensor %s to %s",
            self._sensor_serial,
            value,
        )
        self.async_write_ha_state()


class EasywaveNeoSensorHumiditySensor(EasywaveNeoSensorEntity, RestoreSensor):
    """Humidity measurement from an Easywave neo sensor."""

    _attr_device_class = SensorDeviceClass.HUMIDITY
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_suggested_display_precision = 1
    _attr_translation_key = "neo_sensor_humidity"

    def __init__(self, entry: EasywaveConfigEntry, device: EasywaveDeviceEntry) -> None:
        """Initialize the humidity sensor."""
        super().__init__(entry, device, "humidity")
        self._attr_native_value: float | None = None

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the last known humidity."""
        if (last_data := await self.async_get_last_sensor_data()) is not None:
            if isinstance(last_data.native_value, (int, float)):
                self._attr_native_value = float(last_data.native_value)
        await super().async_added_to_hass()

    @override
    @property
    def native_value(self) -> float | None:
        """Return the current humidity."""
        return self._attr_native_value

    @override
    @callback
    def handle_telegram(self, event: SensorTelegramEvent) -> None:
        """Update humidity from a measurement telegram."""
        value = event.payload.humidity_percent
        if value is None:
            return
        self._attr_native_value = value
        _LOGGER.debug(
            "Updated humidity for sensor %s to %s",
            self._sensor_serial,
            value,
        )
        self.async_write_ha_state()
