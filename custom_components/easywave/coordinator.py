"""Coordinator for the Easywave RX11 gateway.

The RX11 accepts one outstanding receive. This module owns that receive,
the reconnect loop, and the learning lock. Telegram routing lives in
``coordinator_dispatch`` and EW/EWB commands live in ``coordinator_radio``.

Reception stays closed until ``enable_telegram_reception`` so restored
battery state is seeded before the first live telegram. A ``None`` receive
while the stick still reports connected backs off; a dead link marks the
gateway offline and wakes a learning wait instead of holding the lock for
the full learn timeout.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, override

from easywave_home_control.codec import EwbRcvEvent, TransmitterBatteryTracker

from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    ACTUATOR_STATUS_INTERVAL,
    CONF_ACTUATOR_SERIAL,
    CONF_DEVICE_TYPE_CODE,
    CONF_ENTRY_TYPE,
    CONF_GATEWAY_SERIAL,
    CONF_SENSOR_SERIAL,
    DEVICE_SCAN_INTERVAL,
    DOMAIN,
    ENTRY_TYPE_NEO_ACTUATOR,
    ENTRY_TYPE_NEO_SENSOR,
    ENTRY_TYPE_TRANSMITTER,
    EVENT_EASYWAVE,
    EVENT_TYPE_GATEWAY_CONNECTED,
    EVENT_TYPE_GATEWAY_DISCONNECTED,
    SENSOR_TIMEOUT_WINDOWS,
    normalize_serial_hex,
)
from .coordinator_dispatch import EasywaveDispatchMixin, _serial_hex_matches
from .coordinator_radio import EasywaveRadioMixin
from .devices import get_devices
from .gateway_device import update_gateway_device
from .transceiver import RX11Transceiver

if TYPE_CHECKING:
    from . import EasywaveConfigEntry

_LOGGER = logging.getLogger(__name__)

# A receive that returns None while the port still looks open must not spin.
# Five seconds leaves the event loop free without hiding a real telegram for
# long; the library already blocks inside the receive until one arrives or
# the request is cancelled.
_RECEIVE_RETRY_INTERVAL = 5.0


class EasywaveCoordinator(
    EasywaveDispatchMixin,
    EasywaveRadioMixin,
    DataUpdateCoordinator[dict[str, Any]],
):
    """Own the RX11 link, one receive, and the learning lock.

    Mixins add telegram dispatch and radio commands. Entity lists only decide
    who is updated. Configured transmitters, neo sensors, and neo actuators
    keep the receive open after every entity of that device is disabled, so
    device automations still see button and battery events.
    """

    config_entry: EasywaveConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        transceiver: RX11Transceiver,
        config_entry: EasywaveConfigEntry,
    ) -> None:
        """Initialize coordinator state. The receive is not started here.

        ``_telegram_reception_ready`` stays false until platforms have
        restored entities. ``_gateway_last_status`` starts at disconnected so
        the first live connection does not emit a startup event. The unload
        hook is registered after the coordinator's own shutdown hook: unload
        callbacks run LIFO, so learning cleanup sees ``_shutting_down`` before
        the serial port is closed.
        """
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=DEVICE_SCAN_INTERVAL,
            config_entry=config_entry,
        )
        self.transceiver = transceiver
        self.is_offline = not transceiver.is_connected
        self._transmitter_entities: list[Any] = []
        self._sensor_entities: list[Any] = []
        self._actuator_entities: list[Any] = []
        self._listener_task: asyncio.Task[None] | None = None
        self._learning_lock = asyncio.Lock()
        self._learning_queue: asyncio.Queue[EwbRcvEvent | None] | None = None
        self._actuator_query_done: set[str] = set()
        self._actuator_query_jobs: list[Callable[[], Awaitable[None]]] = []
        self._actuator_query_worker: asyncio.Task[None] | None = None
        # Normalized actuator serials that missed Query-State or a command.
        # Absent means reachable. Cleared only by an answer, not by storage.
        self._unreachable_actuators: set[str] = set()
        self._actuator_status_cancel: Callable[[], None] | None = None
        # Neo sensors stay reachable until twice their announced interval
        # passes. Both maps are runtime only.
        self._unreachable_sensors: set[str] = set()
        self._sensor_intervals: dict[str, float] = {}
        self._sensor_timeout_cancels: dict[str, Callable[[], None]] = {}
        self._batteries = TransmitterBatteryTracker()
        self._shutting_down = False
        self._ha_started = self.hass.state is CoreState.running
        self._gateway_last_status = "disconnected"
        self._telegram_reception_ready = False
        self._register_homeassistant_started_listener()
        self.config_entry.async_on_unload(self._mark_shutting_down)

    def _mark_shutting_down(self) -> None:
        """Stop learning cleanup from restarting reception during unload."""
        self._shutting_down = True

    def _register_homeassistant_started_listener(self) -> None:
        """Remember the connection baseline once Home Assistant is running.

        Events fired during startup would be recorded as the first state.
        The baseline is set without emitting, both when HA is already running
        and when ``EVENT_HOMEASSISTANT_STARTED`` arrives later.
        """
        if self._ha_started:
            self._gateway_last_status = self._gateway_connection_status()
            return

        @callback
        def _on_ha_started(_event: Any) -> None:
            self._ha_started = True
            self._gateway_last_status = self._gateway_connection_status()

        self.config_entry.async_on_unload(
            self.hass.bus.async_listen(EVENT_HOMEASSISTANT_STARTED, _on_ha_started)
        )

    def _gateway_connection_status(self) -> str:
        """Return the gateway connection status key."""
        if self.is_offline or not self.transceiver.is_connected:
            return "disconnected"
        return "connected"

    @callback
    def _sync_gateway_connection_events(self) -> None:
        """Fire gateway connect or disconnect once per real transition.

        The gateway sensor may be disabled. These events still have to reach
        device automations, so they are emitted here and not from that entity.
        """
        if not self._ha_started:
            return
        new_status = self._gateway_connection_status()
        if new_status == self._gateway_last_status:
            return
        _LOGGER.debug(
            "Gateway status: %s -> %s", self._gateway_last_status, new_status
        )
        self._gateway_last_status = new_status
        if new_status == "connected":
            self.fire_device_event(
                self.config_entry.entry_id,
                EVENT_TYPE_GATEWAY_CONNECTED,
                subtype="connected",
            )
        elif new_status == "disconnected":
            self.fire_device_event(
                self.config_entry.entry_id,
                EVENT_TYPE_GATEWAY_DISCONNECTED,
                subtype="disconnected",
            )

    def enable_telegram_reception(self) -> None:
        """Open the receive after entity restore has seeded battery state.

        ``async_add_entities`` only schedules entity addition. Starting the
        listener inside a platform setup lets a telegram land before the
        restored low-battery state is seeded, and the tracker then ignores
        that seed.
        """
        self._telegram_reception_ready = True
        self.ensure_telegram_listener()
        self._schedule_actuator_status()

    def _update_gateway_device(self) -> None:
        """Update the gateway device in the device registry."""
        update_gateway_device(self.hass, self.config_entry, self.transceiver)

    @override
    async def _async_setup(self) -> None:
        """Set up coordinator and attempt initial connection.

        Called by DataUpdateCoordinator before the first update.
        ``UpdateFailed`` becomes ``ConfigEntryNotReady``: a missing stick
        defers setup instead of creating entities that stay offline.
        A successful connect records the connection baseline without firing
        a startup event. EWB filters are restored here so actuators are
        visible before the receive starts.
        """
        try:
            connected = await self.transceiver.connect()
            self.is_offline = not connected

            if connected:
                self._register_transceiver_callbacks()
                self._update_gateway_device()
                await self.async_restore_ewb_filters()
                self._gateway_last_status = self._gateway_connection_status()
            else:
                raise UpdateFailed(
                    "RX11 device not found, setup deferred until device connects"
                )
        except (OSError, TimeoutError) as err:
            raise UpdateFailed(f"Setup failed: {err}") from err

    def _register_transceiver_callbacks(self) -> None:
        """Register connection lifecycle callbacks on the transceiver."""
        self.transceiver.set_disconnect_callback(self._on_transceiver_disconnect)
        self.transceiver.set_connected_callback(self._on_transceiver_connected)

    @callback
    def _on_transceiver_connected(self) -> None:
        """Handle a library connect event already queued on the event loop.

        The transceiver calls this via ``call_soon_threadsafe``. Do not queue
        it a second time: a disconnect and a reconnect scheduled back to back
        can otherwise run in the wrong order.
        """
        was_offline = self.is_offline
        self.is_offline = False
        self._update_gateway_device()
        if self._has_telegram_listeners:
            self._start_telegram_listener()
        if was_offline:
            self._schedule_sensor_timeouts()
        self.async_set_updated_data(
            {
                "is_connected": self.transceiver.is_connected,
                "device_path": self.transceiver.device_path,
            }
        )
        if was_offline:
            _LOGGER.info(
                "[port=%s] Reconnected to RX11",
                self.transceiver.device_path,
            )
            self._sync_gateway_connection_events()

    @callback
    def _on_transceiver_disconnect(self) -> None:
        """Handle a library disconnect already queued on the event loop.

        Same ordering rule as the connect callback: the transceiver has
        already moved this onto the Home Assistant loop.
        """
        self._handle_disconnect()

    @callback
    def _handle_disconnect(self) -> None:
        """Mark the gateway offline and stop work that needs the open port.

        ``device_path`` is explicitly ``None``. The gateway sensor must not
        replace that with the stored path, or a dead link looks like the old
        port. Stopping the listener also wakes a learning wait.
        """
        if self.is_offline:
            return
        _LOGGER.warning(
            "[port=%s] Lost connection to RX11, entering offline mode",
            self.transceiver.device_path,
        )
        self.is_offline = True
        self._stop_telegram_listener()
        self._cancel_actuator_queries()
        self._cancel_sensor_timeouts()
        self.async_set_updated_data(
            {
                "is_connected": False,
                "device_path": None,
            }
        )
        self._sync_gateway_connection_events()

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Update device data periodically.

        Polling continues even when every entity is disabled, because a
        no-op listener is registered at setup. Reconnect is skipped while
        learning holds the hardware lock. The disconnect callback is the
        fast path; this loop only catches a link that died without it.
        """
        try:
            # If offline, attempt reconnect
            if self.is_offline:
                if self.is_learning_busy():
                    return {
                        "is_connected": False,
                        "device_path": None,
                    }
                connected = await self.transceiver.reconnect()
                if connected:
                    self.is_offline = False
                    self._register_transceiver_callbacks()
                    self._update_gateway_device()
                    await self.async_restore_ewb_filters()
                    if self._has_telegram_listeners:
                        self._start_telegram_listener()
                    self._schedule_sensor_timeouts()
                    _LOGGER.info(
                        "[port=%s] Reconnected to RX11",
                        self.transceiver.device_path,
                    )
                    self._sync_gateway_connection_events()
                    return {
                        "is_connected": self.transceiver.is_connected,
                        "device_path": self.transceiver.device_path,
                    }
                # Still offline, no need to log as error — offline mode is expected
                return {
                    "is_connected": False,
                    "device_path": None,
                }
            # Verify transceiver still reports connected
            # (disconnect callback handles immediate detection,
            # this is a safety net for edge cases)
            if not self.transceiver.is_connected:
                _LOGGER.warning(
                    "[port=%s] Connection lost, entering offline mode",
                    self.transceiver.device_path,
                )
                self.is_offline = True
                self._stop_telegram_listener()
                self._cancel_actuator_queries()
                self._cancel_sensor_timeouts()
                self._sync_gateway_connection_events()
                return {
                    "is_connected": False,
                    "device_path": None,
                }
        except UpdateFailed:
            raise
        except (OSError, TimeoutError) as err:
            _LOGGER.warning("Error updating coordinator data: %s", err)
            self.is_offline = True
            self._stop_telegram_listener()
            self._cancel_actuator_queries()
            self._cancel_sensor_timeouts()
            self._sync_gateway_connection_events()
            raise UpdateFailed(f"Update failed: {err}") from err
        else:
            return {
                "is_connected": self.transceiver.is_connected,
                "device_path": self.transceiver.device_path,
            }

    @override
    async def async_shutdown(self) -> None:
        """Shutdown coordinator and disconnect transceiver."""
        self._shutting_down = True
        self._cancel_actuator_status()
        self._cancel_actuator_queries()
        self._cancel_sensor_timeouts()
        try:
            task = self._stop_telegram_listener()
            if task is not None:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await self.transceiver.dispose()
            _LOGGER.debug("Coordinator shutdown complete")
        except (OSError, TimeoutError) as err:
            _LOGGER.error("Error during coordinator shutdown: %s", err)
        finally:
            await super().async_shutdown()

    def battery_state(self, device_id: str) -> str | None:
        """Return ``ok``, ``low``, or ``None`` when no battery reading exists."""
        return self._batteries.state_of(device_id)

    def sync_battery_state(self, device_id: str, state: str) -> None:
        """Seed battery state from a restored entity.

        The library tracker ignores a seed once a live telegram has already
        set the state. Reception therefore starts only after restore.
        """
        self._batteries.seed(device_id, state)

    def _devices_of_type(self, entry_type: str) -> list[Any]:
        """Return configured child devices of one entry type."""
        return [
            device
            for device in get_devices(self.config_entry)
            if device.data.get(CONF_ENTRY_TYPE) == entry_type
        ]

    def _device_id_for_serial(
        self, entry_type: str, serial_key: str, serial: bytes
    ) -> str | None:
        """Return the configured device id for a telegram serial."""
        for device in self._devices_of_type(entry_type):
            configured = device.data.get(serial_key)
            if isinstance(configured, str) and _serial_hex_matches(serial, configured):
                return str(device.device_id)
        return None

    @property
    def _has_telegram_listeners(self) -> bool:
        """Return True when the single receive must stay open.

        Entity lists cover devices that are currently enabled. Configured
        transmitters, neo sensors, and neo actuators cover the case where
        every entity is disabled but device automations remain. The learning
        lock counts as well, so a learn started with no entities still has a
        receive to wait on.
        """
        return bool(
            self._transmitter_entities
            or self._sensor_entities
            or self._actuator_entities
            or self._learning_lock.locked()
            or self._devices_of_type(ENTRY_TYPE_TRANSMITTER)
            or self._devices_of_type(ENTRY_TYPE_NEO_SENSOR)
            or self._devices_of_type(ENTRY_TYPE_NEO_ACTUATOR)
        )

    def register_transmitter_entities(self, entities: list[Any]) -> None:
        """Register transmitter event entities for telegram dispatching."""
        self._transmitter_entities.extend(entities)
        if entities:
            self.ensure_telegram_listener()

    def unregister_transmitter_entity(self, entity: Any) -> None:
        """Remove a single transmitter entity from telegram dispatching."""
        with contextlib.suppress(ValueError):
            self._transmitter_entities.remove(entity)
        if not self._has_telegram_listeners:
            self._stop_telegram_listener()

    def register_sensor_entities(self, entities: list[Any]) -> None:
        """Register neo sensor entities for telegram dispatching."""
        self._sensor_entities.extend(entities)
        if entities:
            self.ensure_telegram_listener()

    def unregister_sensor_entity(self, entity: Any) -> None:
        """Remove a single neo sensor entity from telegram dispatching."""
        with contextlib.suppress(ValueError):
            self._sensor_entities.remove(entity)
        if not self._has_telegram_listeners:
            self._stop_telegram_listener()

    def actuator_entities_for_device(self, device_id: str) -> list[Any]:
        """Return registered neo actuator entities of one device."""
        return [
            entity
            for entity in self._actuator_entities
            if getattr(entity, "device_id", None) == device_id
        ]

    def submit_device_state_query(
        self, device_id: str, query: Callable[[], Awaitable[None]]
    ) -> None:
        """Run one device's own state query, once per connection.

        The device decides which modes to ask. Further entities of the same
        device are ignored until the link drops.
        """
        if self.is_offline or device_id in self._actuator_query_done:
            return
        self._actuator_query_done.add(device_id)
        self._actuator_query_jobs.append(query)
        self._ensure_actuator_query_worker()

    def _ensure_actuator_query_worker(self) -> None:
        """Start the single Query-State worker when the queue has work."""
        worker = self._actuator_query_worker
        if worker is not None and not worker.done():
            return
        self._actuator_query_worker = self.config_entry.async_create_background_task(
            self.hass,
            self._run_actuator_queries(),
            "easywave_actuator_queries",
        )

    def _actuator_query_busy(self) -> bool:
        """Return True while a Query-State job is queued or running."""
        worker = self._actuator_query_worker
        return bool(self._actuator_query_jobs) or (
            worker is not None and not worker.done()
        )

    def _configured_neo_actuators(self) -> list[Any]:
        """Return neo actuators that can be asked with Query-State.

        A receiver without its gateway serial cannot be addressed. Classic
        EW receivers are a different entry type and are not included.
        """
        actuators: list[Any] = []
        for device in get_devices(self.config_entry):
            data = device.data
            if data.get(CONF_ENTRY_TYPE) != ENTRY_TYPE_NEO_ACTUATOR:
                continue
            if not data.get(CONF_ACTUATOR_SERIAL) or not data.get(CONF_GATEWAY_SERIAL):
                continue
            if data.get(CONF_DEVICE_TYPE_CODE) is None:
                continue
            actuators.append(device)
        return actuators

    def _actuator_query_modes(self, device_id: str) -> list[int]:
        """Modes registered entities need, or mode 0 when none are loaded."""
        modes: list[int] = []
        seen: set[int] = set()
        for entity in self.actuator_entities_for_device(device_id):
            for mode in entity.startup_query_modes():
                if mode not in seen:
                    seen.add(mode)
                    modes.append(mode)
        return modes or [0]

    def is_actuator_reachable(self, actuator_serial: str) -> bool:
        """Return False after this receiver missed Query-State or a command."""
        return (
            normalize_serial_hex(actuator_serial) not in self._unreachable_actuators
        )

    def note_actuator_reachability(
        self, actuator_serial: str, *, reachable: bool, reason: str
    ) -> None:
        """Remember a receiver answer and refresh entity availability.

        Only this receiver's entities are written, and only when the flag
        changes. A repeated NOTIFY-STATE does not refresh the rest of the
        gateway.
        """
        serial = normalize_serial_hex(actuator_serial)
        if not serial:
            return
        if reachable:
            changed = serial in self._unreachable_actuators
            self._unreachable_actuators.discard(serial)
        else:
            changed = serial not in self._unreachable_actuators
            self._unreachable_actuators.add(serial)
        if not changed:
            return
        if reachable:
            _LOGGER.info(
                "Easywave neo actuator …%s is available (%s)", serial[-8:], reason
            )
        else:
            _LOGGER.warning(
                "Easywave neo actuator …%s is unavailable (%s got no answer)",
                serial[-8:],
                reason,
            )
        self._refresh_actuator_entities(serial)

    def _refresh_actuator_entities(self, actuator_serial: str) -> None:
        """Refresh one receiver. Other devices do not share this flag."""
        serial = normalize_serial_hex(actuator_serial)
        for entity in list(self._actuator_entities):
            if normalize_serial_hex(getattr(entity, "actuator_serial", "")) != serial:
                continue
            refresh = getattr(entity, "async_write_ha_state", None)
            if refresh is not None:
                refresh()

    def _is_configured_neo_sensor(self, sensor_serial: str) -> bool:
        """Return True when this serial belongs to a learned neo sensor."""
        serial = normalize_serial_hex(sensor_serial)
        for device in get_devices(self.config_entry):
            if device.data.get(CONF_ENTRY_TYPE) != ENTRY_TYPE_NEO_SENSOR:
                continue
            configured = device.data.get(CONF_SENSOR_SERIAL)
            if isinstance(configured, str) and normalize_serial_hex(configured) == serial:
                return True
        return False

    def is_sensor_reachable(self, sensor_serial: str) -> bool:
        """Return False after this sensor missed twice its next telegram."""
        return normalize_serial_hex(sensor_serial) not in self._unreachable_sensors

    def note_sensor_reachability(
        self, sensor_serial: str, *, reachable: bool, reason: str
    ) -> None:
        """Remember a sensor answer and refresh only that sensor's entities."""
        serial = normalize_serial_hex(sensor_serial)
        if not serial:
            return
        if reachable:
            changed = serial in self._unreachable_sensors
            self._unreachable_sensors.discard(serial)
        else:
            changed = serial not in self._unreachable_sensors
            self._unreachable_sensors.add(serial)
        if not changed:
            return
        if reachable:
            _LOGGER.info(
                "Easywave neo sensor …%s is available (%s)", serial[-8:], reason
            )
        else:
            _LOGGER.warning(
                "Easywave neo sensor …%s is unavailable (%s)", serial[-8:], reason
            )
        self._refresh_sensor_entities(serial)

    def _refresh_sensor_entities(self, sensor_serial: str) -> None:
        """Refresh one neo sensor. Other devices do not share this flag."""
        serial = normalize_serial_hex(sensor_serial)
        for entity in list(self._sensor_entities):
            if normalize_serial_hex(getattr(entity, "sensor_serial", "")) != serial:
                continue
            refresh = getattr(entity, "async_write_ha_state", None)
            if refresh is not None:
                refresh()

    def note_sensor_measurement(self, sensor_serial: str | bytes, max_interval: Any) -> None:
        """Restart one sensor's timeout from its announced next telegram.

        Unknown serials are ignored. An interval of zero does not replace
        one the sensor already announced. The timeout is twice that interval,
        so one missed telegram leaves the sensor available.
        """
        serial = normalize_serial_hex(sensor_serial)
        if not serial or not self._is_configured_neo_sensor(serial):
            return
        interval = float(getattr(max_interval, "total_seconds", 0) or 0)
        if interval > 0:
            self._sensor_intervals[serial] = interval
        interval = self._sensor_intervals.get(serial, 0)
        if interval > 0 and not self._shutting_down:
            self._schedule_sensor_timeout(serial, interval * SENSOR_TIMEOUT_WINDOWS)
        self.note_sensor_reachability(serial, reachable=True, reason="measurement")

    def _schedule_sensor_timeout(self, serial: str, timeout: float) -> None:
        """Replace this sensor's timeout. ``timeout`` is already doubled."""
        cancel = self._sensor_timeout_cancels.pop(serial, None)
        if cancel is not None:
            cancel()
        if timeout <= 0 or self._shutting_down:
            return

        @callback
        def _expired(_now: Any) -> None:
            self._sensor_timeout_cancels.pop(serial, None)
            if self._shutting_down or not self._is_configured_neo_sensor(serial):
                return
            if self.is_offline:
                interval = self._sensor_intervals.get(serial, 0)
                if interval > 0:
                    self._schedule_sensor_timeout(
                        serial, interval * SENSOR_TIMEOUT_WINDOWS
                    )
                return
            self.note_sensor_reachability(
                serial, reachable=False, reason="next telegram overdue"
            )

        self._sensor_timeout_cancels[serial] = async_call_later(
            self.hass, timeout, _expired
        )

    def _cancel_sensor_timeouts(self) -> None:
        """Drop pending sensor timeouts without forgetting their intervals.

        A dead RX11 is not a missing sensor. Reconnect schedules the timeouts
        again from that moment.
        """
        cancels = list(self._sensor_timeout_cancels.values())
        self._sensor_timeout_cancels.clear()
        for cancel in cancels:
            cancel()

    def _schedule_sensor_timeouts(self) -> None:
        """Give every heard sensor a fresh double interval after reconnect."""
        if self._shutting_down or self.is_offline:
            return
        for serial, interval in list(self._sensor_intervals.items()):
            if interval > 0 and self._is_configured_neo_sensor(serial):
                self._schedule_sensor_timeout(
                    serial, interval * SENSOR_TIMEOUT_WINDOWS
                )

    async def async_query_actuator_device(
        self, device_id: str, *, modes: list[int] | None = None
    ) -> None:
        """Query one neo actuator and record if it answered.

        ``modes`` limits the pass. The startup query omits it and asks every
        mode the entities need. The 15-minute check passes one mode: that
        answer is enough to detect an outage. The first miss marks the
        receiver unavailable and stops. A dropped gateway link is not an
        actuator failure.
        """
        device = next(
            (
                item
                for item in self._configured_neo_actuators()
                if item.device_id == device_id
            ),
            None,
        )
        if device is None or self.is_offline:
            return
        data = device.data
        serial = str(data[CONF_ACTUATOR_SERIAL])
        selected = self._actuator_query_modes(device_id) if modes is None else modes
        if not selected:
            return
        for mode in selected:
            if self.is_offline:
                return
            answered = await self.async_query_actuator_state(
                gateway_serial=str(data[CONF_GATEWAY_SERIAL]),
                actuator_serial=serial,
                device_type_code=int(data[CONF_DEVICE_TYPE_CODE]),
                mode=mode,
            )
            if self.is_offline:
                return
            if not answered:
                self.note_actuator_reachability(
                    serial, reachable=False, reason="EWB_QUERY_STATE"
                )
                return
        self.note_actuator_reachability(
            serial, reachable=True, reason="EWB_QUERY_STATE"
        )

    def _schedule_actuator_status(self) -> None:
        """Schedule one Query-State pass every 15 minutes.

        Registered only when a neo actuator is learned. Sensors, transmitters
        and classic receivers do not get this timer. The first pass is the
        startup query each entity already submits.
        """
        if self._shutting_down or self._actuator_status_cancel is not None:
            return
        if not self._configured_neo_actuators():
            return
        self._actuator_status_cancel = async_track_time_interval(
            self.hass,
            self._run_actuator_status,
            ACTUATOR_STATUS_INTERVAL,
            name="easywave_actuator_status",
        )
        self.config_entry.async_on_unload(self._cancel_actuator_status)

    def _cancel_actuator_status(self) -> None:
        """Cancel the 15-minute check. Safe to call more than once."""
        cancel = self._actuator_status_cancel
        self._actuator_status_cancel = None
        if cancel is not None:
            cancel()

    def _enqueue_actuator_query(
        self, device_id: str, *, modes: list[int] | None = None
    ) -> None:
        """Queue one actuator for the shared Query-State worker."""

        async def _query() -> None:
            await self.async_query_actuator_device(device_id, modes=modes)

        self._actuator_query_jobs.append(_query)
        self._ensure_actuator_query_worker()

    async def _run_actuator_status(self, _now: Any) -> None:
        """Ask every configured neo actuator once, with one mode each.

        One answer shows the receiver is on the air. Channel state still
        arrives through NOTIFY-STATE and the startup query. Learning may
        hold the stick when the timer fires; the worker runs the jobs after
        the learn lock is released. A check that arrives while a query is
        already running is skipped.
        """
        if self._shutting_down or self.is_offline or self._actuator_query_busy():
            return
        for device in self._configured_neo_actuators():
            query_modes = self._actuator_query_modes(device.device_id)[:1]
            self._enqueue_actuator_query(device.device_id, modes=query_modes)

    def _cancel_actuator_queries(self) -> None:
        """Drop queued device queries so the next connect can ask again."""
        self._actuator_query_done.clear()
        self._actuator_query_jobs.clear()
        task = self._actuator_query_worker
        self._actuator_query_worker = None
        if task is not None and not task.done():
            task.cancel()

    def is_learning_busy(self) -> bool:
        """Return True when a learning session holds the hardware lock."""
        return self._learning_lock.locked()

    async def acquire_hardware(self) -> bool:
        """Take the one hardware lock, or return False if it is already held.

        Transmitter learning, actuator learning, and receiver allocation all
        use this lock. A second session must not cancel the receive or the
        short EW/EWB request of the first one.
        """
        if self._learning_lock.locked():
            return False
        await self._learning_lock.acquire()
        return True

    def release_hardware(self) -> None:
        """Release the hardware lock and stop a listener that only learning needed."""
        self._learning_queue = None
        if self._learning_lock.locked():
            self._learning_lock.release()
        if not self._shutting_down and not self._has_telegram_listeners:
            self._stop_telegram_listener()

    async def begin_learning(self) -> bool:
        """Listen for a learn telegram on the receive the listener already holds.

        The listener offers each telegram on ``_learning_queue``. Opening a
        second ``EW_RCV`` would cancel the one the listener already holds.
        """
        if not await self.acquire_hardware():
            return False
        self._learning_queue = asyncio.Queue()
        self.ensure_telegram_listener()
        return True

    def end_learning(self) -> None:
        """Release a device learning session lock."""
        self.release_hardware()

    async def wait_for_learning_telegram(self, timeout: float) -> EwbRcvEvent | None:
        """Return the next listener telegram, or None on timeout or disconnect."""
        queue = self._learning_queue
        if queue is None:
            return None
        try:
            return await asyncio.wait_for(queue.get(), timeout)
        except TimeoutError:
            return None

    def _offer_learning_telegram(self, telegram: EwbRcvEvent | None) -> None:
        """Hand a listener telegram to an active learning session."""
        queue = self._learning_queue
        if queue is not None:
            queue.put_nowait(telegram)

    def _wake_learning(self) -> None:
        """Unblock a learning wait with ``None``.

        Without this, disconnect leaves the flow waiting out the 30 second
        learn timeout while it still holds the lock that blocks reconnect.
        """
        self._offer_learning_telegram(None)

    async def _run_actuator_queries(self) -> None:
        """Run queued Query-State jobs while the receive is suspended.

        ``EWB_QUERY_STATE`` cannot sit beside an open ``EWB_RCV``. Queries
        wait while learning holds the lock, because suspending the listener
        would cancel the learn receive. The wait is inside ``try`` so the
        queue is started again afterwards. Leaving it before ``try`` dropped
        the jobs until the next reconnect. The listener is resumed only when
        the queue is empty and the link is still up.
        """
        try:
            if self.is_learning_busy():
                await asyncio.sleep(1)
                return
            await self.suspend_telegram_listener()
            while self._actuator_query_jobs and not self.is_offline:
                query = self._actuator_query_jobs.pop(0)
                await query()
        finally:
            self._actuator_query_worker = None
            if (
                not self._shutting_down
                and not self.is_offline
                and self._actuator_query_jobs
            ):
                self._ensure_actuator_query_worker()
            elif not self.is_offline and not self._shutting_down:
                self.resume_telegram_listener()

    def register_actuator_entities(self, entities: list[Any]) -> None:
        """Register neo actuator entities for EWB state dispatching."""
        self._actuator_entities.extend(entities)
        if entities:
            self.ensure_telegram_listener()

    def unregister_actuator_entity(self, entity: Any) -> None:
        """Remove a single neo actuator entity from EWB dispatching."""
        with contextlib.suppress(ValueError):
            self._actuator_entities.remove(entity)
        if not self._has_telegram_listeners:
            self._stop_telegram_listener()

    def ensure_telegram_listener(self) -> None:
        """Start the telegram listener when reception is required."""
        if (
            self._telegram_reception_ready
            and self._has_telegram_listeners
            and not self.is_offline
        ):
            self._start_telegram_listener()

    def _start_telegram_listener(self) -> None:
        """Start the background telegram listener task."""
        if self._shutting_down or not self._telegram_reception_ready:
            return
        if self._listener_task is not None and not self._listener_task.done():
            return
        if not self._has_telegram_listeners or self.is_offline:
            return
        self._listener_task = self.config_entry.async_create_background_task(
            self.hass,
            self._telegram_listener_loop(),
            "easywave_telegram_listener",
        )

    def _stop_telegram_listener(self) -> asyncio.Task[None] | None:
        """Cancel the listener and return the task so callers can await it."""
        # Learning waits on the listener queue. Wake it so a disconnect does
        # not hold the hardware lock until the learn timeout expires.
        self._wake_learning()
        if self._listener_task is None:
            return None
        task = self._listener_task
        self._listener_task = None
        if not task.done():
            task.cancel()
        return task

    async def _clear_listener_task(self) -> None:
        """Drop the task reference only when this loop is the active listener.

        A newer listener may already have replaced ``_listener_task`` by the
        time this ``finally`` runs. Clearing unconditionally would forget
        that replacement.
        """
        current_task = asyncio.current_task()
        if self._listener_task is not None and self._listener_task is not current_task:
            return
        self._listener_task = None

    async def suspend_telegram_listener(self) -> None:
        """Pause the telegram listener so a learning task has exclusive hardware access.

        Used by actuator and receiver learning, which send a short request.
        Transmitter learning does not suspend: it reads the listener queue.
        Cancel releases the in-flight receive on easywave-home-control 0.4
        and later. Callers must resume in ``finally``, including when cancel
        itself raises.
        """
        task = self._stop_telegram_listener()
        if task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await self.transceiver.cancel_pending_receives()

    def resume_telegram_listener(self) -> None:
        """Restart the telegram listener after a learning task completes."""
        if self._has_telegram_listeners and not self.is_offline:
            self._start_telegram_listener()

    async def _telegram_listener_loop(self) -> None:
        """Continuously listen for EW/EWB telegrams and dispatch.

        When neo actuators are configured, listen via EWB_RCV (HACS 0.6 /
        library HA pattern) so spontaneous actuator status updates arrive.
        EWB_RCV also delivers EW button and sensor telegrams. Otherwise use
        EW_RCV_EX for transmitters and neo sensors.
        """
        try:
            while not self.is_offline and self._has_telegram_listeners:
                try:
                    if self._devices_of_type(ENTRY_TYPE_NEO_ACTUATOR):
                        # Stay in EWB_RCV until a telegram arrives or this task
                        # is cancelled. 0.4 releases the request on cancel.
                        telegram = await self.transceiver.receive_ewb_telegram(
                            device_type_for_serial=self._actuator_type_for_serial,
                        )
                    else:
                        telegram = await self.transceiver.receive_telegram()
                    self._offer_learning_telegram(telegram)
                    if telegram is None:
                        if not self.transceiver.is_connected:
                            self._handle_disconnect()
                            break
                        await asyncio.sleep(_RECEIVE_RETRY_INTERVAL)
                        continue
                    self._dispatch_telegram(telegram)
                except asyncio.CancelledError:
                    break
                except (OSError, TimeoutError) as err:
                    _LOGGER.debug("Telegram listener error: %s", err)
                    await asyncio.sleep(_RECEIVE_RETRY_INTERVAL)
                except Exception:
                    _LOGGER.exception("Unexpected error in telegram listener")
                    await asyncio.sleep(1.0)
        finally:
            await self._clear_listener_task()

    def _actuator_type_for_serial(self, serial: bytes) -> int | None:
        """Return the EWB device type the library needs to parse ``EWB_RCV``.

        Enabled entities win, because they already know the type code. If
        every actuator entity is disabled, the type is read from the config
        subentry so the receive can still be decoded.
        """
        for entity in list(self._actuator_entities):
            if _serial_hex_matches(serial, entity.actuator_serial):
                return int(entity.device_type_code)
        serial_hex = serial.hex().lower()
        for device in get_devices(self.config_entry):
            if device.data.get(CONF_ENTRY_TYPE) != ENTRY_TYPE_NEO_ACTUATOR:
                continue
            stored = device.data.get(CONF_ACTUATOR_SERIAL)
            if isinstance(stored, str) and stored.lower() == serial_hex:
                type_code = device.data.get(CONF_DEVICE_TYPE_CODE)
                return int(type_code) if type_code is not None else None
        return None

    def fire_device_event(
        self,
        easywave_device_id: str,
        event_type: str,
        **event_data: Any,
    ) -> None:
        """Fire ``easywave_event`` for one Easywave device id.

        Automations match the Home Assistant device-registry id, not the
        config-subentry id. The lookup is scoped to this config entry.
        A child that is only linked through ``via_device`` is accepted when
        its gateway belongs to the same entry. Missing devices are skipped:
        an event without a registry id cannot be matched by a trigger.
        """
        device_registry = dr.async_get(self.hass)
        device_entry = device_registry.async_get_device_by_identifier(
            (DOMAIN, easywave_device_id), self.config_entry.entry_id
        )
        if device_entry is None:
            for candidate in device_registry.async_get_devices(
                identifiers={(DOMAIN, easywave_device_id)}
            ):
                if (
                    candidate.via_device_id
                    and (via := device_registry.async_get(candidate.via_device_id))
                    and via.config_entry_id == self.config_entry.entry_id
                ):
                    device_entry = candidate
                    break
        if device_entry is None:
            return
        self.hass.bus.async_fire(
            EVENT_EASYWAVE,
            {
                "device_id": device_entry.id,
                "type": event_type,
                **event_data,
            },
        )
