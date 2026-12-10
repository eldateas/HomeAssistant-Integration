"""The Easywave integration."""

from dataclasses import dataclass
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_DEVICES, EVENT_CORE_CONFIG_UPDATE, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import (
    device_registry as dr,
    issue_registry as ir,
)
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_USB_PID,
    CONF_USB_SERIAL_NUMBER,
    DOMAIN,
    EasywaveGatewayFeature as EasywaveGatewayFeature,
    EasywaveTransmitterFeature as EasywaveTransmitterFeature,
    get_frequency_for_pid,
    is_country_allowed_for_frequency,
)
from .coordinator import EasywaveCoordinator
from .device_cleanup import (
    _device_identifier,
    async_cleanup_all_entry_devices,
    async_cleanup_devices_not_in_buckets,
    async_purge_device_history,
    async_remove_legacy_files,
    async_snapshot_entry_entities,
)
from .devices import async_sync_bucket_subentry_titles, iter_device_buckets
from .gateway_device import update_gateway_device
from .battery_migration import async_migrate_enum_battery_entities
from .migration import async_migrate_json_devices
from .transceiver import RX11Transceiver

_LOGGER = logging.getLogger(__name__)


def _alias_feature_enums_for_triggers() -> None:
    """Let HA resolve ``easywave.Easywave*Feature`` from triggers.yaml.

    Home Assistant looks up trigger ``supported_features`` as
    ``homeassistant.components.<domain>``. HACS lives under
    ``custom_components``; without this alias the YAML feature filters
    fail to load and every enum sensor shows all button + gateway triggers.
    """
    import sys

    core_mod = "homeassistant.components.easywave"
    if core_mod not in sys.modules:
        sys.modules[core_mod] = sys.modules[__name__]


_alias_feature_enums_for_triggers()


@dataclass
class EasywaveRuntimeData:
    """Runtime data for the Easywave integration."""

    coordinator: EasywaveCoordinator
    gateway_device_id: str | None = None


type EasywaveConfigEntry = ConfigEntry[EasywaveRuntimeData]

_PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.COVER,
    Platform.LIGHT,
    Platform.SENSOR,
    Platform.SWITCH,
]


def _normalize_hub_unique_id(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Rewrite legacy HACS 0.6 unique_id ``rx11_*`` to CORE ``easywave_*``."""
    unique_id = entry.unique_id
    if not unique_id or not unique_id.startswith("rx11_"):
        return
    serial = unique_id.removeprefix("rx11_")
    if not serial or serial == "unknown":
        serial = str(entry.data.get(CONF_USB_SERIAL_NUMBER) or "").strip() or "unknown"
    new_unique_id = f"easywave_{serial}"
    if new_unique_id == unique_id:
        return
    _LOGGER.info(
        "Normalizing Easywave hub unique_id %s → %s", unique_id, new_unique_id
    )
    hass.config_entries.async_update_entry(entry, unique_id=new_unique_id)


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate config entry schema to the current VERSION.

    HACS 0.6.x already used VERSION 2. This handler covers older VERSION 1
    entries and keeps the stored major version aligned so setup can proceed.
    """
    if entry.version > 2:
        _LOGGER.error(
            "Easywave config entry %s has unsupported version %s",
            entry.title,
            entry.version,
        )
        return False

    if entry.version < 2:
        data = dict(entry.data)
        hass.config_entries.async_update_entry(entry, data=data, version=2)
        _LOGGER.info("Migrated Easywave config entry '%s' to version 2", entry.title)

    _normalize_hub_unique_id(hass, entry)
    return True


def _async_clear_regulatory_issues(hass: HomeAssistant, entry_id: str) -> None:
    """Remove any Easywave regulatory repair issues for a config entry."""
    ir.async_delete_issue(hass, DOMAIN, f"frequency_not_permitted_{entry_id}")
    ir.async_delete_issue(hass, DOMAIN, f"country_not_configured_{entry_id}")


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Reload Easywave entries when the Home Assistant country changes."""

    @callback
    def _async_core_config_updated(event: Event) -> None:
        """Reload Easywave when the configured country changes."""
        if "country" not in event.data:
            return
        for entry in hass.config_entries.async_entries(DOMAIN):
            hass.config_entries.async_schedule_reload(entry.entry_id)

    hass.bus.async_listen(EVENT_CORE_CONFIG_UPDATE, _async_core_config_updated)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: EasywaveConfigEntry) -> bool:
    """Set up the Easywave gateway config entry."""
    _normalize_hub_unique_id(hass, entry)
    await async_migrate_json_devices(hass, entry)
    await async_sync_bucket_subentry_titles(hass, entry)

    usb_pid = entry.data.get(CONF_USB_PID)
    frequency = get_frequency_for_pid(usb_pid)
    country_code = hass.config.country

    _async_clear_regulatory_issues(hass, entry.entry_id)

    if frequency and not is_country_allowed_for_frequency(frequency, country_code):
        if country_code is None:
            _LOGGER.warning(
                "Home Assistant country is not configured; refusing to enable "
                "%s Easywave hardware until a country is set",
                frequency,
            )
            placeholders = {"frequency": frequency}
            issue_id = f"country_not_configured_{entry.entry_id}"
            translation_key = "country_not_configured"
        else:
            _LOGGER.warning(
                "This hardware operates on %s, which is not permitted in "
                "your configured region (%s). Integration disabled for "
                "regulatory compliance",
                frequency,
                country_code,
            )
            placeholders = {
                "frequency": frequency,
                "country": country_code,
            }
            issue_id = f"frequency_not_permitted_{entry.entry_id}"
            translation_key = "frequency_not_permitted"
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=translation_key,
            translation_placeholders=placeholders,
        )
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key=translation_key,
            translation_placeholders=placeholders,
        )

    transceiver = RX11Transceiver(hass, entry.data)
    coordinator = EasywaveCoordinator(hass, transceiver, entry)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = EasywaveRuntimeData(coordinator=coordinator)
    await async_migrate_enum_battery_entities(hass, entry)

    entry.runtime_data.gateway_device_id = update_gateway_device(
        hass, entry, transceiver
    )

    @callback
    def _keep_reconnect_polling() -> None:
        """Keep reconnect polling when every entity listener is disabled."""

    entry.async_on_unload(coordinator.async_add_listener(_keep_reconnect_polling))
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)
    coordinator.enable_telegram_reception()
    async_snapshot_entry_entities(hass, entry)
    return True


async def _async_reload_entry(hass: HomeAssistant, entry: EasywaveConfigEntry) -> None:
    """Reload the entry when device subentries change.

    Purge history and remove registry devices that are no longer present in
    bucket storage (e.g. after deleting a whole subentry from the UI).
    """
    await async_cleanup_devices_not_in_buckets(hass, entry)
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: EasywaveConfigEntry) -> bool:
    """Unload the gateway config entry."""
    # Refresh the entity cache before platforms unload so a later
    # async_remove_entry / subentry cleanup can still purge history.
    async_snapshot_entry_entities(hass, entry)
    return await hass.config_entries.async_unload_platforms(entry, _PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Clean up devices, history, and legacy files when the integration is removed."""
    await async_cleanup_all_entry_devices(hass, entry)
    await async_remove_legacy_files(hass)
    _async_clear_regulatory_issues(hass, entry.entry_id)
    ir.async_delete_issue(hass, DOMAIN, f"devices_migrated_{entry.entry_id}")


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: EasywaveConfigEntry,
    device_entry: dr.DeviceEntry,
) -> bool:
    """Handle removal of a device via the three-dot menu."""
    if (DOMAIN, config_entry.entry_id) in device_entry.identifiers:
        return False

    easywave_id = _device_identifier(device_entry)
    if easywave_id is None:
        return False

    for subentry in iter_device_buckets(config_entry):
        devices = subentry.data.get(CONF_DEVICES)
        if not isinstance(devices, dict) or easywave_id not in devices:
            continue

        await async_purge_device_history(hass, device_entry)

        updated_devices = dict(devices)
        del updated_devices[easywave_id]
        if updated_devices:
            hass.config_entries.async_update_subentry(
                config_entry,
                subentry,
                data={CONF_DEVICES: updated_devices},
            )
        else:
            hass.config_entries.async_remove_subentry(
                config_entry, subentry.subentry_id
            )
        return True

    return False
