"""Neo sensors go unavailable after twice the announced next telegram."""

from __future__ import annotations

from types import SimpleNamespace

from easywave_home_control.codec import SensorMeasurementPayload, SensorTelegramEvent
from easywave_home_control.codec.common import TimerDuration
from easywave_home_control.codec.sensors import SensorPayloadFormat

from .component import CONFIGURED_DEVICES, load, make_coordinator

const = load("const")
SENSOR = "bb" * 16


def setup_function() -> None:
    CONFIGURED_DEVICES.clear()


def _sensor(serial: str = SENSOR) -> None:
    CONFIGURED_DEVICES.append(
        SimpleNamespace(
            device_id=f"neo_sensor_{serial}",
            data={
                const.CONF_ENTRY_TYPE: const.ENTRY_TYPE_NEO_SENSOR,
                const.CONF_SENSOR_SERIAL: serial,
            },
        )
    )


def _measurement(interval: TimerDuration, serial: str = SENSOR) -> SensorTelegramEvent:
    return SensorTelegramEvent(
        sensor_serial=bytes.fromhex(serial),
        payload=SensorMeasurementPayload(
            version=0,
            has_battery=True,
            battery_level=7,
            wire_measurement_type=4,
            measurement_type=4,
            payload_format=SensorPayloadFormat.TABLE6,
            should_ignore=False,
            has_reference=False,
            raw_value=5989,
            reference_value=0,
            max_interval=interval,
        ),
    )


def test_twice_the_announced_window_marks_the_sensor_unavailable() -> None:
    """15 minutes on the wire becomes a 30 minute deadline."""
    _sensor()
    coordinator = make_coordinator()
    written: list[str] = []
    coordinator._sensor_entities.append(
        SimpleNamespace(
            sensor_serial=SENSOR,
            handle_telegram=lambda _event: None,
            async_write_ha_state=lambda: written.append(SENSOR),
        )
    )
    coordinator._dispatch_telegram(_measurement(TimerDuration(1, 0, 15.0)))
    deadline = coordinator.hass.called_later[0]
    assert deadline["delay"] == 30 * 60
    assert coordinator.is_sensor_reachable(SENSOR) is True
    deadline["action"](None)
    assert coordinator.is_sensor_reachable(SENSOR) is False
    assert written == [SENSOR]


def test_a_new_measurement_cancels_the_open_window() -> None:
    """A second measurement replaces the deadline that has not fired yet."""
    _sensor()
    coordinator = make_coordinator()
    coordinator._dispatch_telegram(_measurement(TimerDuration(1, 0, 15.0)))
    first = coordinator.hass.called_later[0]
    coordinator._dispatch_telegram(_measurement(TimerDuration(1, 0, 15.0)))
    assert first["cancelled"] is True
    assert coordinator.hass.called_later[-1]["cancelled"] is False
    assert coordinator.is_sensor_reachable(SENSOR) is True


def test_a_measurement_after_a_miss_restores_availability() -> None:
    """The next telegram clears the outage and starts a new window."""
    _sensor()
    coordinator = make_coordinator()
    coordinator._dispatch_telegram(_measurement(TimerDuration(1, 0, 15.0)))
    coordinator.hass.called_later[0]["action"](None)
    assert coordinator.is_sensor_reachable(SENSOR) is False
    coordinator._dispatch_telegram(_measurement(TimerDuration(1, 0, 15.0)))
    assert coordinator.is_sensor_reachable(SENSOR) is True
    assert coordinator.hass.called_later[-1]["cancelled"] is False


def test_unknown_sensor_and_a_zero_window_do_not_arm_a_deadline() -> None:
    """Only a learned sensor with a real next-telegram window is watched."""
    coordinator = make_coordinator()
    coordinator._dispatch_telegram(_measurement(TimerDuration(1, 0, 15.0)))
    assert coordinator.hass.called_later == []
    _sensor()
    coordinator._dispatch_telegram(_measurement(TimerDuration(0, 0, 15.0)))
    assert coordinator.hass.called_later == []
    assert coordinator.is_sensor_reachable(SENSOR) is True


def test_a_dead_stick_pauses_the_window_and_reconnect_starts_it_again() -> None:
    """Gateway loss does not count as a missing sensor."""
    _sensor()
    coordinator = make_coordinator()
    coordinator._dispatch_telegram(_measurement(TimerDuration(1, 0, 15.0)))
    first = coordinator.hass.called_later[0]
    coordinator._handle_disconnect()
    assert first["cancelled"] is True
    assert coordinator.is_sensor_reachable(SENSOR) is True
    coordinator._on_transceiver_connected()
    restarted = coordinator.hass.called_later[-1]
    assert restarted["cancelled"] is False
    assert restarted["delay"] == 30 * 60
    assert coordinator.is_sensor_reachable(SENSOR) is True
