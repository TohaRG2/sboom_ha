"""Stereo topology presentation and optional virtual controller lifecycle."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from homeassistant.exceptions import HomeAssistantError
from sboom_ha._models import DeviceState
from sboom_ha.diagnostics import async_get_config_entry_diagnostics
from sboom_ha.media_player import SboomMediaPlayer, async_setup_entry
from sboom_ha.sensor import SENSOR_SPECS, SboomDeviceSensor

from tests._fakes import build_coordinator, make_entry, make_state, make_track
from tests._ha_stubs import HomeAssistant


def pair(*, configured=True):
    hass = HomeAssistant()
    coords = []
    for native, peer, channel in (
        ("native-a", "native-b", "left"),
        ("native-b", "native-a", "right"),
    ):
        coord = build_coordinator(
            hass=hass, entry=make_entry(device_id=native, entry_id=native), state=make_state()
        )
        coord._set_connected(True)
        coord.state.device = DeviceState(
            stereo_pair_active=configured,
            stereo_pair_device=peer if configured else "",
            stereo_pair_channel=channel if configured else "",
            multiroom_mode="NONE",
        )
        # Real HA APIs absent in the deliberately small project stubs.
        coord.listeners = []

        def listen(callback, *, coord=coord):
            coord.listeners.append(callback)
            return lambda: coord.listeners.remove(callback)

        coord.async_add_listener = listen
        coord.unload_callbacks = []
        coord.entry.async_on_unload = coord.unload_callbacks.append
        coords.append(coord)
    return hass, *coords


def notify(coord):
    for callback in list(coord.listeners):
        callback()


@pytest.mark.parametrize("track", [None, make_track()])
def test_physical_player_and_multiroom_sensor_expose_same_topology_without_track(track):
    _, left, right = pair()
    left.track = track
    player = SboomMediaPlayer(left, left.entry)
    spec = next(spec for spec in SENSOR_SPECS if spec.key == "multiroom_mode")
    attrs = player.extra_state_attributes or {}
    sensor_attrs = SboomDeviceSensor(left, left.entry, spec).extra_state_attributes or {}
    assert attrs.get("stereo_pair_status") == "confirmed"
    assert attrs["stereo_pair_entry_ids"] == ["native-a", "native-b"]
    assert attrs["stereo_partner_entry_id"] == "native-b"
    for key in sensor_attrs:
        assert attrs[key] == sensor_attrs[key]
    right.entry.title = "Переименованный партнёр"
    assert player.extra_state_attributes["stereo_partner_entry_id"] == "native-b"
    assert player._attr_unique_id == "sboom_ha_native-a"


@pytest.mark.asyncio
async def test_virtual_pair_discovered_after_topology_push_and_keeps_stable_identity():
    hass, left, right = pair(configured=False)
    added = []
    await async_setup_entry(hass, left.entry, added.extend)
    await async_setup_entry(hass, right.entry, added.extend)
    assert len(added) == 2
    for coord, peer, channel in ((left, "native-b", "left"), (right, "native-a", "right")):
        coord.state.device = DeviceState(
            stereo_pair_device=peer, stereo_pair_channel=channel, stereo_pair_active=True
        )
        notify(coord)
    virtual = [entity for entity in added if getattr(entity, "_stereo_pair_key", None)]
    assert len(virtual) == 1
    entity = virtual[0]
    unique = entity._attr_unique_id
    assert entity.available
    assert entity._attr_entity_registry_enabled_default is False
    left.entry.title = "Новое имя"
    notify(left)
    notify(right)
    assert entity._attr_unique_id == unique
    assert len(added) == 3
    right._set_connected(False)
    notify(right)
    assert not entity.available
    right._set_connected(True)
    right.state.device.stereo_pair_device = ""
    notify(right)
    assert not entity.available
    right.state.device.stereo_pair_device = "native-a"
    notify(right)
    assert entity.available
    assert len(added) == 3
    for coord in (right, left):
        for callback in coord.unload_callbacks:
            callback()
    assert not entity.available
    assert left.listeners == []
    assert right.listeners == []


@pytest.mark.asyncio
async def test_virtual_controller_uses_one_playing_member_and_propagates_start_guard():
    hass, left, right = pair()
    added = []
    await async_setup_entry(hass, left.entry, added.extend)
    await async_setup_entry(hass, right.entry, added.extend)
    entity = next(entity for entity in added if getattr(entity, "_stereo_pair_key", None))
    left.track = make_track(playing=False)
    right.track = make_track(playing=True, title="Правый")
    left.async_execute = AsyncMock()
    right.async_execute = AsyncMock()
    assert entity.media_title == "Правый"
    await entity.async_media_pause()
    await entity.async_set_volume_level(0.42)
    assert right.async_execute.await_args_list[0].args == ("pause",)
    assert entity.volume_level == right.state.volume_percent / 100
    assert right.async_execute.await_args.args == ("volume", 42)
    left.async_execute.assert_not_awaited()
    right.async_execute.side_effect = HomeAssistantError("Партнёр уже воспроизводит")
    with pytest.raises(HomeAssistantError, match="Партнёр"):
        await entity.async_media_play()
    assert right.async_execute.await_args.args == ("play",)
    left.async_execute.assert_not_awaited()
    left._set_connected(False)
    with pytest.raises(HomeAssistantError):
        await entity.async_media_play()
    assert right.async_execute.await_count == 3


@pytest.mark.asyncio
async def test_pair_source_is_fresh_and_independent_of_owner(monkeypatch):
    from sboom_ha.stereo_player import metadata_source

    monkeypatch.setattr("sboom_ha.stereo_player.monotonic", lambda: 1000.0)
    hass, left, right = pair()
    added = []
    for member in (left, right):
        await async_setup_entry(hass, member.entry, added.extend)
    entity = added[-1]
    assert entity._attr_device_info.identifiers == {("sber_stereo_pair", entity._pair_id)}
    for active, empty in ((left, right), (right, left)):
        empty.track = None
        active.track = make_track(playing=True, title="Проверка")
        active.playback_updated_at = 99
        assert metadata_source([left, right], now=100) is active
        assert metadata_source([left, right], now=1000) is None
        assert entity.media_image_url is None
        assert entity.media_title is None


@pytest.mark.asyncio
async def test_stereo_diagnostics_correlate_members_without_leaking_identity_or_raw_state():
    hass, left, right = pair()
    left.state.raw = {"url": "https://private.invalid/play", "pin_access_token": "secret"}
    exports = [
        await async_get_config_entry_diagnostics(hass, coord.entry) for coord in (left, right)
    ]
    assert exports[0].get("stereo", {}).get("status") == "confirmed"
    a, b = [export["stereo"] for export in exports]
    assert a["device_hash"] == b["partner_hash"]
    assert b["device_hash"] == a["partner_hash"]
    assert a["channel"] == "left"
    assert b["channel"] == "right"
    assert a["active"] is True
    for export in exports:
        section = str(export["stereo"])
        assert "native-a" not in section and "native-b" not in section
        assert "https://" not in section and "secret" not in section
        assert "native-b" not in str(export["state"])


@pytest.mark.asyncio
async def test_stereo_diagnostics_remain_json_serializable_with_internal_presence_metadata():
    hass, left, _ = pair()
    left.state.device.stereo_fields_present = frozenset(
        {"stereo_pair_device", "stereo_pair_active"}
    )
    export = await async_get_config_entry_diagnostics(hass, left.entry)
    assert "stereo_fields_present" not in str(export)
    assert json.loads(json.dumps(export))["stereo"]["status"] == "confirmed"


@pytest.mark.asyncio
async def test_stereo_diagnostics_drop_unrecognized_scalar_values():
    hass, left, _ = pair()
    left.state.device.stereo_pair_active = "https://private.invalid/token"
    left.state.device.multiroom_mode = "private-token"
    export = await async_get_config_entry_diagnostics(hass, left.entry)
    assert export["stereo"]["active"] is None
    assert export["stereo"]["mode"] is None


@pytest.mark.asyncio
async def test_virtual_pair_owner_is_stable_across_setup_order_and_partner_reload():
    hass, left, right = pair()
    added = []
    await async_setup_entry(hass, right.entry, added.extend)
    await async_setup_entry(hass, left.entry, added.extend)
    virtual = [entity for entity in added if getattr(entity, "_stereo_pair_key", None)]
    assert len(virtual) == 1
    entity = virtual[0]
    assert entity._owner_entry_id == "native-a"
    for callback in right.unload_callbacks:
        callback()
    assert not entity.available
    await async_setup_entry(hass, right.entry, added.extend)
    virtual = [entity for entity in added if getattr(entity, "_stereo_pair_key", None)]
    assert virtual == [entity]
    assert entity.available


@pytest.mark.asyncio
async def test_diagnostics_redact_opaque_schedule_and_link_blocks_but_keep_counts():
    hass, left, _ = pair()
    device = left.state.device
    device.alarms_count = 2
    device.timers_count = 1
    device.alarms = [
        {"label": "Личное назначение будильника", "nested": {"unknown_secret": "alarm-secret"}}
    ]
    device.timers = [
        {"label": "Личное назначение таймера", "nested": {"unknown_secret": "timer-secret"}}
    ]
    device.reminders = {
        "private-reminder-id": {
            "text": "Личное напоминание о лечении",
            "nested": {"unknown_secret": "reminder-secret"},
        }
    }
    device.sbercast_devices = [
        {"opaque_id": "private-cast-id", "nested": {"unknown_secret": "cast-secret"}}
    ]
    device.selector_groups = {
        "private-group-id": [{"nested": {"unknown_secret": "selector-secret"}}]
    }
    device.soundbar_group = {
        "opaque_id": "private-soundbar-id",
        "nested": {"unknown_secret": "soundbar-secret"},
    }
    export = await async_get_config_entry_diagnostics(hass, left.entry)
    report = json.dumps(export, ensure_ascii=False)
    for private in (
        "Личное назначение будильника",
        "Личное назначение таймера",
        "Личное напоминание о лечении",
        "unknown_secret",
        "alarm-secret",
        "timer-secret",
        "reminder-secret",
        "cast-secret",
        "selector-secret",
        "soundbar-secret",
        "private-reminder-id",
        "private-cast-id",
        "private-group-id",
        "private-soundbar-id",
    ):
        assert private not in report
    assert export["state"]["device"]["alarms_count"] == 2
    assert export["state"]["device"]["timers_count"] == 1
    assert export["state"]["volume_percent"] == 50
    assert export["stereo"]["status"] == "confirmed"
    assert export["stereo"]["device_hash"] != export["stereo"]["partner_hash"]
