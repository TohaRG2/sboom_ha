"""Имена колонок в общем API карточки и панели."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from homeassistant.helpers import device_registry as dr
from sboom_ha.const import DOMAIN
from sboom_ha.websocket_api import ws_devices

from tests import _ha_stubs
from tests._fakes import build_coordinator, make_entry


@pytest.fixture
def speakers(monkeypatch):
    monkeypatch.setattr(_ha_stubs, "_DR_INSTANCE", None)
    hass = _ha_stubs.HomeAssistant()
    hass.states = {}
    return hass


def _add_speaker(
    hass,
    entry_id,
    serial,
    *,
    title="SberBoom Home",
    device_name=None,
    entity_name=None,
    friendly_name=None,
):
    entry = make_entry(entry_id=entry_id, device_id=serial)
    entry.title = title
    build_coordinator(entry=entry, hass=hass)
    device_id = f"device_{entry_id}"
    dr.async_get(hass).register(
        SimpleNamespace(
            id=device_id,
            identifiers={(DOMAIN, serial)},
            config_entries={entry_id},
            name="SberBoom Home",
            name_by_user=device_name,
        )
    )
    entity_id = f"media_player.{entry_id}"
    hass.data.setdefault("entity_registry", {})[device_id] = [
        SimpleNamespace(
            entity_id=entity_id,
            config_entry_id=entry_id,
            device_id=device_id,
            name=entity_name,
        )
    ]
    if friendly_name is not None:
        hass.states[entity_id] = SimpleNamespace(attributes={"friendly_name": friendly_name})
    return entry


def _list_speakers(hass):
    connection = MagicMock()
    ws_devices(hass, connection, {"id": 42, "type": "sboom/devices"})
    return connection.send_result.call_args.args[1]["devices"]


def test_device_names_from_ha_distinguish_identical_speakers(speakers):
    _add_speaker(speakers, "living", "serial_111111", device_name="Гостиная")
    _add_speaker(speakers, "kitchen", "serial_222222", device_name="Кухня")

    assert _list_speakers(speakers) == [
        {"entry_id": "living", "serial": "serial_111111", "name": "Гостиная"},
        {"entry_id": "kitchen", "serial": "serial_222222", "name": "Кухня"},
    ]


def test_media_player_visible_name_has_priority(speakers):
    _add_speaker(
        speakers,
        "living",
        "serial_111111",
        device_name="Гостиная",
        entity_name="Плеер",
        friendly_name="Музыка в гостиной",
    )

    assert _list_speakers(speakers)[0]["name"] == "Музыка в гостиной"


def test_entity_custom_name_is_used_before_state_is_available(speakers):
    _add_speaker(
        speakers,
        "living",
        "serial_111111",
        device_name="Гостиная",
        entity_name="Музыка",
    )

    assert _list_speakers(speakers)[0]["name"] == "Музыка"


def test_unique_entry_titles_remain_readable_without_suffixes(speakers):
    _add_speaker(speakers, "living", "serial_111111", title="Гостиная")
    _add_speaker(speakers, "kitchen", "serial_222222", title="Кухня")

    assert [d["name"] for d in _list_speakers(speakers)] == ["Гостиная", "Кухня"]


def test_duplicate_names_include_the_corresponding_device_suffix(speakers):
    _add_speaker(speakers, "living", "serial_111111")
    _add_speaker(speakers, "kitchen", "serial_222222")

    assert _list_speakers(speakers) == [
        {"entry_id": "living", "serial": "serial_111111", "name": "SberBoom Home (111111)"},
        {"entry_id": "kitchen", "serial": "serial_222222", "name": "SberBoom Home (222222)"},
    ]


def test_colliding_suffixes_and_existing_names_are_unique_and_order_independent(speakers):
    _add_speaker(speakers, "a", "first_123456")
    _add_speaker(speakers, "b", "second_123456")
    _add_speaker(speakers, "c", "serial_333333", title="SberBoom Home (123456)")

    first = {d["entry_id"]: d["name"] for d in _list_speakers(speakers)}
    speakers.config_entries._entries = dict(
        reversed(list(speakers.config_entries._entries.items()))
    )
    second = {d["entry_id"]: d["name"] for d in _list_speakers(speakers)}

    assert len(set(first.values())) == 3
    assert first["c"] == "SberBoom Home (123456)"
    assert first == second


def test_ha_rename_is_visible_on_the_next_request(speakers):
    _add_speaker(speakers, "living", "serial_111111", friendly_name="Гостиная")
    assert _list_speakers(speakers)[0]["name"] == "Гостиная"
    speakers.states["media_player.living"].attributes["friendly_name"] = "Кабинет"

    assert _list_speakers(speakers)[0]["name"] == "Кабинет"


def test_device_custom_name_is_used_without_registered_media_player(speakers):
    _add_speaker(speakers, "living", "serial_111111", device_name="Гостиная")
    speakers.data["entity_registry"].clear()

    assert _list_speakers(speakers)[0]["name"] == "Гостиная"


def test_other_entity_names_do_not_replace_the_speaker_name(speakers):
    _add_speaker(speakers, "living", "serial_111111", title="Гостиная")
    entity = speakers.data["entity_registry"]["device_living"][0]
    entity.entity_id = "sensor.living_volume"
    entity.name = "Громкость"
    speakers.states[entity.entity_id] = SimpleNamespace(attributes={"friendly_name": "Громкость"})

    assert _list_speakers(speakers)[0]["name"] == "Гостиная"


def test_missing_device_identifiers_fall_back_to_entry_ids(speakers):
    for entry_id in ("entry_111111", "entry_222222"):
        entry = _add_speaker(speakers, entry_id, None)
        entry.data.pop("host")

    devices = _list_speakers(speakers)
    assert [(d["serial"], d["name"]) for d in devices] == [
        (None, "SberBoom Home (111111)"),
        (None, "SberBoom Home (222222)"),
    ]
