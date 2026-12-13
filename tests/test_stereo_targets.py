"""Paired R2 topology from HA and the device gateway, using invented serials."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from sboom_ha import _parsers, coordinator, device_action, device_trigger, services, stereo_player
from sboom_ha import websocket_api as ws
from sboom_ha.const import CONF_DEVICE_MODEL
from sboom_ha.media_player import async_setup_entry

from tests import _ha_stubs
from tests._fakes import make_track
from tests._ha_stubs import ServiceCall
from tests.test_stereo_entities import notify, pair

PAIR_ID = "504644658c6af35ed0548beb"
URL = "staros://music?tid=42&pt=track"


@pytest.fixture
async def live(monkeypatch):
    monkeypatch.setattr(_ha_stubs, "_DR_INSTANCE", None)
    hass, left, right = pair()
    hass.states = {}
    added = []
    for coord, serial, peer, mode in (
        (left, "a" * 24, "b" * 24, "SLAVE"),
        (right, "b" * 24, "a" * 24, "MASTER"),
    ):
        from sboom_ha.const import CONF_DEVICE_ID

        coord.entry.data.update({CONF_DEVICE_ID: serial, CONF_DEVICE_MODEL: "sberboom-r2"})
        coord.device_state.stereo_pair_device = "sberboom-r2_" + peer
        coord.device_state.multiroom_mode = mode
        coord.track = make_track(playing=False, title="Проверка")
        coord.entry.title = "SberBoom Home"
        coord.async_request_refresh = AsyncMock()
        await async_setup_entry(hass, coord.entry, added.extend)
    return hass, left, right, added


def connection():
    client = MagicMock()
    client.subscriptions = {}
    client.user = None
    return client


def test_discovery_uses_same_device_and_target_as_cloud(live):
    hass, left, right, added = live
    virtual = added[-1]
    assert virtual._attr_device_info.identifiers == {("sber_stereo_pair", PAIR_ID)}
    assert virtual._attr_unique_id == "sboom_ha_stereo_" + PAIR_ID
    client = connection()
    ws.ws_devices(hass, client, {"id": 8})
    payload = client.send_result.call_args.args[1]
    assert len(payload["devices"]) == 2
    [group] = payload["pairs"]
    assert group["pair_id"] == PAIR_ID
    assert group["can_start"] is True
    assert group["members"] == [
        {"entry_id": left.entry.entry_id, "channel": "left"},
        {"entry_id": right.entry.entry_id, "channel": "right"},
    ]


def test_stale_source_is_never_displayed(live, monkeypatch):
    monkeypatch.setattr(stereo_player, "monotonic", lambda: 1000.0)
    monkeypatch.setattr("sboom_ha.stereo.monotonic", lambda: 1000.0)
    hass, left, right, added = live
    left.track = None
    right.playback_updated_at = 99
    assert stereo_player.metadata_source([left, right], now=100) is right
    assert stereo_player.metadata_source([left, right], now=1000) is None
    assert added[-1].media_title is None
    client = connection()
    ws.ws_state(hass, client, {"id": 3, "pair_id": PAIR_ID})
    payload = client.send_result.call_args.args[1]
    assert payload["track"] is None
    assert payload["stereo"]["stereo_playback_blocked"]


def test_active_metadata_and_disabled_start_on_both_playing(live):
    hass, left, right, added = live
    left.track = make_track(playing=True, title="Участник")
    right.track = make_track(playing=True, title="Источник")
    client = connection()
    ws.ws_state(hass, client, {"id": 3, "pair_id": PAIR_ID})
    payload = client.send_result.call_args.args[1]
    assert payload["pair_id"] == PAIR_ID
    assert payload["track"]["title"] == "Источник"
    assert payload["stereo"]["source_entry_id"] == right.entry.entry_id
    assert payload["stereo"]["stereo_playback_block_code"] == "stereo_partner_busy"
    assert added[-1].media_title == "Источник"
    right.track.track_id = "different"
    assert added[-1].media_title is None
    ws.ws_state(hass, client, {"id": 5, "pair_id": PAIR_ID})
    assert client.send_result.call_args.args[1]["stereo"]["stereo_playback_block_code"] == "stereo_pair_conflict"


@pytest.mark.parametrize(("position", "ended"), [(100, False), (101, True), (102, True)])
async def test_pair_can_start_after_slave_keeps_playing_flag_at_end(live, monkeypatch, position, ended):
    hass, slave, master, added = live
    master.track = make_track(playing=False, position_sec=101, duration_sec=101)
    slave.track = make_track(playing=True, position_sec=position, duration_sec=101)
    client = connection()
    ws.ws_state(hass, client, {"id": 3, "pair_id": PAIR_ID})
    payload = client.send_result.call_args.args[1]
    assert payload["track"]["playing"] is not ended
    assert payload["stereo"]["stereo_playback_blocked"] is not ended
    assert (added[-1].state == "paused") is ended
    native = AsyncMock(return_value=True)
    monkeypatch.setattr(coordinator, "send_play_deeplink", native)
    await ws.ws_play(hass, client, {"id": 4, "pair_id": PAIR_ID, "deeplink": URL})
    if ended:
        native.assert_awaited_once_with(master.client, URL)
    else:
        native.assert_not_awaited()
        assert client.send_error.call_args.args[1] == "stereo_partner_busy"


@pytest.mark.parametrize("case", ["buffering", "unknown", "different", "live", "roles", "early"])
async def test_end_of_queue_exception_requires_matching_confirmed_reports(live, case):
    hass, slave, master, _ = live
    master.track = make_track(playing=False, position_sec=101, duration_sec=101)
    slave.track = make_track(playing=True, position_sec=101, duration_sec=101)
    if case == "buffering":
        slave.track.buffering = True
    if case == "unknown":
        master.track.playing_known = False
    if case == "different":
        slave.track.track_id = "another"
    if case == "live":
        master.track.duration_sec = slave.track.duration_sec = None
    if case == "roles":
        master.device_state.multiroom_mode = slave.device_state.multiroom_mode = "NONE"
    if case == "early":
        master.track.position_sec = 100
    client = connection()
    ws.ws_state(hass, client, {"id": 3, "pair_id": PAIR_ID})
    assert client.send_result.call_args.args[1]["stereo"]["stereo_playback_blocked"]


@pytest.mark.parametrize("target", [{"pair_id": ""}, {"pair_id": "f" * 24},
                                    {"pair_id": PAIR_ID, "entry_id": "native-a"}])
async def test_invalid_pair_address_never_uses_first_device(live, target, monkeypatch):
    hass, _, _, _ = live
    native = AsyncMock(return_value=True)
    monkeypatch.setattr(coordinator, "send_play_deeplink", native)
    client = connection()
    await ws.ws_play(hass, client, {"id": 7, "deeplink": URL, **target})
    client.send_error.assert_called_once()
    native.assert_not_awaited()


async def test_logical_target_uses_only_master_and_locks_double_click(live, monkeypatch):
    hass, _, right, _ = live

    async def accept(client, url):
        await asyncio.sleep(0)
        return True

    native = AsyncMock(side_effect=accept)
    monkeypatch.setattr(coordinator, "send_play_deeplink", native)
    client = connection()
    await asyncio.gather(*(ws.ws_play(hass, client, {
        "id": n, "pair_id": PAIR_ID, "deeplink": URL,
    }) for n in (71, 72)))
    native.assert_awaited_once_with(right.client, URL)
    client.send_result.assert_called_once()
    client.send_error.assert_called_once()
    assert client.send_error.call_args.args[1] == "stereo_partner_reserved"


async def test_group_commands_and_queue(live):
    hass, left, right, _ = live
    client = connection()
    left.client.media_pause = AsyncMock()
    right.client.media_pause = AsyncMock()
    right.client.get_queue = AsyncMock(return_value=[])
    right.client.set_volume = AsyncMock()
    await ws.ws_command(hass, client, {"id": 1, "action": "pause", "pair_id": PAIR_ID})
    right.client.media_pause.assert_awaited_once()
    left.client.media_pause.assert_not_awaited()
    await ws.ws_queue(hass, client, {"id": 2, "pair_id": PAIR_ID})
    right.client.get_queue.assert_awaited_once()
    await ws.ws_command(hass, client, {"id": 3, "action": "volume", "value": 20, "pair_id": PAIR_ID})
    right.client.set_volume.assert_awaited_once_with(20)
    assert client.send_result.call_args.args[0] == 3


@pytest.mark.parametrize("action,method,value", [
    ("shuffle", "media_shuffle", True), ("repeat", "media_repeat", "one"),
    ("repeat", "media_repeat", "all"), ("repeat", "media_repeat", "none"),
    ("like", "media_like", None), ("remove_like", "media_remove_like", None),
    ("dislike", "media_dislike", None), ("seek", "seek_to", 72),
    ("playback_speed", "set_playback_speed", 1.25), ("find_remote", "find_remote", None),
    ("mute", "media_mute", None), ("unmute", "media_unmute", None),
])
async def test_pair_controls_send_once_and_reject_a_stale_song(live, action, method, value):
    hass, left, right, _ = live
    for member in (left, right):
        member.track = make_track(playing=True, track_id="123")
        setattr(member.client, method, AsyncMock())
    client = connection()
    ws.ws_state(hass, client, {"id": 1, "pair_id": PAIR_ID})
    payload = client.send_result.call_args.args[1]
    assert payload["stereo"]["control_track_id"] == "123"
    assert payload["state"]["muted"] == right.state.muted
    msg = {"id": 2, "action": action, "pair_id": PAIR_ID}
    if action not in ("find_remote", "mute", "unmute"):
        msg["track_id"] = "123"
    if value is not None:
        msg["value"] = value
    await ws.ws_command(hass, client, msg)
    client.send_error.assert_not_called()
    getattr(right.client, method).assert_awaited_once_with(*(() if value is None else (value,)))
    if "track_id" in msg:
        for member in (left, right):
            member.track = make_track(playing=True, track_id="456")
        await ws.ws_command(hass, client, msg)
        assert client.send_error.call_args.args[1] == "stereo_track_changed"
        assert getattr(right.client, method).await_count == 1
    getattr(left.client, method).assert_not_awaited()


async def test_pair_rating_with_equivalent_roles_uses_only_one_member(live):
    hass, left, right, _ = live
    for member in (left, right):
        member.device_state.multiroom_mode = "NONE"
        member.client.media_like = AsyncMock()
    await ws.ws_command(hass, connection(), {"id": 1, "action": "like", "pair_id": PAIR_ID, "track_id": "1001"})
    assert left.client.media_like.await_count + right.client.media_like.await_count == 1


async def test_service_deduplicates_before_order_dependent_routing(live, monkeypatch):
    hass, left, right, _ = live
    registry = dr.async_get(hass)
    for uid, entry, identifiers in [
        ("L", left.entry, set()), ("R", right.entry, set()),
        ("P", left.entry, {("sber_stereo_pair", PAIR_ID)}),
    ]:
        registry.register(SimpleNamespace(id=uid, config_entries={entry.entry_id}, identifiers=identifiers))
    native = AsyncMock(return_value=True)
    monkeypatch.setattr(coordinator, "send_play_deeplink", native)
    await services._handle_play_music(hass, ServiceCall(data={"device_id": ["L", "P", "R"], "url": URL}))
    native.assert_awaited_once_with(right.client, URL)
    with pytest.raises(HomeAssistantError):
        services._coords_from_call(hass, ServiceCall(data={"device_id": "P"}))
    left.device_state.stereo_pair_device = ""
    with pytest.raises(HomeAssistantError):
        await services._handle_play_music(hass, ServiceCall(data={"device_id": "P", "url": URL}))
    assert native.await_count == 1


@pytest.mark.parametrize("result,code,stage", [
    (False, "command_rejected", "rejected"), (TimeoutError(), "command_timeout", "timeout"),
])
async def test_no_retry_after_rejection_or_timeout(live, monkeypatch, result, code, stage):
    hass, _, right, _ = live
    native = AsyncMock(side_effect=[result])
    monkeypatch.setattr(coordinator, "send_play_deeplink", native)
    client = connection()
    await ws.ws_play(hass, client, {"id": 7, "pair_id": PAIR_ID, "deeplink": URL})
    native.assert_awaited_once_with(right.client, URL)
    assert client.send_error.call_args.args[1] == code
    assert right.last_stereo_attempt == stage


def test_listeners_track_topology_and_unsubscribe(live, monkeypatch):
    hass, left, right, _ = live
    client = connection()
    monkeypatch.setattr(ws.websocket_api, "event_message", lambda n, payload: payload, raising=False)
    ws.ws_subscribe(hass, client, {"id": 23, "pair_id": PAIR_ID})
    assert client.send_message.call_args.args[0]["pair_id"] == PAIR_ID
    right.track.playing = True
    notify(right)
    assert client.send_message.call_args.args[0]["track"]["playing"]
    assert client.send_message.call_args.args[0]["stereo"]["stereo_playback_blocked"]
    left.device_state.stereo_pair_device = ""
    notify(left)
    assert client.send_message.call_args.args[0] == {"topology_changed": True}
    client.subscriptions[23]()
    client.reset_mock()
    notify(right)
    client.send_message.assert_not_called()


async def test_pair_reservation_protects_the_physical_master_too(live, monkeypatch):
    hass, _, right, _ = live
    native = AsyncMock(return_value=True)
    monkeypatch.setattr(coordinator, "send_play_deeplink", native)
    client = connection()
    await ws.ws_play(hass, client, {"id": 41, "pair_id": PAIR_ID, "deeplink": URL})
    await ws.ws_play(hass, client, {"id": 42, "entry_id": right.entry.entry_id, "deeplink": URL})
    assert client.send_error.call_args.args[1] == "stereo_partner_reserved"
    native.assert_awaited_once()


@pytest.mark.parametrize("failure", [None, "different", "missing", "stale", "busy", "rejected"])
async def test_explicit_replacement_is_single_direct_master_command(live, monkeypatch, failure):
    hass, left, right, _ = live
    for member in (left, right):
        member.track = make_track(playing=True, track_id="123")
        member.client.media_pause = AsyncMock()
    native = AsyncMock(return_value=failure != "rejected")
    monkeypatch.setattr(coordinator, "send_play_deeplink", native)
    client = connection()
    ws.ws_state(hass, client, {"id": 6, "pair_id": PAIR_ID})
    stereo = client.send_result.call_args.args[1]["stereo"]
    assert stereo["replace_track_id"] == "123"
    assert stereo["stereo_playback_blocked"]
    if failure == "different":
        left.track.track_id = "456"
    if failure == "missing":
        left.track = None
    if failure == "stale":
        left.track.track_id = right.track.track_id = "789"
    if failure == "busy":
        right.track.buffering = True
    msg = {"id": 7, "pair_id": PAIR_ID, "deeplink": URL, "replace_track_id": "123"}
    await ws.ws_play(hass, client, msg)
    for member in (left, right):
        member.client.media_pause.assert_not_awaited()
    if not failure:
        await ws.ws_play(hass, client, msg)
        native.assert_awaited_once_with(right.client, URL)
    elif failure == "rejected":
        native.assert_awaited_once_with(right.client, URL)
        assert client.send_error.call_args.args[1] == "command_rejected"
    else:
        native.assert_not_awaited()


async def test_explicit_pair_service_replaces_only_the_named_playing_pair(live, monkeypatch):
    hass, left, right, _ = live
    registry = dr.async_get(hass)
    registry.register(SimpleNamespace(id="P", identifiers={("sber_stereo_pair", PAIR_ID)}))
    for member in (left, right):
        member.track = make_track(playing=True, track_id="1001")
        member.client.media_pause = AsyncMock()
    native = AsyncMock(return_value=True)
    monkeypatch.setattr(coordinator, "send_play_deeplink", native)
    with pytest.raises(HomeAssistantError):
        await services._handle_play_music(hass, ServiceCall(data={"url": URL}))
    native.assert_not_awaited()
    await services._handle_play_music(hass, ServiceCall(data={"url": URL, "device_id": ["P"]}))
    native.assert_awaited_once_with(right.client, URL)
    for member in (left, right):
        member.client.media_pause.assert_not_awaited()


@pytest.mark.parametrize("playing", [True, False])
async def test_pair_service_does_not_replace_changed_playback_during_search(live, monkeypatch, playing):
    hass, left, right, _ = live
    dr.async_get(hass).register(SimpleNamespace(id="P", identifiers={("sber_stereo_pair", PAIR_ID)}))
    for member in (left, right):
        member.track = make_track(playing=True, track_id="1001")

    async def lookup(hass, data):
        for member in (left, right):
            member.track = make_track(playing=playing, track_id="1002" if playing else "1001")
        return URL

    native = AsyncMock(return_value=True)
    monkeypatch.setattr(coordinator, "send_play_deeplink", native)
    monkeypatch.setattr(services, "_resolve_deeplink", lookup)
    with pytest.raises(HomeAssistantError):
        await services._handle_play_music(hass, ServiceCall(data={"query": "music", "device_id": "P"}))
    native.assert_not_awaited()


@pytest.mark.parametrize("action,method", [("prev", "media_prev"), ("next", "media_next")])
async def test_pair_transport_only_addresses_master(live, action, method):
    hass, left, right, entities = live
    for member in (left, right):
        member.track = make_track(playing=True, track_id="1001")
        setattr(member.client, method, AsyncMock())
    await ws.ws_command(hass, connection(), {"id": 4, "pair_id": PAIR_ID, "action": action})
    getattr(right.client, method).assert_awaited_once()
    entity = entities[-1]
    await (entity.async_media_next_track() if action == "next" else entity.async_media_previous_track())
    assert getattr(right.client, method).await_count == 2
    getattr(left.client, method).assert_not_awaited()


@pytest.mark.parametrize("action", ["next", "prev", "previous"])
async def test_paused_skip_uses_matching_track_and_rejects_stale_click(live, action):
    hass, slave, master, _ = live
    method = "media_next" if action == "next" else "media_prev"
    for member in (slave, master):
        member.track = make_track(playing=False, track_id="1001")
        setattr(member.client, method, AsyncMock())
    conn = connection()
    msg = {"id": 13, "pair_id": PAIR_ID, "action": action, "track_id": "1001"}
    await ws.ws_command(hass, conn, msg)
    conn.send_error.assert_not_called()
    getattr(master.client, method).assert_awaited_once()
    for member in (slave, master):
        member.track = make_track(playing=True, track_id="1002")
    await ws.ws_command(hass, conn, msg)
    assert conn.send_error.call_args.args[1] == "stereo_track_changed"
    getattr(master.client, method).assert_awaited_once()
    getattr(slave.client, method).assert_not_awaited()


async def test_resume_pause_resume_releases_only_after_both_reports(live):
    _, slave, master, _ = live
    master.client.media_play = AsyncMock()
    master.client.media_pause = AsyncMock()
    for member in (slave, master):
        member.track = make_track(playing=False, track_id="12", position_ts_ms=111)
    await master.async_execute("play", pair_id=PAIR_ID)
    await master.async_execute("pause", pair_id=PAIR_ID)
    master.track = master._stamp_track(make_track(playing=False, track_id="12", position_ts_ms=222))
    with pytest.raises(HomeAssistantError):
        await master.async_execute("play", pair_id=PAIR_ID)
    slave.track = slave._stamp_track(make_track(playing=False, track_id="12", position_ts_ms=224))
    await master.async_execute("play", pair_id=PAIR_ID)
    assert master.client.media_play.await_count == 2


async def test_pair_play_restarts_finished_track_without_playing_past_end(live):
    _, slave, master, _ = live
    master.track = make_track(playing=False, position_sec=101, duration_sec=101)
    slave.track = make_track(playing=True, position_sec=103, duration_sec=101)
    master.client.seek_to = AsyncMock()
    master.client.media_play = AsyncMock()
    await master.async_execute("play", pair_id=PAIR_ID)
    master.client.seek_to.assert_awaited_once_with(0)
    master.client.media_play.assert_not_awaited()


async def test_pair_play_is_idempotent_after_seek(live):
    _, slave, master, _ = live
    for member in (slave, master):
        member.track = make_track(playing=True, track_id="12", position_sec=49)
        member.client.media_play = AsyncMock()
    await master.async_execute("play", pair_id=PAIR_ID)
    for member in (slave, master):
        member.client.media_play.assert_not_awaited()


@pytest.mark.parametrize("observed", ["both", "master", "paused", "other", "none", "wrong_album"])
async def test_pair_catalog_waits_for_observed_playback_before_recording(live, monkeypatch, observed):
    hass, slave, master, _ = live
    monkeypatch.setattr(stereo_player, "_TRACK_CONFIRM_TIMEOUT", 0.02)

    async def accept(client, url):
        for member in (slave, master):
            if observed == "none" or (observed == "master" and member is slave):
                continue
            member.track = member._stamp_track(make_track(
                playing=observed != "paused", track_id="13" if observed == "other" else "42",
                position_ts_ms=777,
            ))
            member.track.playlist_id = "21" if observed == "wrong_album" else "19"
        return True

    native = AsyncMock(side_effect=accept)
    record = AsyncMock()
    monkeypatch.setattr(coordinator, "send_play_deeplink", native)
    monkeypatch.setattr(ws, "async_record_play", record)
    conn = connection()
    conn.user = SimpleNamespace(id="tester")
    await ws.ws_play(hass, conn, {
        "id": 13, "pair_id": PAIR_ID, "content_id": "42", "pt": "track", "release_id": "19",
    })
    native.assert_awaited_once_with(master.client, "staros://music?pid=19&pt=release&tid=42")
    if observed == "both":
        conn.send_error.assert_not_called()
        record.assert_awaited_once_with(hass, "tester", URL, None)
        assert stereo_player.replaceable_track_id(master, PAIR_ID) == "42"
    else:
        assert conn.send_error.call_args.args[1] == "stereo_play_unconfirmed"
        record.assert_not_awaited()


@pytest.mark.parametrize("release", ["", "12&tid=999", "xyz", " 12"])
async def test_album_selection_validates_release_id(live, monkeypatch, release):
    hass, _, _, _ = live
    native = AsyncMock(return_value=True)
    monkeypatch.setattr(coordinator, "send_play_deeplink", native)
    conn = connection()
    await ws.ws_play(hass, conn, {
        "id": 14, "pair_id": PAIR_ID, "content_id": "42", "pt": "track", "release_id": release,
    })
    native.assert_not_awaited()
    assert conn.send_error.call_args.args[1] == "invalid_args"


@pytest.mark.parametrize("field", [b"", b',"playing":null', b',"playing":""', b',"playing":0'])
async def test_track_without_boolean_playing_is_not_a_confirmed_pause(live, monkeypatch, field):
    hass, left, _, _ = live
    left.track = _parsers.parse_track(b'{"artists":[],"trackId":"123","duration":180' + field + b'}')
    assert left.track
    native = AsyncMock(return_value=True)
    monkeypatch.setattr(coordinator, "send_play_deeplink", native)
    client = connection()
    await ws.ws_play(hass, client, {"id": 5, "pair_id": PAIR_ID, "deeplink": URL})
    native.assert_not_awaited()
    assert client.send_error.call_args.args[1] == "stereo_partner_unknown"


async def test_shared_volume_follows_master_without_averaging_delayed_slave(live):
    hass, left, right, entities = live
    left.state.volume_percent = 50
    right.state.volume_percent = 48
    for member in (left, right):
        member.client.set_volume = AsyncMock()
    player = entities[-1]
    assert player.volume_level == 0.48
    await player.async_set_volume_level(0.29)
    right.client.set_volume.assert_awaited_once_with(29)
    left.client.set_volume.assert_not_awaited()
    assert player.volume_level == 0.29
    left.device_state.multiroom_mode, right.device_state.multiroom_mode = "MASTER", "SLAVE"
    await ws.ws_command(hass, connection(), {"id": 3, "action": "volume", "pair_id": PAIR_ID, "value": 33})
    left.client.set_volume.assert_awaited_once_with(33)
    assert player.volume_level == 0.33


async def test_legacy_pair_volume_messages_require_an_explicit_current_channel(live):
    hass, left, right, _ = live
    for member in (left, right):
        member.client.set_volume = AsyncMock()
    client = connection()
    ws.ws_state(hass, client, {"id": 6, "pair_id": PAIR_ID})
    assert client.send_result.call_args.args[1]["state"]["volume_percent"] == right.state.volume_percent
    msg = {"id": 7, "pair_id": PAIR_ID, "action": "volume", "value": 21}
    for channel in (None, "unknown"):
        await ws.ws_command(hass, client, {**msg, "channel": channel})
        client.send_error.assert_called()
    await ws.ws_command(hass, client, {**msg, "channel": "left"})
    left.client.set_volume.assert_awaited_once_with(21)
    right.client.set_volume.assert_not_awaited()
    left.device_state.stereo_pair_device = ""
    await ws.ws_command(hass, client, {**msg, "channel": "right"})
    right.client.set_volume.assert_not_awaited()


async def test_replacement_does_not_queue_another_start_after_rejection(live, monkeypatch):
    hass, left, right, _ = live
    sending, release = asyncio.Event(), asyncio.Event()
    async def reject(client, url):
        sending.set()
        await release.wait()
        return False

    for member in (left, right):
        member.track = make_track(playing=True, track_id="123")
        member.client.media_pause = AsyncMock()
        member.client.get_metadata = AsyncMock(return_value=make_track(playing=False, track_id="123"))
    native = AsyncMock(side_effect=reject)
    monkeypatch.setattr(coordinator, "send_play_deeplink", native)
    command = {"id": 8, "pair_id": PAIR_ID, "deeplink": URL, "replace_track_id": "123"}
    first = asyncio.create_task(ws.ws_play(hass, connection(), command))
    await asyncio.wait_for(sending.wait(), 1)
    second = asyncio.create_task(left.async_play_deeplink(URL))
    await asyncio.sleep(0)
    release.set()
    await first
    with pytest.raises(HomeAssistantError):
        await second
    native.assert_awaited_once()


@pytest.mark.parametrize("command", ["replace", "like", "seek", "repeat", "shuffle"])
async def test_track_changes_at_socket_lock_cancel_commands(live, command):
    _, left, right, _ = live
    for member in (left, right):
        member.track = make_track(playing=True, track_id="123")
    right.client._ws = SimpleNamespace(send=AsyncMock())
    right.client.pin_access_token = "test"
    async with right.client._lock:
        if command == "replace":
            action = right.async_play_deeplink(URL, pair_id=PAIR_ID, replace_track_id="123")
        else:
            value = {"seek": 10, "repeat": "all", "shuffle": True}.get(command)
            action = right.async_execute(command, value, pair_id=PAIR_ID)
        task = asyncio.create_task(action)
        await asyncio.sleep(0)
        left.track.track_id = right.track.track_id = "456"
    with pytest.raises(HomeAssistantError):
        await asyncio.wait_for(task, 0.4)
    right.client._ws.send.assert_not_awaited()


async def test_ha_pair_controls_use_the_current_role_and_optimistic_values(live):
    _, left, right, entities = live
    player = entities[-1]
    for member in (left, right):
        for method in ("media_shuffle", "media_repeat", "media_mute", "set_volume", "seek_to"):
            setattr(member.client, method, AsyncMock())
    right.state.volume_percent = 50
    await player.async_set_shuffle(True)
    await player.async_set_repeat("one")
    await player.async_mute_volume(True)
    await player.async_media_seek(12)
    await player.async_volume_down()
    await player.async_volume_up()
    right.client.media_shuffle.assert_awaited_once_with(True)
    right.client.media_repeat.assert_awaited_once_with("one")
    right.client.seek_to.assert_awaited_once_with(12)
    right.client.media_mute.assert_awaited_once_with()
    assert player.is_volume_muted
    assert [c.args for c in right.client.set_volume.await_args_list] == [(45,), (50,)]
    for method in ("media_shuffle", "media_repeat", "media_mute", "set_volume", "seek_to"):
        getattr(left.client, method).assert_not_awaited()


async def test_history_selects_fresh_source_and_never_implicitly_clears(live, monkeypatch):
    hass, left, right, _ = live
    client = connection()
    client.user = SimpleNamespace(id="listener")
    right.track = None
    history = AsyncMock()
    history.async_list.return_value = []
    monkeypatch.setattr(ws, "async_get_play_history", AsyncMock(return_value=history))
    msg = {"id": 43, "pair_id": PAIR_ID, "scope": "played"}
    await ws.ws_history(hass, client, msg)
    history.async_list.assert_awaited_once_with("speaker:" + left.entry.entry_id, "recent")
    await ws.ws_history_clear(hass, client, msg)
    history.async_clear.assert_not_awaited()
    left.track = None
    await ws.ws_history(hass, client, msg)
    assert client.send_error.call_args.args[1] == "stereo_source_unknown"
    await ws.ws_history(hass, client, dict(msg, scope="launches"))
    assert history.async_list.await_args.args == ("listener", "recent")
    await ws.ws_history(hass, client, dict(msg, scope="launches", pair_id="bad"))
    assert client.send_error.call_args.args[1] == "stereo_pair_unavailable"


def test_unloading_peer_invalidates_subscription_exactly_once(live, monkeypatch):
    hass, left, right, _ = live
    client = connection()
    monkeypatch.setattr(ws.websocket_api, "event_message", lambda n, p: p, raising=False)
    ws.ws_subscribe(hass, client, {"id": 7, "entry_id": left.entry.entry_id})
    notify(right)
    assert "topology_changed" not in client.send_message.call_args.args[0]
    client.reset_mock()
    for unload in right.unload_callbacks:
        unload()
    notify(left)
    client.send_message.assert_called_once_with({"topology_changed": True, "terminated": True})
    ws.ws_devices(hass, client, {"id": 99})
    assert client.send_result.call_args.args[1]["pairs"] == []
    client.subscriptions[7]()
    assert not stereo_player.stereo_registry(hass)._watchers


@pytest.mark.parametrize("action", ["play", "pause", "deeplink"])
async def test_transport_queue_rechecks_membership_before_socket_write(live, action):
    _, left, right, _ = live
    socket = SimpleNamespace(send=AsyncMock())
    right.client._ws = socket
    right.client.pin_access_token = "test"
    async with right.client._lock:
        request = (right.async_play_deeplink(URL, pair_id=PAIR_ID)
                   if action == "deeplink" else right.async_execute(action, pair_id=PAIR_ID))
        task = asyncio.create_task(request)
        await asyncio.sleep(0)
        assert not task.done()
        for member in (left, right):
            member.device_state.stereo_pair_device = ""
            member.device_state.stereo_pair_active = False
            member.device_state.stereo_pair_channel = ""
    with pytest.raises(HomeAssistantError):
        await asyncio.wait_for(task, 0.3)
    socket.send.assert_not_awaited()
    assert not right.client._pending


@pytest.mark.parametrize("change", ["incomplete", "unloaded"])
async def test_selection_pinned_across_async_search(live, change, monkeypatch):
    hass, left, right, _ = live
    if change == "incomplete":
        right.device_state.stereo_pair_device = ""

    async def lookup(hass, data):
        if change == "unloaded":
            left.entry.runtime_data = None
        else:
            for speaker in (left, right):
                speaker.device_state.stereo_pair_device = ""
                speaker.device_state.stereo_pair_active = False
                speaker.device_state.stereo_pair_channel = ""
        return URL

    native = AsyncMock(return_value=True)
    monkeypatch.setattr(coordinator, "send_play_deeplink", native)
    monkeypatch.setattr(services, "_resolve_deeplink", lookup)
    with pytest.raises(HomeAssistantError):
        await services._handle_play_music(hass, ServiceCall(data={"query": "music"}))
    native.assert_not_awaited()


async def test_device_automation_uses_one_guarded_route_and_no_wildcard_trigger(live):
    from homeassistant.exceptions import InvalidDeviceAutomationConfig

    hass, left, right, _ = live
    registry = dr.async_get(hass)
    for uid, ids in (("P", {("sber_stereo_pair", PAIR_ID)}), ("L", set())):
        registry.register(SimpleNamespace(id=uid, config_entry_id=left.entry.entry_id, identifiers=ids))
    for c in (left, right):
        c.client.media_play = AsyncMock()
        c.client.media_pause = AsyncMock()
    right.track.playing = True
    actions = await device_action.async_get_actions(hass, "P")
    assert {a["type"] for a in actions} == {"play", "pause", "next", "previous"}
    assert await device_trigger.async_get_triggers(hass, "P") == []
    with pytest.raises(InvalidDeviceAutomationConfig):
        await device_trigger.async_attach_trigger(
            hass, {"device_id": "P", "type": "track_changed"}, AsyncMock(), {},
        )
    for uid in ("P", "L"):
        with pytest.raises(HomeAssistantError):
            await device_action.async_call_action_from_config(
                hass, {"device_id": uid, "type": "play"}, {}, None,
            )
    with pytest.raises(InvalidDeviceAutomationConfig):
        await device_action.async_call_action_from_config(
            hass, {"device_id": "P", "type": "find_remote"}, {}, None,
        )
    left.client.media_play.assert_not_awaited()
    right.client.media_play.assert_not_awaited()
    await device_action.async_call_action_from_config(
        hass, {"device_id": "P", "type": "pause"}, {}, None,
    )
    right.client.media_pause.assert_awaited_once()
    left.client.media_pause.assert_not_awaited()


async def test_invalid_mode_blocks_cached_master_until_valid_update(live, monkeypatch):
    hass, _, right, _ = live
    native = AsyncMock(return_value=True)
    monkeypatch.setattr(coordinator, "send_play_deeplink", native)
    client = connection()
    for raw in ({"mode": 42, "stereoPair": {"active": True}}, {"stereoPair": {"active": True}}):
        new = _parsers.parse_device_state({"multiroom": raw})
        right.state.device = _parsers.merge_stereo_device_state(right.device_state, new)
        assert right.device_state.multiroom_mode == "MASTER"
        await ws.ws_play(hass, client, {"id": 8, "pair_id": PAIR_ID, "deeplink": URL})
        native.assert_not_awaited()
        assert client.send_error.call_args.args[1] == "stereo_route_unknown"
    new = _parsers.parse_device_state({"multiroom": {"mode": "MASTER"}})
    right.state.device = _parsers.merge_stereo_device_state(right.device_state, new)
    await ws.ws_play(hass, client, {"id": 9, "pair_id": PAIR_ID, "deeplink": URL})
    native.assert_awaited_once()
