"""Shared config flow helpers for Easywave device learning."""

import asyncio
from collections.abc import Mapping
import time
from typing import TYPE_CHECKING, Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, SubentryFlowResult
from homeassistant.const import CONF_DEVICES
from homeassistant.helpers import translation
from homeassistant.helpers.selector import AreaSelector

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

from .const import (
    CONF_ACTUATOR_SERIAL,
    CONF_AREA_ID,
    CONF_DEVICE_TITLE,
    CONF_ENTRY_TYPE,
    CONF_RECEIVER_SERIAL,
    CONF_SENSOR_SERIAL,
    CONF_TRANSMITTER_SERIAL,
    DOMAIN,
    ENTRY_TYPE_NEO_ACTUATOR,
    ENTRY_TYPE_NEO_SENSOR,
    ENTRY_TYPE_RECEIVER,
    ENTRY_TYPE_TO_SUBENTRY_TYPE,
    ENTRY_TYPE_TRANSMITTER,
    LEARNING_TIMEOUT,
    bucket_subentry_unique_id,
)
from .devices import (
    async_bucket_subentry_title,
    get_device_data,
    get_devices,
    iter_subentries_of_type,
)
from .entity import register_pending_area


class EasywaveDeviceFlowMixin:
    """Shared helpers and learning-timeout steps for device flows."""

    if TYPE_CHECKING:
        hass: HomeAssistant

        def _get_entry(self) -> ConfigEntry:
            """Return the config entry linked to the current flow."""

        def async_abort(
            self,
            *,
            reason: str,
            description_placeholders: Mapping[str, str] | None = None,
        ) -> SubentryFlowResult:
            """Abort the flow."""

        def async_show_form(self, *args: Any, **kwargs: Any) -> SubentryFlowResult:
            """Show a form step."""

        def async_show_menu(self, *args: Any, **kwargs: Any) -> SubentryFlowResult:
            """Show a menu step."""

        def async_show_progress(self, *args: Any, **kwargs: Any) -> SubentryFlowResult:
            """Show a progress step."""

        def async_show_progress_done(
            self, *args: Any, **kwargs: Any
        ) -> SubentryFlowResult:
            """Finish a progress step."""

        def async_create_entry(
            self,
            *,
            title: str | None = None,
            data: Mapping[str, Any],
            unique_id: str | None = None,
        ) -> SubentryFlowResult:
            """Create a config subentry."""

    _learn_task: asyncio.Task[dict[str, Any] | None] | None
    _learned_device: dict[str, Any] | None
    _learn_progress_action: str
    _learn_confirm_step: str
    _learn_step: str
    _learn_timeout_step: str
    _learn_back_step: str
    _accept_telegram: Any
    _learn_abort_reason: str | None

    def _init_device_flow(self) -> None:
        """Initialize shared device-learning state fields."""
        self._learn_task = None
        self._learned_device = None
        self._learn_progress_action = ""
        self._learn_confirm_step = ""
        self._learn_step = "learn"
        self._learn_timeout_step = "learn_timeout_transmitter"
        self._learn_back_step = ""
        self._accept_telegram = None
        self._learn_abort_reason = None

    def _suggested_area_id(self) -> str | None:
        """Return an area id suggested by the flow context, if any.

        Home Assistant may pass ``area_id`` when a device is added from an
        area; the subentry flow API does not always forward it, so this is
        best-effort.
        """
        context = getattr(self, "context", None)
        if not isinstance(context, Mapping):
            return None
        for key in ("area_id", "suggested_area_id"):
            value = context.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    def _confirm_name_area_schema(self, *, title_default: str) -> vol.Schema:
        """Return the shared name + optional area schema for confirm steps."""
        fields: dict[Any, Any] = {
            vol.Required("title", default=title_default): str,
        }
        suggested = self._suggested_area_id()
        if suggested:
            fields[vol.Optional(CONF_AREA_ID, default=suggested)] = AreaSelector()
        else:
            fields[vol.Optional(CONF_AREA_ID)] = AreaSelector()
        return vol.Schema(fields)

    @staticmethod
    def _area_id_from_input(user_input: Mapping[str, Any]) -> str | None:
        """Return a cleaned area id from confirm-step user input."""
        area_id = user_input.get(CONF_AREA_ID)
        if isinstance(area_id, str) and area_id.strip():
            return area_id.strip()
        return None

    def _get_coordinator(self) -> Any | None:
        """Return the gateway coordinator or None."""
        # Unset before setup and deleted on unload; reading it raises AttributeError.
        runtime_data = getattr(self._get_entry(), "runtime_data", None)
        if runtime_data is None:
            return None
        return runtime_data.coordinator

    def _get_bucket_subentry(self, subentry_type: str) -> Any | None:
        """Return the bucket subentry for a device type, if it exists."""
        entry = self._get_entry()
        bucket_unique_id = bucket_subentry_unique_id(entry.entry_id, subentry_type)
        for subentry in iter_subentries_of_type(entry, subentry_type):
            if subentry.unique_id == bucket_unique_id:
                return subentry
        return None

    def _is_duplicate(
        self,
        unique_id: str,
        *,
        entry_type: str | None = None,
        serial_hex: str | None = None,
    ) -> bool:
        """Return True if a device with this id or serial is already configured."""
        entry = self._get_entry()
        if get_device_data(entry, unique_id) is not None:
            return True
        if serial_hex is None or entry_type is None:
            return False  # pragma: no cover
        serial_key = {
            ENTRY_TYPE_TRANSMITTER: CONF_TRANSMITTER_SERIAL,
            ENTRY_TYPE_NEO_SENSOR: CONF_SENSOR_SERIAL,
            ENTRY_TYPE_RECEIVER: CONF_RECEIVER_SERIAL,
            ENTRY_TYPE_NEO_ACTUATOR: CONF_ACTUATOR_SERIAL,
        }.get(entry_type)
        if serial_key is None:
            return False  # pragma: no cover
        serial_hex = serial_hex.lower()
        return any(
            device.data.get(CONF_ENTRY_TYPE) == entry_type
            and isinstance(stored_serial := device.data.get(serial_key), str)
            and stored_serial.lower() == serial_hex
            for device in get_devices(entry)
        )

    async def _async_save_device(
        self,
        *,
        title: str,
        unique_id: str,
        data: dict[str, Any],
        area_id: str | None = None,
    ) -> SubentryFlowResult:
        """Persist a learned device in the matching device-type bucket subentry.

        ``area_id`` is applied once via the device registry (not stored in
        ``CONF_DEVICES``) so HACS→CORE storage stays schema-compatible.
        """
        entry = self._get_entry()
        entry_type = data[CONF_ENTRY_TYPE]
        bucket_type = ENTRY_TYPE_TO_SUBENTRY_TYPE[entry_type]
        bucket_unique_id = bucket_subentry_unique_id(entry.entry_id, bucket_type)
        device_record = {CONF_DEVICE_TITLE: title, **data}
        if area_id:
            register_pending_area(self.hass, unique_id, area_id)
        bucket = self._get_bucket_subentry(bucket_type)

        if bucket is None:
            return self.async_create_entry(
                title=await async_bucket_subentry_title(self.hass, bucket_type),
                data={CONF_DEVICES: {unique_id: device_record}},
                unique_id=bucket_unique_id,
            )

        devices = dict(bucket.data[CONF_DEVICES])
        devices[unique_id] = device_record
        self.hass.config_entries.async_update_subentry(
            entry,
            bucket,
            data={CONF_DEVICES: devices},
        )
        return self.async_abort(reason="device_added")

    async def _async_format_neo_sensor_list(
        self, learned_device: dict[str, Any]
    ) -> str:
        """Return a translated bullet list of supported neo sensor measurements."""
        language = self.hass.config.language
        entity_translations = await translation.async_get_translations(
            self.hass, language, "entity", integrations=[DOMAIN]
        )
        selector_translations = await translation.async_get_translations(
            self.hass, language, "selector", integrations=[DOMAIN]
        )
        entity_prefix = f"component.{DOMAIN}.entity.sensor."
        items: list[str] = []
        if learned_device.get("measures_temperature"):
            items.append(
                entity_translations[f"{entity_prefix}neo_sensor_temperature.name"]
            )
        if learned_device.get("measures_humidity"):
            items.append(
                entity_translations[f"{entity_prefix}neo_sensor_humidity.name"]
            )
        if not items:
            unknown = selector_translations[
                f"component.{DOMAIN}.selector.sensor_type.options.unknown"
            ]
            return f"• {unknown}"
        return "\n".join(f"• {name}" for name in items)

    def _next_default_name(
        self, entry_type: str, *, index: int | None = None
    ) -> str:
        """Return a suggested device name.

        EW / EWneo receivers use the FD-serial index (displayed 1-based).
        Transmitters and neo sensors are numbered by existing device count.
        """
        count = sum(
            1
            for device in get_devices(self._get_entry())
            if device.data.get(CONF_ENTRY_TYPE) == entry_type
        )
        german = self.hass.config.language == "de"
        if entry_type == ENTRY_TYPE_TRANSMITTER:
            label = "Sender" if german else "Transmitter"
            return f"Easywave {label} {count + 1}"
        if entry_type == ENTRY_TYPE_NEO_SENSOR:
            return f"Easywave neo Sensor {count + 1}"
        if entry_type == ENTRY_TYPE_RECEIVER:
            label = "Empfänger" if german else "Receiver"
            number = (int(index) + 1) if index is not None else count + 1
            return f"Easywave {label} {number}"
        if entry_type == ENTRY_TYPE_NEO_ACTUATOR:
            label = "neo Empfänger" if german else "neo Actuator"
            number = (int(index) + 1) if index is not None else count + 1
            return f"Easywave {label} {number}"
        return ""  # pragma: no cover

    async def _await_learning_task(
        self,
        *,
        progress_action: str,
        confirm_step: str,
        learn_step: str,
    ) -> SubentryFlowResult:
        """Run or collect a background learning task with progress UI."""
        coordinator = self._get_coordinator()
        if coordinator is None or not coordinator.transceiver.is_connected:
            return self.async_abort(reason="device_not_connected")

        if self._learn_task is None:
            self._learn_task = self.hass.async_create_task(
                self._do_learning(coordinator),
                "easywave_device_learning",
            )

        if not self._learn_task.done():
            return self.async_show_progress(
                step_id=learn_step,
                progress_action=progress_action,
                progress_task=self._learn_task,
            )

        try:
            result = self._learn_task.result()
        except (OSError, TimeoutError, asyncio.CancelledError):
            result = None
        finally:
            self._learn_task = None

        if result is None:
            if self._learn_abort_reason:
                # Progress UI requires show_progress_done before abort/next step.
                return self.async_show_progress_done(next_step_id="learn_abort")
            return self.async_show_progress_done(next_step_id=self._learn_timeout_step)

        self._learned_device = result
        return self.async_show_progress_done(next_step_id=confirm_step)

    async def async_step_learn_abort(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Abort after progress UI when allocation/filter failed (not a timeout)."""
        reason = self._learn_abort_reason or "no_device_learned"
        self._learn_abort_reason = None
        return self.async_abort(reason=reason)

    async def _do_learning(self, coordinator: Any) -> dict[str, Any] | None:
        """Wait for a device telegram."""
        if self._accept_telegram is None:
            raise NotImplementedError
        return await self._listen_for_telegram(
            coordinator, accept_telegram=self._accept_telegram
        )

    async def async_step_learn_timeout(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Handle learning timeout - offer retry, back, or abort."""
        menu_options = ["learn", self._learn_back_step, "abort_learn"]
        return self.async_show_menu(
            step_id=self._learn_timeout_step,
            menu_options=menu_options,
        )

    async def async_step_learn_timeout_transmitter(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Handle transmitter learning timeout."""
        return await self.async_step_learn_timeout(user_input)

    async def async_step_learn_timeout_sensor(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Handle neo sensor learning timeout."""
        return await self.async_step_learn_timeout(user_input)

    async def async_step_learn(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Retry learning after a timeout."""
        return await self._await_learning_task(
            progress_action=self._learn_progress_action,
            confirm_step=self._learn_confirm_step,
            learn_step=self._learn_step,
        )

    async def async_step_learn_transmitter(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Show transmitter learning progress."""
        return await self.async_step_learn(user_input)

    async def async_step_learn_sensor(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Show neo sensor learning progress."""
        return await self.async_step_learn(user_input)

    async def async_step_abort_learn(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Abort the learning flow."""
        return self.async_abort(reason="learning_cancelled")

    async def _listen_for_telegram(
        self, coordinator: Any, *, accept_telegram: Any
    ) -> dict[str, Any] | None:
        """Listen on the receive the listener already holds.

        A second receive request would supersede that one.
        """
        if not await coordinator.begin_learning():
            self._learn_abort_reason = "learning_in_progress"
            return None
        try:
            deadline = time.monotonic() + LEARNING_TIMEOUT
            while time.monotonic() < deadline:
                remaining = deadline - time.monotonic()
                telegram = await coordinator.wait_for_learning_telegram(remaining)
                if telegram is None:
                    if (
                        not coordinator.transceiver.is_connected
                        or coordinator.is_offline
                    ):
                        break
                    continue
                if learned := accept_telegram(telegram):
                    return learned
        finally:
            coordinator.end_learning()
        return None
