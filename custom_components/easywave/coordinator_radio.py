"""EW and EWB commands that cannot run beside an open receive.

Callers suspend the listener, or hold the hardware lock, before these
requests. EW receiver slots and EWB actuator slots are separate pools of
128 factory-serial indices. Transmitters and neo sensors consume neither.

``EW_SEND_CMD`` during an open ``EWB_RCV`` is a supported library path and
is used when a receiver button is pressed while actuators are being
listened for. ``EWB_QUERY_STATE`` and ``EWB_CHANGE_STATE`` are not; those
go through ``suspend_telegram_listener``.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from .const import (
    CONF_ENTRY_TYPE,
    CONF_EWNEO_INDEX,
    CONF_GATEWAY_SERIAL,
    CONF_RX11_INDEX,
    DEVICE_TYPE_CODE_MOTOR_TYPES,
    DEVICE_TYPE_CODE_MULTI_MOTOR_TYPES,
    DEVICE_TYPE_CODE_MULTI_SWITCH_TYPES,
    ENTRY_TYPE_NEO_ACTUATOR,
    ENTRY_TYPE_RECEIVER,
    EW_FD_SERIAL_INDEX_COUNT,
    EWB_FD_SERIAL_INDEX_COUNT,
    neo_motor_full_mode,
    normalize_serial_hex,
)
from .devices import get_devices

_LOGGER = logging.getLogger(__name__)


class EasywaveRadioMixin:
    """Factory-serial allocation and EW/EWB commands for the coordinator."""

    config_entry: Any
    transceiver: Any
    is_offline: bool
    _actuator_entities: list[Any]

    def _used_fd_indices(self, entry_type: str, index_key: str) -> set[int]:
        """Return factory-serial indices already stored for one device type."""
        used: set[int] = set()
        for device in get_devices(self.config_entry):
            if device.data.get(CONF_ENTRY_TYPE) != entry_type:
                continue
            index = device.data.get(index_key)
            if index is not None:
                used.add(int(index))
        return used

    async def _async_allocate_fd_serial(
        self,
        *,
        entry_type: str,
        index_key: str,
        limit: int,
        read_serial: Callable[[int], Awaitable[bytes | None]],
        label: str,
    ) -> tuple[int, bytes] | None:
        """Return the next free index whose factory serial can be read.

        Empty slots are skipped. Stopping at the first empty index made
        learning fail with a timeout when an earlier index was unusable.
        Indices already stored on a device of ``entry_type`` are not reused.
        """
        used = self._used_fd_indices(entry_type, index_key)
        for index in range(limit):
            if index in used:
                continue
            serial = await read_serial(index)
            if serial is not None:
                return index, serial
            _LOGGER.debug(
                "%s index %s returned no serial; trying next free slot",
                label,
                index,
            )
        return None

    async def async_allocate_ew_gateway(self) -> tuple[int, bytes] | None:
        """Pick a free EW index (0-127) whose ``EW_GET_FD_SERIAL`` succeeds."""
        return await self._async_allocate_fd_serial(
            entry_type=ENTRY_TYPE_RECEIVER,
            index_key=CONF_RX11_INDEX,
            limit=EW_FD_SERIAL_INDEX_COUNT,
            read_serial=self.transceiver.get_ew_gateway_serial,
            label="EW_GET_FD_SERIAL",
        )

    async def async_allocate_ewb_gateway(self) -> tuple[int, bytes] | None:
        """Pick a free EWB index (0-127) whose ``EWB_GET_FD_SERIAL`` succeeds."""
        return await self._async_allocate_fd_serial(
            entry_type=ENTRY_TYPE_NEO_ACTUATOR,
            index_key=CONF_EWNEO_INDEX,
            limit=EWB_FD_SERIAL_INDEX_COUNT,
            read_serial=self.transceiver.get_ewb_gateway_serial,
            label="EWB_GET_FD_SERIAL",
        )

    @staticmethod
    def _entity_matches_mode(entity: Any, mode: int) -> bool:
        """Return whether this entity should apply an EWB state for ``mode``.

        Single-channel devices accept every mode. Dual and quad motors use a
        per-channel mode from ``neo_motor_full_mode``, plus mode 0 as a
        summary that applies to every channel. Dual and quad switches carry
        every channel in mode 0. Filtering mode 0 out entirely dropped
        opening updates from single-motor firmware that reports a non-zero
        mode byte on the summary entity.
        """
        channel = getattr(entity, "_channel", None)
        if channel is None:
            return True
        type_code = int(getattr(entity, "device_type_code", 0) or 0)
        if type_code in DEVICE_TYPE_CODE_MOTOR_TYPES:
            if type_code in DEVICE_TYPE_CODE_MULTI_MOTOR_TYPES and int(mode) == 0:
                return True
            return int(mode) == neo_motor_full_mode(type_code, int(channel))
        if type_code in DEVICE_TYPE_CODE_MULTI_SWITCH_TYPES:
            return int(mode) == 0
        return True

    def note_actuator_reachability(
        self, actuator_serial: str, *, reachable: bool, reason: str
    ) -> None:
        """Record whether an actuator answered. The coordinator overrides this."""

    def _apply_actuator_state(
        self, actuator_serial: str, state: Any, mode: int
    ) -> None:
        """Push one parsed EWB state onto the matching actuator entities."""
        wanted = normalize_serial_hex(actuator_serial)
        for entity in list(self._actuator_entities):
            if normalize_serial_hex(entity.actuator_serial) != wanted:
                continue
            if not self._entity_matches_mode(entity, mode):
                continue
            entity.handle_state(state, mode=mode)

    async def async_send_ew_button(self, rx11_index: int, button: int) -> bool:
        """Send an EW button press via an RX11 transmitter index."""
        if self.is_offline:
            return False
        return await self.transceiver.send_ew_command(rx11_index, button)

    async def async_ewb_change_state(
        self,
        *,
        gateway_serial: str,
        actuator_serial: str,
        device_type_code: int,
        mode: int,
        command: Any,
    ) -> Any:
        """Send an EWB change-state command."""
        if self.is_offline:
            return None
        state = await self.transceiver.ewb_change_state(
            bytes.fromhex(normalize_serial_hex(gateway_serial)),
            bytes.fromhex(normalize_serial_hex(actuator_serial)),
            device_type_code,
            mode,
            command,
        )
        if state is not None:
            self._apply_actuator_state(actuator_serial, state, mode)
            self.note_actuator_reachability(
                actuator_serial, reachable=True, reason="EWB_CHANGE_STATE"
            )
        else:
            self.note_actuator_reachability(
                actuator_serial, reachable=False, reason="EWB_CHANGE_STATE"
            )
        return state

    async def async_restore_ewb_filters(self) -> None:
        """Re-add one EWB gateway filter per known actuator gateway serial.

        The hardware filter is cleared first. Restoring on top of a full
        filter returns ``ERR_FILTER_OUT_OF_MEM`` once many distinct gateway
        serials have been learned. Duplicate serials in config are sent once.
        """
        if self.is_offline:
            return
        try:
            await self.transceiver.ewb_clear_gateway_filter()
        except (OSError, TimeoutError, ValueError) as err:
            _LOGGER.debug("Failed to clear EWB filter before restore: %s", err)

        seen: set[str] = set()
        for device in get_devices(self.config_entry):
            if device.data.get(CONF_ENTRY_TYPE) != ENTRY_TYPE_NEO_ACTUATOR:
                continue
            gateway_serial = device.data.get(CONF_GATEWAY_SERIAL)
            if not gateway_serial:
                continue
            serial_hex = normalize_serial_hex(str(gateway_serial))
            if serial_hex in seen:
                continue
            seen.add(serial_hex)
            try:
                ok = await self.transceiver.ewb_add_gateway_filter(
                    bytes.fromhex(serial_hex)
                )
            except (OSError, TimeoutError, ValueError) as err:
                _LOGGER.debug(
                    "Failed to restore EWB filter …%s: %s", serial_hex[-8:], err
                )
                continue
            if ok:
                _LOGGER.debug("Restored EWB filter for gateway …%s", serial_hex[-8:])
            else:
                _LOGGER.warning(
                    "Could not restore EWB filter for gateway …%s", serial_hex[-8:]
                )

    async def async_query_actuator_state(
        self,
        *,
        gateway_serial: str,
        actuator_serial: str,
        device_type_code: int,
        mode: int,
    ) -> bool:
        """Query one actuator mode and push the answer onto matching entities.

        ``False`` means the actuator did not answer. Callers stop asking
        further modes of that device; each extra mode would wait out another
        radio timeout.
        """
        if self.is_offline:
            return False
        try:
            state = await self.transceiver.ewb_query_state(
                bytes.fromhex(normalize_serial_hex(gateway_serial)),
                bytes.fromhex(normalize_serial_hex(actuator_serial)),
                int(device_type_code),
                mode=int(mode),
            )
        except (OSError, TimeoutError, ValueError) as err:
            _LOGGER.debug(
                "EWB_QUERY_STATE failed for …%s mode %s: %s",
                normalize_serial_hex(actuator_serial)[-8:],
                mode,
                err,
            )
            return False
        if state is None:
            _LOGGER.debug(
                "EWB_QUERY_STATE got no state for …%s mode %s",
                normalize_serial_hex(actuator_serial)[-8:],
                mode,
            )
            return False
        self._apply_actuator_state(actuator_serial, state, mode)
        return True
