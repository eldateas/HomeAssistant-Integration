"""Route one received telegram to entities and to device automations.

The listener in ``coordinator`` calls ``_dispatch_telegram`` for every
event. Device ids come from config subentries, not from the entities that
happen to be enabled. Disabled entities therefore still produce button and
battery events. Entity handlers only update state.

``0x80`` is a low-battery push. The codec still reports button A, so that
push must not update the last-button entity or fire ``button_press``. The
following release belongs to the same warning and is not a button release.
Ignored button telegrams (learn, delete, reset, timer) are dropped.
Ignored sensor measurements are kept: neo sensors would otherwise stay
unknown.
"""

import logging

from easywave_home_control.codec import (
    ButtonPushEvent,
    ButtonReleaseEvent,
    EwbRcvEvent,
    EwbStateChangeEvent,
    SensorMeasurementPayload,
    SensorTelegramEvent,
)
from easywave_home_control.codec.sensors import SensorLearnPayload

from homeassistant.core import callback

from .const import (
    CONF_SENSOR_SERIAL,
    CONF_TRANSMITTER_SERIAL,
    ENTRY_TYPE_NEO_SENSOR,
    ENTRY_TYPE_TRANSMITTER,
    EVENT_TYPE_BUTTON_PRESS,
    EVENT_TYPE_BUTTON_RELEASE,
)

_LOGGER = logging.getLogger(__name__)


def _serial_hex_matches(device_serial: bytes, configured_serial: str) -> bool:
    """Return True when a telegram serial matches configured device data."""
    return device_serial.hex().lower() == configured_serial.lower()


class EasywaveDispatchMixin:
    """Methods mixed into ``EasywaveCoordinator``.

    Attributes used here (``_batteries``, entity lists, ``fire_device_event``,
    ``_device_id_for_serial``) live on the coordinator.
    """

    def _dispatch_telegram(self, event: EwbRcvEvent) -> None:
        """Send one codec event to the matching handler.

        Unknown event types are logged and ignored. A second receive is never
        opened from this path.
        """
        if isinstance(event, ButtonPushEvent):
            if not event.should_ignore:
                self._dispatch_button_push(event)
        elif isinstance(event, ButtonReleaseEvent):
            self._dispatch_button_release(event)
        elif isinstance(event, SensorTelegramEvent):
            self._dispatch_sensor_telegram(event)
        elif isinstance(event, EwbStateChangeEvent):
            self._dispatch_actuator_state(event)
        else:
            _LOGGER.debug("Unhandled telegram event type: %s", type(event).__name__)

    def _emit_battery_change(self, device_id: str, event: ButtonPushEvent) -> None:
        """Ask the library tracker whether this push changes battery state.

        The tracker emits ``battery_low`` immediately and ``battery_normal``
        only after two later pushes that are not low. The first healthy
        push before any warning stores ``ok`` and emits nothing. Entities
        mirror ``battery_state`` afterwards and do not fire these events
        themselves.
        """
        change = self._batteries.observe_push(device_id, event)
        if change is not None:
            self.fire_device_event(
                device_id, change.event_type, subtype=change.subtype
            )

    @callback
    def _dispatch_button_push(self, event: ButtonPushEvent) -> None:
        """Update transmitter entities and fire a button event when appropriate.

        The device id is resolved from the configured transmitter serial, so
        the event still fires when every entity of that device is disabled.
        A low-battery push updates battery state only. Learn-control pushes
        never reach this method: ``should_ignore`` drops them above.
        """
        serial_hex = event.transmitter_serial.hex()
        device_id = self._device_id_for_serial(
            ENTRY_TYPE_TRANSMITTER,
            CONF_TRANSMITTER_SERIAL,
            event.transmitter_serial,
        )
        if event.is_low_battery:
            if device_id is not None:
                self._emit_battery_change(device_id, event)
            else:
                _LOGGER.debug(
                    "Received EW low-battery from unknown transmitter: %s", serial_hex
                )
            for entity in list(self._transmitter_entities):
                if _serial_hex_matches(
                    event.transmitter_serial, entity.transmitter_serial
                ):
                    entity.handle_battery_status(True)
            return

        if device_id is not None:
            self._emit_battery_change(device_id, event)
        for entity in list(self._transmitter_entities):
            if _serial_hex_matches(event.transmitter_serial, entity.transmitter_serial):
                entity.handle_telegram(event)
                entity.handle_battery_status(False)
        if device_id is None:
            _LOGGER.debug("Received EW push from unknown transmitter: %s", serial_hex)
            return
        button_letter = "abcd"[event.button] if event.button < 4 else None
        if button_letter is not None:
            self.fire_device_event(
                device_id,
                EVENT_TYPE_BUTTON_PRESS,
                subtype=button_letter,
            )

    @callback
    def _dispatch_button_release(self, event: ButtonReleaseEvent) -> None:
        """Fire ``button_release`` unless this release closes a ``0x80`` pair.

        ``take_low_battery_release`` consumes the flag set by the preceding
        low-battery push. That release is not forwarded to entities, so a
        cover or switch mapping cannot treat it as a real button.
        """
        device_id = self._device_id_for_serial(
            ENTRY_TYPE_TRANSMITTER,
            CONF_TRANSMITTER_SERIAL,
            event.transmitter_serial,
        )
        if device_id is not None and self._batteries.take_low_battery_release(
            device_id
        ):
            return
        for entity in list(self._transmitter_entities):
            if _serial_hex_matches(event.transmitter_serial, entity.transmitter_serial):
                entity.handle_telegram(event)
        if device_id is not None:
            self.fire_device_event(
                device_id,
                EVENT_TYPE_BUTTON_RELEASE,
                subtype="released",
            )

    @callback
    def _dispatch_sensor_telegram(self, event: SensorTelegramEvent) -> None:
        """Apply a neo sensor measurement and its battery flag.

        Learn telegrams at runtime are ignored; they belong to the config
        flow. Measurements marked ``should_ignore`` are still stored so the
        sensor can leave ``unknown``. Battery events use the same tracker as
        transmitters and are fired before entities mirror the state.
        """
        serial_hex = event.sensor_serial.hex()
        if isinstance(event.payload, SensorLearnPayload):
            _LOGGER.debug(
                "Received EWneo learn telegram from %s at runtime",
                serial_hex,
            )
            return
        if not isinstance(event.payload, SensorMeasurementPayload):
            _LOGGER.debug(
                "Received EWneo telegram from %s with unsupported payload type %s",
                serial_hex,
                type(event.payload).__name__,
            )
            return

        device_id = self._device_id_for_serial(
            ENTRY_TYPE_NEO_SENSOR, CONF_SENSOR_SERIAL, event.sensor_serial
        )
        payload = event.payload
        if (
            device_id is not None
            and isinstance(payload, SensorMeasurementPayload)
            and payload.has_battery
        ):
            change = self._batteries.observe(
                device_id, low_battery=payload.battery_is_weak
            )
            if change is not None:
                self.fire_device_event(
                    device_id, change.event_type, subtype=change.subtype
                )

        matched = False
        for entity in list(self._sensor_entities):
            if _serial_hex_matches(event.sensor_serial, entity.sensor_serial):
                entity.handle_telegram(event)
                matched = True
        if device_id is not None:
            # Learned sensors only. max_interval is the next-telegram interval.
            # Disabled entities still schedule that timeout.
            self.note_sensor_measurement(event.sensor_serial, payload.max_interval)
        if not matched and device_id is None:
            _LOGGER.debug(
                "Received EWneo measurement from unknown sensor %s",
                serial_hex,
            )

    @callback
    def _dispatch_actuator_state(self, event: EwbStateChangeEvent) -> None:
        """Dispatch an EWB state change to matching actuator entities.

        Mode filtering is left to the entity (summary vs per-channel motor
        modes). Dropping mode!=0 here broke single-motor opening updates when
        firmware reported a non-zero mode byte.
        """
        serial_hex = event.receiver_serial.hex()
        matched = False
        for entity in list(self._actuator_entities):
            if not _serial_hex_matches(event.receiver_serial, entity.actuator_serial):
                continue
            entity.handle_state(event.state, mode=event.mode)
            matched = True
        if matched:
            # Spontaneous TM_IT_EWBIDI_STATE (NOTIFY-STATE). The receiver is
            # on the air again even when the last Query-State timed out.
            self.note_actuator_reachability(
                serial_hex, reachable=True, reason="NOTIFY-STATE"
            )
            _LOGGER.debug(
                "Dispatched EWB state …%s mode=%s → %s",
                serial_hex[-8:],
                event.mode,
                type(event.state).__name__,
            )
        else:
            _LOGGER.debug(
                "Received EWB state from unknown actuator: %s (mode=%s)",
                serial_hex,
                event.mode,
            )

