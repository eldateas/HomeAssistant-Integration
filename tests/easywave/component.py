"""Load Easywave modules without executing the integration package init.

The unit-test job installs the radio library and pytest only. Home Assistant
itself is not installed, so the symbols these modules import at load time are
provided here. Tests then call the real coordinator, dispatch, and radio code.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from enum import Enum
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
COMPONENT = ROOT / "custom_components" / "easywave"
PACKAGE = "custom_components.easywave"

CONFIGURED_DEVICES: list[SimpleNamespace] = []


class CoreState(Enum):
    """Minimal stand-in for ``homeassistant.core.CoreState``."""

    not_running = "not_running"
    running = "running"


class UpdateFailed(Exception):
    """Stand-in for ``homeassistant.helpers.update_coordinator.UpdateFailed``."""


class DataUpdateCoordinator:
    """Stand-in that records the last coordinator payload.

    The coordinator annotates this base as ``DataUpdateCoordinator[dict]``.
    """

    def __class_getitem__(cls, _item: object) -> type:
        return cls

    def __init__(
        self,
        hass: object,
        logger: object,
        *,
        name: str,
        update_interval: object,
        config_entry: object,
    ) -> None:
        self.hass = hass
        self.logger = logger
        self.name = name
        self.update_interval = update_interval
        self.config_entry = config_entry
        self.data: dict[str, object] | None = None

    def async_set_updated_data(self, data: dict[str, object]) -> None:
        self.data = data

    def async_update_listeners(self) -> None:
        return None

    async def async_shutdown(self) -> None:
        return None


class DeviceRegistry:
    """Records gateway updates and resolves any Easywave device id."""

    def __init__(self) -> None:
        self.created: list[dict[str, object]] = []

    def async_get_or_create(self, **kwargs: object) -> SimpleNamespace:
        self.created.append(kwargs)
        return SimpleNamespace(id="gateway-registry-id")

    def async_get_device_by_identifier(
        self, identifier: tuple[str, str], entry_id: str
    ) -> SimpleNamespace:
        del entry_id
        return SimpleNamespace(id=f"ha:{identifier[1]}")

    def async_get_devices(
        self, identifiers: set[tuple[str, str]] | None = None
    ) -> list[object]:
        del identifiers
        return []

    def async_get(self, device_id: str) -> None:
        del device_id
        return None


def _module(name: str) -> types.ModuleType:
    module = sys.modules.get(name)
    if module is None:
        module = types.ModuleType(name)
        sys.modules[name] = module
    return module


def _callback(func: object) -> object:
    return func


def ensure_homeassistant() -> None:
    """Register the Home Assistant names imported while loading Easywave."""
    ha = _module("homeassistant")
    const = _module("homeassistant.const")
    const.CONF_DEVICES = "devices"
    const.EVENT_HOMEASSISTANT_STARTED = "homeassistant_started"
    const.EVENT_CORE_CONFIG_UPDATE = "core_config_updated"
    const.STATE_UNAVAILABLE = "unavailable"
    const.STATE_UNKNOWN = "unknown"
    ha.const = const

    core = _module("homeassistant.core")
    core.CoreState = CoreState
    core.HomeAssistant = object
    core.callback = _callback
    core.Event = object
    ha.core = core

    config_entries = _module("homeassistant.config_entries")
    if not hasattr(config_entries, "ConfigEntry"):

        class ConfigEntry:
            pass

        class ConfigSubentry:
            def __init__(self, **kwargs: object) -> None:
                self.__dict__.update(kwargs)

        config_entries.ConfigEntry = ConfigEntry
        config_entries.ConfigSubentry = ConfigSubentry
    config_entries.SubentryFlowResult = object
    ha.config_entries = config_entries

    helpers = _module("homeassistant.helpers")
    registry = _module("homeassistant.helpers.device_registry")
    registry.async_get = lambda hass: hass.device_registry
    helpers.device_registry = registry

    coordinator = _module("homeassistant.helpers.update_coordinator")
    coordinator.DataUpdateCoordinator = DataUpdateCoordinator
    coordinator.UpdateFailed = UpdateFailed
    helpers.update_coordinator = coordinator

    event = _module("homeassistant.helpers.event")

    def async_track_time_interval(hass, action, interval, **_kwargs):  # noqa: ANN001
        tracked = getattr(hass, "tracked_intervals", None)
        if isinstance(tracked, list):
            tracked.append((action, interval))
        return lambda: None

    event.async_track_time_interval = async_track_time_interval

    def async_call_later(hass, delay, action):  # noqa: ANN001
        handle: dict[str, object] = {
            "delay": delay,
            "action": action,
            "cancelled": False,
        }

        def _unsub() -> None:
            handle["cancelled"] = True

        called = getattr(hass, "called_later", None)
        if isinstance(called, list):
            called.append(handle)
        return _unsub

    event.async_call_later = async_call_later
    helpers.event = event

    issue_registry = _module("homeassistant.helpers.issue_registry")
    if not hasattr(issue_registry, "IssueSeverity"):
        issue_registry.IssueSeverity = SimpleNamespace(ERROR="error")
        issue_registry.async_create_issue = lambda *args, **kwargs: None
    helpers.issue_registry = issue_registry

    translation = _module("homeassistant.helpers.translation")
    helpers.translation = translation
    selector = _module("homeassistant.helpers.selector")
    selector.AreaSelector = object
    helpers.selector = selector

    exceptions = _module("homeassistant.exceptions")
    exceptions.ConfigEntryError = type("ConfigEntryError", (Exception,), {})
    ha.exceptions = exceptions

    typing_mod = _module("homeassistant.helpers.typing")
    typing_mod.ConfigType = dict
    helpers.typing = typing_mod


def _get_devices(_entry: object) -> list[SimpleNamespace]:
    return list(CONFIGURED_DEVICES)


def ensure_packages() -> None:
    """Expose ``custom_components.easywave`` without running ``__init__.py``."""
    if "custom_components" not in sys.modules:
        package = types.ModuleType("custom_components")
        path = [str(ROOT / "custom_components")]
        package.__path__ = path  # type: ignore[attr-defined]
        package.__package__ = "custom_components"
        sys.modules["custom_components"] = package
    if PACKAGE not in sys.modules:
        easywave = types.ModuleType(PACKAGE)
        easywave.__path__ = [str(COMPONENT)]  # type: ignore[attr-defined]
        easywave.__package__ = PACKAGE
        sys.modules[PACKAGE] = easywave


def ensure_import_stubs() -> None:
    """Stub neighbors that would import the rest of Home Assistant."""
    devices_name = f"{PACKAGE}.devices"
    if devices_name not in sys.modules:
        devices = types.ModuleType(devices_name)
        devices.get_devices = _get_devices  # type: ignore[attr-defined]
        devices.get_device_data = lambda *_a, **_k: None  # type: ignore[attr-defined]
        devices.iter_subentries_of_type = (  # type: ignore[attr-defined]
            lambda *_a, **_k: []
        )

        async def _bucket_title(_hass: object, subentry_type: str) -> str:
            return subentry_type

        devices.async_bucket_subentry_title = (  # type: ignore[attr-defined]
            _bucket_title
        )
        sys.modules[devices_name] = devices

    transceiver_name = f"{PACKAGE}.transceiver"
    if transceiver_name not in sys.modules:
        transceiver = types.ModuleType(transceiver_name)

        class RX11Transceiver:
            pass

        transceiver.RX11Transceiver = RX11Transceiver  # type: ignore[attr-defined]
        sys.modules[transceiver_name] = transceiver

    entity_name = f"{PACKAGE}.entity"
    if entity_name not in sys.modules:
        entity = types.ModuleType(entity_name)
        entity.register_pending_area = (  # type: ignore[attr-defined]
            lambda *_a, **_k: None
        )
        sys.modules[entity_name] = entity

    if "voluptuous" not in sys.modules:
        voluptuous = types.ModuleType("voluptuous")

        class Schema:
            def __init__(self, *_args: object, **_kwargs: object) -> None:
                return None

        voluptuous.Schema = Schema  # type: ignore[attr-defined]
        voluptuous.Required = lambda key, *_a, **_k: key  # type: ignore[attr-defined]
        sys.modules["voluptuous"] = voluptuous


def load(name: str) -> types.ModuleType:
    """Import one Easywave module by file name."""
    ensure_homeassistant()
    ensure_packages()
    ensure_import_stubs()
    module_name = f"{PACKAGE}.{name}"
    loaded = sys.modules.get(module_name)
    if loaded is not None and getattr(loaded, "__file__", None):
        _bind_configured_devices(loaded)
        return loaded
    spec = importlib.util.spec_from_file_location(
        module_name, COMPONENT / f"{name}.py"
    )
    if spec is None or spec.loader is None:
        raise ImportError(module_name)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    _bind_configured_devices(module)
    return module


def _bind_configured_devices(module: types.ModuleType) -> None:
    """Point device lookups at ``CONFIGURED_DEVICES``.

    The migration tests install their own devices module while the suite is
    imported. Radio and the coordinator must keep reading the list the other
    tests fill.
    """
    if hasattr(module, "get_devices"):
        module.get_devices = _get_devices
    radio = sys.modules.get(f"{PACKAGE}.coordinator_radio")
    if radio is not None and hasattr(radio, "get_devices"):
        radio.get_devices = _get_devices


class FakeEntry:
    """Config entry surface used by the coordinator constructor."""

    def __init__(self, entry_id: str = "entry-1") -> None:
        self.entry_id = entry_id
        self.data: dict[str, object] = {
            "usb_product": "RX11 USB Transceiver",
            "usb_manufacturer": "ELDAT",
            "usb_serial_number": "0000260930",
        }
        self.unloads: list[object] = []

    def async_on_unload(self, callback: object) -> object:
        self.unloads.append(callback)
        return callback

    def async_create_background_task(
        self, hass: object, coro: object, name: str
    ) -> object:
        del hass, name
        import asyncio

        return asyncio.get_running_loop().create_task(coro)  # type: ignore[arg-type]


class FakeTransceiver:
    """RX11 stand-in. Each test replaces the receive coroutines it needs."""

    def __init__(self, *, connected: bool = True) -> None:
        self.is_connected = connected
        self.device_path = "/dev/ttyACM0" if connected else None
        self.usb_serial_number = "0000260930"
        self.hw_version = "1.0"
        self.fw_version = "2.0"
        self.cancelled = False

    def set_disconnect_callback(self, callback: object) -> None:
        self.disconnect_callback = callback

    def set_connected_callback(self, callback: object) -> None:
        self.connected_callback = callback

    async def connect(self) -> bool:
        return self.is_connected

    async def reconnect(self) -> bool:
        return False

    async def cancel_pending_receives(self) -> None:
        self.cancelled = True

    async def dispose(self) -> None:
        self.is_connected = False

    async def receive_telegram(self) -> object:
        return None

    async def receive_ewb_telegram(
        self, device_type_for_serial: object = None
    ) -> object:
        del device_type_for_serial
        return None

    async def ewb_clear_gateway_filter(self) -> None:
        return None

    async def get_ew_gateway_serial(self, index: int) -> bytes | None:
        del index
        return None

    async def get_ewb_gateway_serial(self, index: int) -> bytes | None:
        del index
        return None


class FakeHass:
    """Event bus and device registry for coordinator tests."""

    def __init__(self, *, running: bool = True) -> None:
        self.state = CoreState.running if running else CoreState.not_running
        self.device_registry = DeviceRegistry()
        self.fired: list[tuple[str, dict[str, object]]] = []
        self.tracked_intervals: list[tuple[object, object]] = []
        self.called_later: list[dict[str, object]] = []
        self.bus = SimpleNamespace(
            async_listen=lambda *_a, **_k: (lambda: None),
            async_fire=self._fire,
        )

    def _fire(self, event_type: str, data: dict[str, object]) -> None:
        self.fired.append((event_type, data))


def make_coordinator(
    *,
    connected: bool = True,
    running: bool = True,
):
    """Return a real ``EasywaveCoordinator`` on the test doubles."""
    coordinator_mod = load("coordinator")
    hass = FakeHass(running=running)
    entry = FakeEntry()
    transceiver = FakeTransceiver(connected=connected)
    coordinator = coordinator_mod.EasywaveCoordinator(hass, transceiver, entry)
    return coordinator
