"""Удаление старого IP-устройства без потери действующей колонки."""

from types import SimpleNamespace

import pytest
import sboom_ha as integration
from sboom_ha.const import DOMAIN

from tests._fakes import make_entry
from tests._ha_stubs import HomeAssistant


@pytest.mark.parametrize(
    ("serial", "host", "identifiers", "allowed"),
    [
        ("speaker-123", "192.0.2.10", {(DOMAIN, "192.0.2.10")}, True),
        ("speaker-123", "192.0.2.10", {(DOMAIN, "speaker-123")}, False),
        (None, "192.0.2.10", {(DOMAIN, "192.0.2.10")}, False),
        (
            "speaker-123",
            "192.0.2.10",
            {(DOMAIN, "192.0.2.10"), (DOMAIN, "speaker-123")},
            False,
        ),
        ("speaker-123", "192.0.2.10", {("sber_speaker", "old")}, False),
        ("speaker-123", "192.0.2.10", set(), False),
        (None, None, {(DOMAIN, "192.0.2.10")}, False),
    ],
    ids=[
        "stale-ip-device",
        "current-serial-device",
        "current-manual-host-device",
        "current-device-with-old-alias",
        "foreign-domain",
        "no-identifiers",
        "unknown-current-identity",
    ],
)
async def test_device_removal_preserves_current_identity(serial, host, identifiers, allowed):
    entry = make_entry(device_id=serial, host=host)
    # Отсутствие runtime_data/связи не должно разрешать удалять актуальную колонку.
    device = SimpleNamespace(
        id="registered-device",
        identifiers=identifiers,
        config_entries={entry.entry_id},
    )

    assert await integration.async_remove_config_entry_device(
        HomeAssistant(), entry, device
    ) is allowed
