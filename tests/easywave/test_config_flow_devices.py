"""Learn-telegram acceptance used by the device config flow."""

from __future__ import annotations

from easywave_home_control.codec import (
    ButtonFunction,
    ButtonPushEvent,
    ButtonReleaseEvent,
    EasywaveButton,
    SensorLearnPayload,
    SensorTelegramEvent,
)

from .component import load

device_flow = load("config_flow_device")
SERIAL = bytes.fromhex("aa" * 16)


def _push(
    *,
    function: ButtonFunction = ButtonFunction.DEFAULT,
    should_ignore: bool = False,
) -> ButtonPushEvent:
    return ButtonPushEvent(
        transmitter_serial=SERIAL,
        button=EasywaveButton.A,
        function=function,
        should_ignore=should_ignore,
    )


def test_learned_transmitter_rejects_low_battery_and_learn_control() -> None:
    """``0x80`` and learn-control pushes are not a new transmitter."""
    assert device_flow._normalize_learned_transmitter(_push()) == {
        "serial": SERIAL,
        "button": EasywaveButton.A,
    }
    assert (
        device_flow._normalize_learned_transmitter(
            _push(function=ButtonFunction.LOW_BATTERY)
        )
        is None
    )
    assert (
        device_flow._normalize_learned_transmitter(_push(should_ignore=True)) is None
    )
    assert (
        device_flow._normalize_learned_transmitter(
            ButtonReleaseEvent(transmitter_serial=SERIAL)
        )
        is None
    )


def test_learned_sensor_accepts_a_learn_payload() -> None:
    """A sensor learn telegram exposes temperature and humidity capability."""
    learned = device_flow._normalize_learned_sensor(
        SensorTelegramEvent(
            sensor_serial=SERIAL,
            payload=SensorLearnPayload(
                version=0,
                has_battery=True,
                battery_level=7,
                capabilities=0x30,
            ),
        )
    )
    assert learned is not None
    assert learned["measures_temperature"] is True
    assert learned["measures_humidity"] is True
    assert learned["has_battery"] is True


def test_learned_sensor_rejects_a_button() -> None:
    """A transmitter push is not a neo sensor."""
    assert device_flow._normalize_learned_sensor(_push()) is None
