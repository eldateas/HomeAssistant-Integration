"""Coordinator link, listener, and learning behavior without Home Assistant."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from .component import (
    CONFIGURED_DEVICES,
    UpdateFailed,
    load,
    make_coordinator,
)

const = load("const")
SERIAL = "aa" * 16


def setup_function() -> None:
    CONFIGURED_DEVICES.clear()


def _transmitter() -> None:
    CONFIGURED_DEVICES.append(
        SimpleNamespace(
            device_id=f"transmitter_{SERIAL}",
            data={
                const.CONF_ENTRY_TYPE: const.ENTRY_TYPE_TRANSMITTER,
                const.CONF_TRANSMITTER_SERIAL: SERIAL,
            },
        )
    )


def _run(coro):  # noqa: ANN001
    return asyncio.run(coro)


def test_setup_waits_until_the_stick_connects() -> None:
    """A missing stick raises UpdateFailed so setup becomes not-ready."""
    coordinator = make_coordinator(connected=False)

    async def _connect() -> bool:
        return False

    coordinator.transceiver.connect = _connect

    async def _setup() -> None:
        await coordinator._async_setup()

    try:
        _run(_setup())
    except UpdateFailed as err:
        assert "not found" in str(err)
    else:
        raise AssertionError("setup should wait for the stick")


def test_setup_records_baseline_without_a_startup_event() -> None:
    """The first successful connect does not emit gateway_connected."""
    coordinator = make_coordinator()

    async def _filters() -> None:
        return None

    coordinator.async_restore_ewb_filters = _filters
    _run(coordinator._async_setup())
    assert coordinator.hass.fired == []
    assert coordinator.is_offline is False


def test_disconnect_clears_the_path_and_fires_once() -> None:
    """Offline data stores device_path None and one disconnect event."""
    coordinator = make_coordinator()
    coordinator._handle_disconnect()
    assert coordinator.data == {"is_connected": False, "device_path": None}
    assert [item[1]["type"] for item in coordinator.hass.fired] == [
        const.EVENT_TYPE_GATEWAY_DISCONNECTED
    ]
    coordinator._handle_disconnect()
    assert len(coordinator.hass.fired) == 1


def test_gateway_events_wait_until_home_assistant_is_running() -> None:
    """A transition before startup is remembered and not fired."""
    coordinator = make_coordinator(running=False)
    coordinator.is_offline = True
    coordinator._sync_gateway_connection_events()
    assert coordinator.hass.fired == []


def test_refresh_skips_reconnect_while_learning() -> None:
    """The learn lock blocks a reconnect that would cancel the receive."""
    coordinator = make_coordinator(connected=False)
    coordinator.is_offline = True
    called = {"reconnect": False}

    async def _reconnect() -> bool:
        called["reconnect"] = True
        return True

    coordinator.transceiver.reconnect = _reconnect

    async def _refresh() -> dict:
        assert await coordinator.begin_learning()
        try:
            return await coordinator._async_update_data()
        finally:
            coordinator.end_learning()

    data = _run(_refresh())
    assert called["reconnect"] is False
    assert data["device_path"] is None


def test_second_learning_session_is_rejected() -> None:
    """One hardware lock is shared by every learn path."""

    async def _learn() -> bool:
        coordinator = make_coordinator()
        assert await coordinator.begin_learning()
        try:
            return await coordinator.begin_learning()
        finally:
            coordinator.end_learning()

    assert _run(_learn()) is False


def test_disconnect_wakes_learning_wait() -> None:
    """A dropped link unblocks learn instead of waiting out the timeout."""

    async def _learn() -> object:
        coordinator = make_coordinator()
        coordinator.enable_telegram_reception()
        assert await coordinator.begin_learning()
        waiter = asyncio.create_task(coordinator.wait_for_learning_telegram(30))
        await asyncio.sleep(0)
        coordinator._handle_disconnect()
        result = await waiter
        coordinator.end_learning()
        return result

    assert _run(_learn()) is None


def test_listener_stays_open_for_a_configured_transmitter_without_entities() -> None:
    """Disabled entities still need the receive for device automations."""
    _transmitter()

    async def _start() -> bool:
        coordinator = make_coordinator()
        coordinator.enable_telegram_reception()
        await asyncio.sleep(0)
        running = (
            coordinator._listener_task is not None
            and not coordinator._listener_task.done()
        )
        coordinator._stop_telegram_listener()
        return running

    assert _run(_start()) is True


def test_listener_does_not_start_before_reception_is_enabled() -> None:
    """Restore must seed battery state before the first telegram."""
    _transmitter()
    coordinator = make_coordinator()
    coordinator.ensure_telegram_listener()
    assert coordinator._listener_task is None


def test_none_receive_while_connected_backs_off() -> None:
    """A None receive on a live port sleeps instead of spinning."""
    _transmitter()
    coordinator_mod = load("coordinator")

    async def _listen() -> list[float]:
        coordinator = make_coordinator()
        slept: list[float] = []

        async def _receive() -> None:
            return None

        async def _sleep(delay: float) -> None:
            slept.append(delay)
            coordinator.is_offline = True

        coordinator.transceiver.receive_telegram = _receive
        coordinator_mod.asyncio.sleep = _sleep
        coordinator_mod._RECEIVE_RETRY_INTERVAL = 0
        coordinator.enable_telegram_reception()
        task = coordinator._listener_task
        assert task is not None
        await task
        return slept

    try:
        assert _run(_listen()) == [0]
    finally:
        coordinator_mod._RECEIVE_RETRY_INTERVAL = 5.0
        coordinator_mod.asyncio.sleep = asyncio.sleep


def test_none_receive_on_a_dead_link_goes_offline() -> None:
    """None plus a disconnected port is a lost link, not an empty airwave."""
    _transmitter()

    async def _listen() -> dict:
        coordinator = make_coordinator()

        async def _receive() -> None:
            coordinator.transceiver.is_connected = False
            return None

        coordinator.transceiver.receive_telegram = _receive
        coordinator.enable_telegram_reception()
        task = coordinator._listener_task
        assert task is not None
        try:
            await task
        except asyncio.CancelledError:
            # Disconnect cancels this listener from inside the receive.
            pass
        return coordinator.data

    assert _run(_listen()) == {"is_connected": False, "device_path": None}


def test_listener_recovers_from_receive_errors() -> None:
    """OSError and unexpected errors sleep, then the loop can exit."""
    _transmitter()
    coordinator_mod = load("coordinator")

    async def _listen() -> list[float]:
        coordinator = make_coordinator()
        slept: list[float] = []
        calls = {"n": 0}

        async def _receive() -> None:
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("port")
            raise RuntimeError("parse")

        async def _sleep(delay: float) -> None:
            slept.append(delay)
            if len(slept) == 2:
                coordinator.is_offline = True

        coordinator.transceiver.receive_telegram = _receive
        coordinator_mod.asyncio.sleep = _sleep
        coordinator_mod._RECEIVE_RETRY_INTERVAL = 0.25
        coordinator.enable_telegram_reception()
        task = coordinator._listener_task
        assert task is not None
        await task
        return slept

    try:
        assert _run(_listen()) == [0.25, 1.0]
    finally:
        coordinator_mod._RECEIVE_RETRY_INTERVAL = 5.0
        coordinator_mod.asyncio.sleep = asyncio.sleep


def test_configured_neo_actuator_uses_ewb_receive() -> None:
    """EWB_RCV stays selected when actuator entities are all disabled."""
    CONFIGURED_DEVICES.append(
        SimpleNamespace(
            device_id="ewneo_switch_" + SERIAL,
            data={
                const.CONF_ENTRY_TYPE: const.ENTRY_TYPE_NEO_ACTUATOR,
                const.CONF_ACTUATOR_SERIAL: SERIAL,
                const.CONF_DEVICE_TYPE_CODE: const.DEVICE_TYPE_CODE_SWITCH,
            },
        )
    )

    async def _listen() -> str:
        coordinator = make_coordinator()
        seen = {"path": ""}

        async def _ewb(device_type_for_serial: object = None) -> None:
            assert device_type_for_serial is not None
            assert device_type_for_serial(bytes.fromhex(SERIAL)) == (
                const.DEVICE_TYPE_CODE_SWITCH
            )
            seen["path"] = "ewb"
            coordinator.is_offline = True
            return None

        async def _ew() -> None:
            seen["path"] = "ew"
            coordinator.is_offline = True
            return None

        coordinator.transceiver.receive_ewb_telegram = _ewb
        coordinator.transceiver.receive_telegram = _ew
        coordinator.enable_telegram_reception()
        task = coordinator._listener_task
        assert task is not None
        await task
        return seen["path"]

    assert _run(_listen()) == "ewb"


def test_unregister_keeps_listener_while_the_device_stays_configured() -> None:
    """Removing the last entity does not close reception for that serial."""
    _transmitter()

    async def _stop() -> bool:
        coordinator = make_coordinator()
        entity = SimpleNamespace()
        coordinator.enable_telegram_reception()
        coordinator.register_transmitter_entities([entity])
        await asyncio.sleep(0)
        coordinator.unregister_transmitter_entity(entity)
        alive = (
            coordinator._listener_task is not None
            and not coordinator._listener_task.done()
        )
        coordinator._stop_telegram_listener()
        return alive

    assert _run(_stop()) is True


def test_seeded_battery_survives_until_a_live_telegram() -> None:
    """Restore seeds the tracker. A later seed does not overwrite a live state."""
    coordinator = make_coordinator()
    device_id = f"transmitter_{SERIAL}"
    coordinator.sync_battery_state(device_id, "low")
    assert coordinator.battery_state(device_id) == "low"
    coordinator.sync_battery_state(device_id, "ok")
    assert coordinator.battery_state(device_id) == "low"
