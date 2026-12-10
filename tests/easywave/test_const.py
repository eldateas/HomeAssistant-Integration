"""Regulatory and identity constants, matching the Core const tests."""

from __future__ import annotations

from .component import load

const = load("const")


def test_domain_and_usb_identity() -> None:
    """The RX11 is the only supported stick and keeps the Core domain."""
    assert const.DOMAIN == "easywave"
    assert (0x155A, 0x1014) in const.SUPPORTED_USB_IDS
    info = const.USB_DEVICE_NAMES[(0x155A, 0x1014)]
    assert info["manufacturer"] == "ELDAT"
    assert info["frequency"] == const.FREQUENCY_868MHZ


def test_country_must_be_configured_and_allowed() -> None:
    """An unset country is not allowed. Unknown bands stay permissive."""
    assert const.is_country_allowed_for_frequency(const.FREQUENCY_868MHZ, "DE")
    assert const.is_country_allowed_for_frequency(const.FREQUENCY_868MHZ, "de")
    assert not const.is_country_allowed_for_frequency(const.FREQUENCY_868MHZ, "US")
    assert not const.is_country_allowed_for_frequency(const.FREQUENCY_868MHZ, None)
    assert const.is_country_allowed_for_frequency("other", "US")


def test_frequency_for_pid() -> None:
    """Only the RX11 product id maps to 868 MHz."""
    assert const.get_frequency_for_pid(0x1014) == const.FREQUENCY_868MHZ
    assert const.get_frequency_for_pid(0x9999) is None
    assert const.get_frequency_for_pid(None) is None


def test_usb_placeholder_serial_is_not_stored() -> None:
    """The registry must not keep the literal serial ``unknown``."""
    assert const.normalized_usb_serial(None) is None
    assert const.normalized_usb_serial("") is None
    assert const.normalized_usb_serial("unknown") is None
    assert const.normalized_usb_serial("0000260930") == "0000260930"


def test_device_ids_and_bucket_ids_match_core() -> None:
    """Child ids and bucket unique ids stay stable across HACS and Core."""
    serial = "ab" * 16
    assert const.device_id_for_transmitter(serial) == f"transmitter_{serial}"
    assert const.device_id_for_neo_sensor(serial) == f"neo_sensor_{serial}"
    assert const.device_id_for_receiver(serial) == f"receiver_{serial}"
    assert (
        const.device_id_for_neo_actuator(serial, const.DEVICE_TYPE_CODE_SWITCH)
        == f"ewneo_switch_{serial}"
    )
    assert (
        const.bucket_subentry_unique_id("entry", "easywave_transmitter")
        == "entry_easywave_transmitter"
    )
