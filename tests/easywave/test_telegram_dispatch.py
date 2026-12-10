"""Telegram routing without a running Home Assistant instance.

These cover the same receive rules as the Core telegram-dispatch tests:
button events survive disabled entities, ``0x80`` is not a button, and a
sensor measurement marked ignored is still delivered.
"""

from __future__ import annotations

from types import SimpleNamespace

from easywave_home_control.codec import (
    ButtonFunction,
    ButtonPushEvent,
    ButtonReleaseEvent,
    EasywaveButton,
    EwbStateChangeEvent,
    SensorLearnPayload,
    SensorMeasurementPayload,
    SensorPayloadFormat,
    SensorTelegramEvent,
    UnknownEwbRcvEvent,
)
from easywave_home_control.codec.common import TimerDuration
from easywave_home_control.codec.states import SwitchOnOffState, SwitchPosition

from .component import CONFIGURED_DEVICES, load, make_coordinator

const = load("const")
SERIAL = "aa" * 16
SENSOR = "bb" * 16
ACTUATOR = "cc" * 16


def setup_function() -> None:
    CONFIGURED_DEVICES.clear()


class _Entity:
    def __init__(self, **fields: object) -> None:
        self.__dict__.update(fields)
        self.telegrams: list[object] = []
        self.releases: list[object] = []
        self.battery: list[bool] = []
        self.states: list[tuple[object, int]] = []

    def handle_telegram(self, event: object) -> None:
        self.telegrams.append(event)

    def handle_battery_status(self, is_low: bool) -> None:
        self.battery.append(is_low)

    def handle_state(self, state: object, mode: int) -> None:
        self.states.append((state, mode))


def _device(entry_type: str, serial_key: str, serial: str) -> None:
    CONFIGURED_DEVICES.append(
        SimpleNamespace(
            device_id=f"{entry_type}_{serial}",
            data={
                const.CONF_ENTRY_TYPE: entry_type,
                serial_key: serial,
            },
        )
    )


def _push(
    serial: str = SERIAL,
    *,
    button: EasywaveButton = EasywaveButton.A,
    function: ButtonFunction = ButtonFunction.DEFAULT,
    should_ignore: bool = False,
) -> ButtonPushEvent:
    return ButtonPushEvent(
        transmitter_serial=bytes.fromhex(serial),
        button=button,
        function=function,
        should_ignore=should_ignore,
    )


def _measurement(
    serial: str = SENSOR, *, should_ignore: bool = False, battery_level: int = 7
) -> SensorTelegramEvent:
    return SensorTelegramEvent(
        sensor_serial=bytes.fromhex(serial),
        payload=SensorMeasurementPayload(
            version=0,
            has_battery=True,
            battery_level=battery_level,
            wire_measurement_type=4,
            measurement_type=4,
            payload_format=SensorPayloadFormat.TABLE6,
            should_ignore=should_ignore,
            has_reference=False,
            raw_value=5989,
            reference_value=0,
            max_interval=TimerDuration(0, 0, 15.0),
        ),
    )


def _types(coordinator: object) -> list[str]:
    return [str(data["type"]) for _name, data in coordinator.hass.fired]


def test_button_press_fires_without_entities() -> None:
    """A configured transmitter fires button_press when no entity is enabled."""
    _device(const.ENTRY_TYPE_TRANSMITTER, const.CONF_TRANSMITTER_SERIAL, SERIAL)
    coordinator = make_coordinator()
    coordinator._dispatch_telegram(_push())
    assert _types(coordinator) == [const.EVENT_TYPE_BUTTON_PRESS]
    assert coordinator.hass.fired[0][1]["subtype"] == "a"


def test_low_battery_push_is_not_a_button() -> None:
    """``0x80`` emits battery_low. The following release is consumed."""
    _device(const.ENTRY_TYPE_TRANSMITTER, const.CONF_TRANSMITTER_SERIAL, SERIAL)
    entity = _Entity(transmitter_serial=SERIAL)
    coordinator = make_coordinator()
    coordinator._transmitter_entities.append(entity)
    coordinator._dispatch_telegram(
        _push(function=ButtonFunction.LOW_BATTERY)
    )
    coordinator._dispatch_telegram(
        ButtonReleaseEvent(transmitter_serial=bytes.fromhex(SERIAL))
    )
    assert _types(coordinator) == [const.EVENT_TYPE_BATTERY_LOW]
    assert coordinator.hass.fired[0][1]["subtype"] == "low"
    assert entity.telegrams == []
    assert entity.battery == [True]


def test_low_battery_recovers_after_two_healthy_pushes() -> None:
    """battery_normal waits for two later pushes that are not low."""
    _device(const.ENTRY_TYPE_TRANSMITTER, const.CONF_TRANSMITTER_SERIAL, SERIAL)
    coordinator = make_coordinator()
    coordinator._dispatch_telegram(_push(function=ButtonFunction.LOW_BATTERY))
    coordinator._dispatch_telegram(_push(button=EasywaveButton.B))
    assert _types(coordinator) == [
        const.EVENT_TYPE_BATTERY_LOW,
        const.EVENT_TYPE_BUTTON_PRESS,
    ]
    coordinator._dispatch_telegram(_push(button=EasywaveButton.C))
    assert const.EVENT_TYPE_BATTERY_NORMAL in _types(coordinator)
    assert coordinator.battery_state(f"transmitter_{SERIAL}") == "ok"


def test_repeated_low_battery_does_not_fire_again() -> None:
    """A second warning while already low does not emit another event."""
    _device(const.ENTRY_TYPE_TRANSMITTER, const.CONF_TRANSMITTER_SERIAL, SERIAL)
    coordinator = make_coordinator()
    coordinator._dispatch_telegram(_push(function=ButtonFunction.LOW_BATTERY))
    coordinator._dispatch_telegram(_push(function=ButtonFunction.LOW_BATTERY))
    assert _types(coordinator) == [const.EVENT_TYPE_BATTERY_LOW]


def test_unknown_transmitter_is_ignored() -> None:
    """A serial that is not configured produces no event and no entity call."""
    _device(const.ENTRY_TYPE_TRANSMITTER, const.CONF_TRANSMITTER_SERIAL, SERIAL)
    entity = _Entity(transmitter_serial=SERIAL)
    coordinator = make_coordinator()
    coordinator._transmitter_entities.append(entity)
    coordinator._dispatch_telegram(_push(serial="dd" * 16, button=EasywaveButton.B))
    assert coordinator.hass.fired == []
    assert entity.telegrams == []


def test_learn_control_push_is_dropped() -> None:
    """Learn, delete, reset, and timer pushes are not button presses."""
    _device(const.ENTRY_TYPE_TRANSMITTER, const.CONF_TRANSMITTER_SERIAL, SERIAL)
    coordinator = make_coordinator()
    coordinator._dispatch_telegram(_push(should_ignore=True))
    assert coordinator.hass.fired == []


def test_button_release_fires_when_it_is_not_a_battery_pair() -> None:
    """A normal release is forwarded to entities and to automations."""
    _device(const.ENTRY_TYPE_TRANSMITTER, const.CONF_TRANSMITTER_SERIAL, SERIAL)
    entity = _Entity(transmitter_serial=SERIAL.upper())
    coordinator = make_coordinator()
    coordinator._transmitter_entities.append(entity)
    coordinator._dispatch_telegram(
        ButtonReleaseEvent(transmitter_serial=bytes.fromhex(SERIAL))
    )
    assert entity.telegrams
    assert _types(coordinator) == [const.EVENT_TYPE_BUTTON_RELEASE]


def test_sensor_learn_telegram_is_ignored_at_runtime() -> None:
    """A learn payload belongs to the config flow, not to live entities."""
    _device(const.ENTRY_TYPE_NEO_SENSOR, const.CONF_SENSOR_SERIAL, SENSOR)
    entity = _Entity(sensor_serial=SENSOR)
    coordinator = make_coordinator()
    coordinator._sensor_entities.append(entity)
    coordinator._dispatch_telegram(
        SensorTelegramEvent(
            sensor_serial=bytes.fromhex(SENSOR),
            payload=SensorLearnPayload(
                version=0,
                has_battery=True,
                battery_level=7,
                capabilities=0x30,
            ),
        )
    )
    assert entity.telegrams == []
    assert coordinator.hass.fired == []


def test_ignored_sensor_measurement_is_still_delivered() -> None:
    """``should_ignore`` on a measurement must not leave the sensor unknown."""
    _device(const.ENTRY_TYPE_NEO_SENSOR, const.CONF_SENSOR_SERIAL, SENSOR)
    entity = _Entity(sensor_serial=SENSOR)
    coordinator = make_coordinator()
    coordinator._sensor_entities.append(entity)
    coordinator._dispatch_telegram(_measurement(should_ignore=True))
    assert len(entity.telegrams) == 1


def test_sensor_battery_event_uses_the_tracker() -> None:
    """A weak neo-sensor battery fires battery_low before entities mirror it."""
    _device(const.ENTRY_TYPE_NEO_SENSOR, const.CONF_SENSOR_SERIAL, SENSOR)
    coordinator = make_coordinator()
    coordinator._dispatch_telegram(_measurement(battery_level=0))
    assert _types(coordinator) == [const.EVENT_TYPE_BATTERY_LOW]


def test_unknown_sensor_payload_and_event_are_ignored() -> None:
    """Unsupported payloads and unknown event types do not raise."""
    coordinator = make_coordinator()
    coordinator._dispatch_telegram(
        SensorTelegramEvent(
            sensor_serial=bytes.fromhex(SENSOR),
            payload=SimpleNamespace(),  # type: ignore[arg-type]
        )
    )
    coordinator._dispatch_telegram(
        UnknownEwbRcvEvent(info_type=9, serial=b"", info_data=b"")
    )
    assert coordinator.hass.fired == []


def test_actuator_state_reaches_entity_for_nonzero_mode() -> None:
    """Mode filtering stays on the entity. Dispatch does not drop mode != 0."""
    entity = _Entity(actuator_serial=ACTUATOR)
    coordinator = make_coordinator()
    coordinator._actuator_entities.append(entity)
    state = SwitchOnOffState(pulse_counter=0, position=SwitchPosition.ON)
    coordinator._dispatch_telegram(
        EwbStateChangeEvent(
            receiver_serial=bytes.fromhex(ACTUATOR),
            mode=2,
            state=state,
        )
    )
    assert entity.states == [(state, 2)]
