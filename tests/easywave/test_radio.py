"""Factory-serial pools and EWB command rules on the radio mixin."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from .component import CONFIGURED_DEVICES, load

const = load("const")
radio = load("coordinator_radio")
SERIAL = "ab" * 16


def setup_function() -> None:
    CONFIGURED_DEVICES.clear()


class _Radio(radio.EasywaveRadioMixin):
    def __init__(self) -> None:
        self.config_entry = object()
        self.transceiver = SimpleNamespace()
        self.is_offline = False
        self._actuator_entities = []


class _Actuator:
    def __init__(self, serial: str, type_code: int, channel: int | None) -> None:
        self.actuator_serial = serial
        self.device_type_code = type_code
        self._channel = channel
        self.states: list[tuple[object, int]] = []

    def handle_state(self, state: object, mode: int) -> None:
        self.states.append((state, mode))


def _run(coro):  # noqa: ANN001
    return asyncio.run(coro)


def test_allocation_skips_used_and_empty_slots() -> None:
    """An empty index is skipped. A stored index is not reused."""
    CONFIGURED_DEVICES.append(
        SimpleNamespace(
            data={
                const.CONF_ENTRY_TYPE: const.ENTRY_TYPE_RECEIVER,
                const.CONF_RX11_INDEX: 0,
            }
        )
    )
    host = _Radio()
    reads: list[int] = []

    async def _serial(index: int) -> bytes | None:
        reads.append(index)
        if index == 1:
            return None
        return bytes.fromhex(SERIAL)

    host.transceiver.get_ew_gateway_serial = _serial
    allocated = _run(host.async_allocate_ew_gateway())
    assert reads == [1, 2]
    assert allocated == (2, bytes.fromhex(SERIAL))


def test_ew_and_ewb_pools_are_independent() -> None:
    """An EW index does not occupy the same number on the EWB pool."""
    CONFIGURED_DEVICES.append(
        SimpleNamespace(
            data={
                const.CONF_ENTRY_TYPE: const.ENTRY_TYPE_RECEIVER,
                const.CONF_RX11_INDEX: 0,
            }
        )
    )
    host = _Radio()

    async def _serial(_index: int) -> bytes:
        return bytes.fromhex(SERIAL)

    host.transceiver.get_ewb_gateway_serial = _serial
    assert _run(host.async_allocate_ewb_gateway()) == (0, bytes.fromhex(SERIAL))


def test_single_motor_summary_accepts_every_mode() -> None:
    """A summary entity has no channel and keeps non-zero mode bytes."""
    summary = _Actuator(SERIAL, const.DEVICE_TYPE_CODE_MOTOR, None)
    channel = _Actuator(SERIAL, const.DEVICE_TYPE_CODE_MOTOR, 0)
    matches = radio.EasywaveRadioMixin._entity_matches_mode
    assert matches(summary, 0) is True
    assert matches(summary, 2) is True
    assert matches(channel, 0) is True
    assert matches(channel, 2) is False


def test_dual_motor_channels_follow_full_state_modes() -> None:
    """Each channel takes its full-state mode. Mode 0 updates every channel."""
    first = _Actuator(SERIAL, const.DEVICE_TYPE_CODE_DUAL_MOTOR, 0)
    second = _Actuator(SERIAL, const.DEVICE_TYPE_CODE_DUAL_MOTOR, 1)
    matches = radio.EasywaveRadioMixin._entity_matches_mode
    assert matches(first, 0) is True
    assert matches(second, 0) is True
    assert matches(first, 2) is True
    assert matches(second, 2) is False
    assert matches(second, 10) is True


def test_filter_restore_clears_before_adding_unique_serials() -> None:
    """The hardware filter is emptied, then each gateway serial is added once."""
    gateway = "cd" * 16
    CONFIGURED_DEVICES.extend(
        [
            SimpleNamespace(
                data={
                    const.CONF_ENTRY_TYPE: const.ENTRY_TYPE_NEO_ACTUATOR,
                    const.CONF_GATEWAY_SERIAL: gateway,
                }
            ),
            SimpleNamespace(
                data={
                    const.CONF_ENTRY_TYPE: const.ENTRY_TYPE_NEO_ACTUATOR,
                    const.CONF_GATEWAY_SERIAL: gateway.upper(),
                }
            ),
        ]
    )
    host = _Radio()
    added: list[bytes] = []

    async def _clear() -> None:
        added.append(b"clear")

    async def _add(serial: bytes) -> bool:
        added.append(serial)
        return True

    host.transceiver.ewb_clear_gateway_filter = _clear
    host.transceiver.ewb_add_gateway_filter = _add
    _run(host.async_restore_ewb_filters())
    assert added == [b"clear", bytes.fromhex(gateway)]


def test_query_false_means_the_actuator_did_not_answer() -> None:
    """None from the library stops further mode queries for that device."""
    host = _Radio()
    entity = _Actuator(SERIAL, const.DEVICE_TYPE_CODE_SWITCH, None)
    host._actuator_entities.append(entity)

    async def _query(*_args: object, **_kwargs: object) -> None:
        return None

    host.transceiver.ewb_query_state = _query
    answered = _run(
        host.async_query_actuator_state(
            gateway_serial="11" * 16,
            actuator_serial=SERIAL,
            device_type_code=const.DEVICE_TYPE_CODE_SWITCH,
            mode=0,
        )
    )
    assert answered is False
    assert entity.states == []
