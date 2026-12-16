"""15-minute Query-State outage check for Easywave neo actuators."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace

from easywave_home_control.codec import EwbStateChangeEvent

from .component import CONFIGURED_DEVICES, load, make_coordinator

const = load("const")
SERIAL = "ab" * 16
OTHER = "cd" * 16
GATEWAY = "11" * 16


def setup_function() -> None:
    CONFIGURED_DEVICES.clear()


def _run(coro):  # noqa: ANN001
    return asyncio.run(coro)


def _actuator(serial: str = SERIAL) -> str:
    device_id = f"ewneo_switch_{serial}"
    CONFIGURED_DEVICES.append(
        SimpleNamespace(
            device_id=device_id,
            data={
                const.CONF_ENTRY_TYPE: const.ENTRY_TYPE_NEO_ACTUATOR,
                const.CONF_ACTUATOR_SERIAL: serial,
                const.CONF_GATEWAY_SERIAL: GATEWAY,
                const.CONF_DEVICE_TYPE_CODE: const.DEVICE_TYPE_CODE_SWITCH,
            },
        )
    )
    return device_id


def test_status_check_stays_unregistered_without_a_learned_neo_actuator() -> None:
    """Sensors and other devices do not register the Query-State timer."""
    CONFIGURED_DEVICES.append(
        SimpleNamespace(
            device_id="neo_sensor_" + SERIAL,
            data={
                const.CONF_ENTRY_TYPE: const.ENTRY_TYPE_NEO_SENSOR,
                const.CONF_SENSOR_SERIAL: SERIAL,
            },
        )
    )
    coordinator = make_coordinator()
    coordinator._schedule_actuator_status()
    assert coordinator.hass.tracked_intervals == []
    assert coordinator._actuator_status_cancel is None


def test_status_check_is_scheduled_every_15_minutes() -> None:
    """The outage check is one coordinator interval, not a stored option."""
    _actuator()
    coordinator = make_coordinator()
    coordinator._schedule_actuator_status()
    action, interval = coordinator.hass.tracked_intervals[0]
    assert action == coordinator._run_actuator_status
    assert interval == timedelta(minutes=15)
    coordinator._cancel_actuator_status()
    coordinator._cancel_actuator_status()
    assert coordinator._actuator_status_cancel is None


def test_outage_check_asks_one_mode_and_startup_asks_the_rest() -> None:
    """A 15-minute pass proves the receiver is there. Startup still reads every mode."""
    device_id = _actuator()
    coordinator = make_coordinator()
    asked: list[tuple[str, int]] = []

    async def _query(*_args: object, **kwargs: object) -> object:
        asked.append(("q", int(kwargs["mode"])))
        return object()

    coordinator.transceiver.ewb_query_state = _query
    coordinator._actuator_entities.append(
        SimpleNamespace(
            device_id=device_id,
            actuator_serial=SERIAL,
            startup_query_modes=lambda: (0, 2),
            handle_state=lambda _state, mode: None,
        )
    )

    async def _check() -> None:
        await coordinator._run_actuator_status(None)
        worker = coordinator._actuator_query_worker
        assert worker is not None
        await worker
        await coordinator.async_query_actuator_device(device_id)

    _run(_check())
    assert asked == [("q", 0), ("q", 0), ("q", 2)]


def test_queries_wait_out_learning_and_then_run() -> None:
    """A learn lock must not leave the Query-State queue stuck."""
    device_id = _actuator()
    coordinator_mod = load("coordinator")
    coordinator = make_coordinator()
    asked: list[int] = []

    async def _query(*_args: object, **_kwargs: object) -> object:
        asked.append(1)
        return object()

    async def _sleep(_delay: float) -> None:
        coordinator.end_learning()

    coordinator.transceiver.ewb_query_state = _query

    async def _check() -> None:
        coordinator_mod.asyncio.sleep = _sleep
        assert await coordinator.begin_learning()
        coordinator._enqueue_actuator_query(device_id)
        for _ in range(4):
            await asyncio.sleep(0)
            if asked:
                break

    try:
        _run(_check())
    finally:
        coordinator_mod.asyncio.sleep = asyncio.sleep
    assert asked == [1]
    assert coordinator.is_learning_busy() is False


def test_reachability_refreshes_only_that_actuator() -> None:
    """A missed answer does not rewrite transmitters or other actuators."""
    coordinator = make_coordinator()
    written: list[str] = []

    def _writer(serial: str):
        def _write() -> None:
            written.append(serial)

        return _write

    coordinator._actuator_entities.extend(
        [
            SimpleNamespace(
                actuator_serial=SERIAL, async_write_ha_state=_writer(SERIAL)
            ),
            SimpleNamespace(
                actuator_serial=OTHER, async_write_ha_state=_writer(OTHER)
            ),
        ]
    )
    coordinator.note_actuator_reachability(
        SERIAL, reachable=False, reason="EWB_QUERY_STATE"
    )
    coordinator.note_actuator_reachability(
        SERIAL, reachable=False, reason="EWB_QUERY_STATE"
    )
    assert written == [SERIAL]


def test_silent_actuator_becomes_unavailable() -> None:
    """Query-State with no answer marks that receiver unavailable."""
    device_id = _actuator()
    coordinator = make_coordinator()
    asked: list[int] = []

    async def _query(*_args: object, **kwargs: object) -> None:
        asked.append(int(kwargs["mode"]))
        return None

    coordinator.transceiver.ewb_query_state = _query
    coordinator._actuator_entities.append(
        SimpleNamespace(
            device_id=device_id,
            startup_query_modes=lambda: (0, 2),
        )
    )

    async def _check() -> None:
        await coordinator.async_query_actuator_device(device_id)

    _run(_check())
    assert asked == [0]
    assert coordinator.is_actuator_reachable(SERIAL) is False


def test_status_pass_asks_every_configured_actuator() -> None:
    """One timer fire queries each neo actuator, then stops on a busy stick."""
    _actuator(SERIAL)
    _actuator(OTHER)
    coordinator = make_coordinator()
    asked: list[str] = []

    async def _query(*_args: object, **_kwargs: object) -> object:
        asked.append("hit")
        return object()

    async def _pending() -> None:
        return None

    coordinator.transceiver.ewb_query_state = _query

    async def _check() -> None:
        await coordinator._run_actuator_status(None)
        worker = coordinator._actuator_query_worker
        assert worker is not None
        await worker
        coordinator._actuator_query_jobs.append(_pending)
        await coordinator._run_actuator_status(None)

    _run(_check())
    assert asked == ["hit", "hit"]
    assert coordinator.is_actuator_reachable(SERIAL) is True
    assert coordinator.is_actuator_reachable(OTHER) is True
    assert coordinator._actuator_query_jobs == [_pending]


def test_notify_state_and_answered_command_restore_availability() -> None:
    """A spontaneous state or a successful command clears the outage."""
    coordinator = make_coordinator()
    _actuator()
    entity = SimpleNamespace(actuator_serial=SERIAL, states=[])

    def _handle(state: object, mode: int) -> None:
        entity.states.append((state, mode))

    entity.handle_state = _handle
    coordinator._actuator_entities.append(entity)
    coordinator.note_actuator_reachability(
        SERIAL, reachable=False, reason="EWB_QUERY_STATE"
    )

    async def _command(*_args: object, **_kwargs: object) -> object:
        return object()

    coordinator.transceiver.ewb_change_state = _command

    async def _restore() -> None:
        coordinator._dispatch_telegram(
            EwbStateChangeEvent(
                receiver_serial=bytes.fromhex(SERIAL),
                mode=0,
                state=object(),
            )
        )
        assert coordinator.is_actuator_reachable(SERIAL) is True
        coordinator.note_actuator_reachability(
            SERIAL, reachable=False, reason="EWB_QUERY_STATE"
        )
        await coordinator.async_ewb_change_state(
            gateway_serial=GATEWAY,
            actuator_serial=SERIAL,
            device_type_code=const.DEVICE_TYPE_CODE_SWITCH,
            mode=0,
            command=object(),
        )

    _run(_restore())
    assert coordinator.is_actuator_reachable(SERIAL) is True
    assert len(entity.states) == 2


def test_unanswered_command_marks_the_actuator_unavailable() -> None:
    """A manual command that gets no answer is the same outage signal."""
    coordinator = make_coordinator()

    async def _command(*_args: object, **_kwargs: object) -> None:
        return None

    coordinator.transceiver.ewb_change_state = _command

    async def _send() -> None:
        await coordinator.async_ewb_change_state(
            gateway_serial=GATEWAY,
            actuator_serial=SERIAL,
            device_type_code=const.DEVICE_TYPE_CODE_SWITCH,
            mode=0,
            command=object(),
        )

    _run(_send())
    assert coordinator.is_actuator_reachable(SERIAL) is False


def test_offline_link_is_not_an_actuator_outage() -> None:
    """A dead RX11 must not be recorded as a missing receiver."""
    device_id = _actuator()
    coordinator = make_coordinator()
    coordinator.note_actuator_reachability(
        SERIAL, reachable=True, reason="EWB_QUERY_STATE"
    )
    coordinator.is_offline = True

    async def _query(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("offline query must not reach the stick")

    coordinator.transceiver.ewb_query_state = _query
    coordinator.transceiver.ewb_change_state = _query

    async def _offline() -> None:
        await coordinator.async_query_actuator_device(device_id)
        await coordinator.async_ewb_change_state(
            gateway_serial=GATEWAY,
            actuator_serial=SERIAL,
            device_type_code=const.DEVICE_TYPE_CODE_SWITCH,
            mode=0,
            command=object(),
        )

    _run(_offline())
    assert coordinator.is_actuator_reachable(SERIAL) is True


def test_link_drop_during_query_does_not_mark_the_actuator() -> None:
    """The stick dying mid-query is a gateway failure, not a receiver failure."""
    device_id = _actuator()
    coordinator = make_coordinator()

    async def _query(*_args: object, **_kwargs: object) -> None:
        coordinator.is_offline = True
        return None

    coordinator.transceiver.ewb_query_state = _query

    async def _drop() -> None:
        await coordinator.async_query_actuator_device(device_id)

    _run(_drop())
    assert coordinator.is_actuator_reachable(SERIAL) is True
