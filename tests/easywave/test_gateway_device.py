"""Gateway device-registry fields without a Home Assistant instance."""

from __future__ import annotations

from types import SimpleNamespace

from .component import FakeEntry, FakeHass, FakeTransceiver, load

gateway_device = load("gateway_device")


def _update(transceiver: FakeTransceiver) -> dict[str, object]:
    hass = FakeHass()
    entry = FakeEntry()
    gateway_device.update_gateway_device(hass, entry, transceiver)
    return hass.device_registry.created[0]


def test_connected_serial_and_versions_are_stored() -> None:
    """A real stick serial and firmware versions reach the registry."""
    created = _update(FakeTransceiver())
    assert created["serial_number"] == "0000260930"
    assert created["hw_version"] == "1.0"
    assert created["sw_version"] == "2.0"
    assert created["identifiers"] == {("easywave", "entry-1")}


def test_unknown_serial_and_versions_are_omitted() -> None:
    """The placeholder ``unknown`` is not written as a serial or version."""
    transceiver = FakeTransceiver()
    transceiver.usb_serial_number = "unknown"
    transceiver.hw_version = "unknown"
    transceiver.fw_version = None
    created = _update(transceiver)
    assert created["serial_number"] is None
    assert created["hw_version"] is None
    assert created["sw_version"] is None


def test_missing_transceiver_serial_uses_the_configured_serial() -> None:
    """The registry serial falls back to the config entry when the port has none."""
    transceiver = FakeTransceiver()
    transceiver.usb_serial_number = None
    created = _update(transceiver)
    assert created["serial_number"] == "0000260930"
