"""Gateway status sensor and the sensor platform setup.

Measurement sensors for transmitters and neo sensors live in
``sensor_state``. This module only publishes whether the RX11 link is up
and creates the other sensor entities. Gateway connect and disconnect
events are fired by the coordinator, so disabling this diagnostic entity
does not silence those automations. The entity itself stays available
while offline so the status can show "disconnected".
"""

import logging
from typing import Any, override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
)
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STARTED,
    EntityCategory,
)
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import EasywaveConfigEntry
from .const import (
    CONF_DEVICE_PATH,
    CONF_ENTRY_TYPE,
    CONF_SENSOR_CAPABILITIES,
    DOMAIN,
    ENTRY_TYPE_NEO_SENSOR,
    ENTRY_TYPE_TRANSMITTER,
    EasywaveGatewayFeature,
)
from .coordinator import EasywaveCoordinator
from .devices import get_devices
from .sensor_state import (
    EasywaveNeoSensorHumiditySensor,
    EasywaveNeoSensorTemperatureSensor,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EasywaveConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Easywave sensors for the gateway and configured devices."""
    from .transmitter_entities import async_setup_transmitter_entities

    coordinator = entry.runtime_data.coordinator
    async_add_entities([EasywaveGatewaySensor(entry, coordinator)])

    for device in get_devices(entry):
        entry_type = device.data.get(CONF_ENTRY_TYPE)
        if entry_type == ENTRY_TYPE_TRANSMITTER:
            await async_setup_transmitter_entities(
                hass, entry, device, async_add_entities, "sensor"
            )
        elif entry_type == ENTRY_TYPE_NEO_SENSOR:
            capabilities = int(device.data.get(CONF_SENSOR_CAPABILITIES, 0) or 0)
            neo_entities: list[SensorEntity] = []
            if (capabilities >> 4) & 1:
                neo_entities.append(EasywaveNeoSensorTemperatureSensor(entry, device))
            if (capabilities >> 5) & 1:
                neo_entities.append(EasywaveNeoSensorHumiditySensor(entry, device))
            if neo_entities:
                async_add_entities(
                    neo_entities,
                    config_subentry_id=device.subentry_id,
                )

    coordinator.ensure_telegram_listener()


class EasywaveGatewaySensor(CoordinatorEntity[EasywaveCoordinator], SensorEntity):
    """Represents the RX11 USB gateway connectivity/state."""

    STATUS_KEYS = [
        "connected",
        "disconnected",
    ]

    _attr_has_entity_name = True
    _attr_translation_key = "gateway_status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_options = STATUS_KEYS
    _attr_supported_features = EasywaveGatewayFeature.GATEWAY_STATUS

    def __init__(
        self, entry: EasywaveConfigEntry, coordinator: EasywaveCoordinator
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_rx11_gateway"
        # Attach to the RX11 gateway device.
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
        )
        self._last_status = "disconnected"
        self._ha_started = False

        # Keep _current_status as None until EVENT_HOMEASSISTANT_STARTED so the
        # recorder/logbook can capture an initial "unknown" → "connected" transition
        # instead of leaving the last shutdown "unavailable" state as the latest entry.
        self._current_status: str | None = None

    def _connection_status(self) -> str:
        """Get connection status as constant key (translated by HA frontend)."""
        if self.coordinator.is_offline:
            return "disconnected"

        transceiver = self.coordinator.transceiver
        if transceiver and transceiver.is_connected:
            return "connected"

        return "disconnected"

    @override
    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        new_status = self._connection_status()

        # Only update the persisted status and fire events once HA is
        # running.  Coordinator updates can arrive during early startup
        # before EVENT_HOMEASSISTANT_STARTED fires; ignoring them keeps the
        # initial None (unknown) → connected/disconnected transition intact.
        if self._ha_started:
            if new_status != self._last_status:
                _LOGGER.debug(
                    "Gateway status: %s -> %s", self._last_status, new_status
                )
                self._last_status = new_status
            self._current_status = new_status

        super()._handle_coordinator_update()

    @override
    async def async_added_to_hass(self) -> None:
        """Called when entity is added to hass."""
        await super().async_added_to_hass()

        # Initialise last status.
        self._last_status = self._connection_status()

        # Write the correct state once HA has fully started so the recorder
        # captures a real unknown → connected transition.
        # native_value returns None until this fires (see _current_status).
        @callback
        def _on_ha_started(_event: Any = None) -> None:
            self._ha_started = True
            self._handle_coordinator_update()

        if self.hass.state is CoreState.running:
            # Added while HA was already fully running (e.g. via UI config flow).
            # Defer by one event-loop tick so the entity is fully registered
            # in the state machine before the write.
            self.hass.loop.call_soon(_on_ha_started)
        else:
            # Use async_listen (not listen_once): listen_once auto-removes after
            # fire, then entity unload via async_on_remove would error with
            # "Unable to remove unknown job listener".
            self.async_on_remove(
                self.hass.bus.async_listen(
                    EVENT_HOMEASSISTANT_STARTED, _on_ha_started
                )
            )

    @override
    @property
    def native_value(self) -> str | None:
        """Return connection status key - translated by frontend via translation_key.

        Returns None before EVENT_HOMEASSISTANT_STARTED so the
        recorder captures the state transition on first write.
        """
        return self._current_status

    @override
    @property
    def icon(self) -> str:
        """Return icon based on connection status."""
        if self._current_status == "connected":
            return "mdi:usb"
        # None / disconnected
        return "mdi:close-thick"

    @override
    @property
    def available(self) -> bool:
        """Gateway sensor is always available to show status."""
        return True

    @override
    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the USB device path as a state attribute.

        The path may change across reconnects (e.g. /dev/ttyACM0 → ttyACM1),
        which is why it is exposed here rather than stored only in config data.
        An explicit offline ``None`` from the coordinator is preserved.
        """
        coordinator_data = self.coordinator.data
        if isinstance(coordinator_data, dict) and "device_path" in coordinator_data:
            device_path = coordinator_data["device_path"]
        else:
            device_path = self._entry.data.get(CONF_DEVICE_PATH)
        return {"device_path": device_path}
