"""Все пользовательские пути запуска проходят одну защиту стереопары."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.exceptions import HomeAssistantError
from sboom_ha import coordinator as coordinator_module
from sboom_ha import services, websocket_api
from sboom_ha._models import DeviceState, SpeakerState
from sboom_ha.button import _play_pause
from sboom_ha.media_player import SboomMediaPlayer

from tests._fakes import build_coordinator, make_entry, make_track
from tests._ha_stubs import HomeAssistant, ServiceCall


@pytest.fixture
def stereo_pair():
    hass = HomeAssistant()
    members = []
    for own, peer, channel in [("left", "right", "left"), ("right", "left", "right")]:
        coord = build_coordinator(
            hass=hass,
            entry=make_entry(entry_id=own, device_id=own, host=f"192.0.2.{len(members)+10}"),
            track=make_track(playing=False),
            state=SpeakerState(device=DeviceState(
                stereo_pair_active=True,
                multiroom_mode="NONE",
                stereo_pair_channel=channel,
                stereo_pair_device=peer,
            )),
        )
        coord.connected = True
        coord.async_request_refresh = AsyncMock()
        members.append(coord)
    return members


@pytest.mark.parametrize("route", ["coordinator", "media_player", "button"])
async def test_resume_routes_block_busy_partner(stereo_pair, route):
    first, second = stereo_pair
    first.track.playing = True
    sent = []

    async def send():
        sent.append("play")

    second.client.media_play = send
    with pytest.raises(HomeAssistantError):
        if route == "coordinator":
            await second.async_execute("play")
        elif route == "media_player":
            await SboomMediaPlayer(second, second.entry).async_media_play()
        else:
            await _play_pause(second)
    assert sent == []


async def test_pause_stays_available_while_partner_is_playing(stereo_pair):
    first, second = stereo_pair
    first.track.playing = second.track.playing = True
    sent = []

    async def send():
        sent.append("pause")

    second.client.media_pause = send
    await _play_pause(second)
    assert sent == ["pause"]


@pytest.mark.parametrize("route", ["direct", "ws", "service"])
async def test_content_start_never_reaches_native_client_when_partner_busy(
    stereo_pair, monkeypatch, route
):
    first, second = stereo_pair
    first.track.playing = True
    sent = []

    async def native(client, url):
        sent.append((client.host, url))
        return True

    monkeypatch.setattr(coordinator_module, "send_play_deeplink", native, raising=False)
    if route == "ws":
        connection = MagicMock()
        await websocket_api.ws_play(second.hass, connection, {
            "id": 71, "type": "sboom/play", "entry_id": second.entry.entry_id,
            "deeplink": "staros://music?tid=42&pt=track",
        })
        assert connection.send_error.call_args.args[1].startswith("stereo_")
        connection.send_result.assert_not_called()
    else:
        with pytest.raises(HomeAssistantError) as caught:
            if route == "direct":
                await second.async_play_deeplink("staros://music?tid=42&pt=track")
            else:
                monkeypatch.setattr(services, "_coords_from_call", lambda *a, **k: [second])
                await services._handle_play_music(second.hass, ServiceCall(data={
                    "url": "staros://music?tid=42&pt=track",
                }))
        assert caught.value.code.startswith("stereo_")
    assert sent == []


async def test_service_dispatches_once_when_both_members_selected(stereo_pair, monkeypatch):
    first, second = stereo_pair
    sent = []

    async def native(client, url):
        sent.append(client.host)
        return True

    monkeypatch.setattr(coordinator_module, "send_play_deeplink", native, raising=False)
    monkeypatch.setattr(services, "_coords_from_call", lambda *a, **k: [first, second, first])
    await services._handle_play_music(first.hass, ServiceCall(data={
        "url": "staros://music?tid=42&pt=track",
    }))
    assert sent == [first.client.host]


@pytest.mark.asyncio
async def test_changed_membership_during_search_cannot_start_single_speaker(stereo_pair, monkeypatch):
    first, second = stereo_pair
    async def lookup(hass, data):
        for speaker in stereo_pair:
            speaker.device_state.stereo_pair_device = ""
            speaker.device_state.stereo_pair_active = False
            speaker.device_state.stereo_pair_channel = ""
        return "staros://music?tid=42&pt=track"

    native = AsyncMock(return_value=True)
    monkeypatch.setattr(coordinator_module, "send_play_deeplink", native)
    monkeypatch.setattr(services, "_coords_from_call", lambda *a, **k: [second, first])
    monkeypatch.setattr(services, "_resolve_deeplink", lookup)
    with pytest.raises(HomeAssistantError):
        await services._handle_play_music(first.hass, ServiceCall(data={"query": "music"}))
    native.assert_not_awaited()


async def test_ws_and_service_concurrent_starts_send_only_one_request(stereo_pair, monkeypatch):
    first, second = stereo_pair
    sent = []

    async def native(client, url):
        sent.append(client.host)
        await asyncio.sleep(0)
        return True

    monkeypatch.setattr(coordinator_module, "send_play_deeplink", native)
    monkeypatch.setattr(services, "_coords_from_call", lambda *a, **k: [second])
    connection = MagicMock()
    connection.user = None
    results = await asyncio.gather(
        websocket_api.ws_play(first.hass, connection, {
            "id": 90, "entry_id": first.entry.entry_id,
            "deeplink": "staros://music?tid=42&pt=track",
        }),
        services._handle_play_music(second.hass, ServiceCall(data={
            "url": "staros://music?tid=43&pt=track",
        })),
        return_exceptions=True,
    )
    assert len(sent) == 1
    assert isinstance(results[1], HomeAssistantError)
    connection.send_result.assert_called_once()


async def test_rejected_second_attempt_retains_first_successful_reservation(stereo_pair, monkeypatch):
    first, second = stereo_pair
    sent = []

    async def native(client, url):
        sent.append(client.host)
        return len(sent) != 2

    monkeypatch.setattr(coordinator_module, "send_play_deeplink", native)
    assert await first.async_play_deeplink("staros://music?tid=42&pt=track")
    with pytest.raises(coordinator_module.PlaybackRejectedError):
        await first.async_play_deeplink("staros://music?tid=43&pt=track")
    with pytest.raises(HomeAssistantError) as caught:
        await second.async_play_deeplink("staros://music?tid=44&pt=track")
    assert caught.value.code.startswith("stereo_")
    assert sent == [first.client.host, first.client.host]


async def test_ws_resume_returns_stereo_error(stereo_pair):
    first, second = stereo_pair
    first.track.playing = True
    second.client.media_play = AsyncMock()
    connection = MagicMock()
    await websocket_api.ws_command(second.hass, connection, {
        "id": 72, "type": "sboom/command", "entry_id": second.entry.entry_id,
        "action": "play",
    })
    assert connection.send_error.call_args.args[1].startswith("stereo_")
    second.client.media_play.assert_not_awaited()


def test_ws_state_exposes_pair_without_raw_json(stereo_pair):
    first, second = stereo_pair
    first.track.playing = True
    connection = MagicMock()
    websocket_api.ws_state(second.hass, connection, {"id": 73, "entry_id": second.entry.entry_id})
    payload = connection.send_result.call_args.args[1]
    assert payload["stereo"]["stereo_partner_entry_id"] == "left"
    assert payload["stereo"]["stereo_playback_blocked"] is True
    assert "raw_state_json" not in repr(payload)


def test_partial_state_keeps_stereo_in_coordinator(stereo_pair):
    from sboom_ha._parsers import parse_state

    first, _ = stereo_pair
    merged = first._merge_state(parse_state(b'{"volume":{"percent":8}}'))
    assert merged.device.stereo_pair_device == "right"
    assert merged.device.stereo_pair_channel == "left"


def test_fresh_playback_timestamp_does_not_reset_position_clock(stereo_pair, monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace

    first, _ = stereo_pair
    first.track.received_monotonic = 100.0
    first.track.received_ts = 1000.0
    monkeypatch.setattr(coordinator_module, "time", SimpleNamespace(
        monotonic=lambda: 200.0, time=lambda: 2000.0,
    ))
    updated = first._stamp_track(replace(first.track))
    assert updated.received_monotonic == 100.0
    assert first.playback_updated_at == 200.0


def test_subscription_updates_when_partner_starts(stereo_pair, monkeypatch):
    first, second = stereo_pair
    listeners = {}
    removed = []
    for coord in stereo_pair:
        def listen(callback, entry_id=coord.entry.entry_id):
            listeners[entry_id] = callback
            return lambda: removed.append(entry_id)
        coord.async_add_listener = listen
    connection = MagicMock()
    connection.subscriptions = {}
    monkeypatch.setattr(websocket_api.websocket_api, "event_message", lambda msg_id, event: {
        "id": msg_id, "type": "event", "event": event,
    }, raising=False)
    websocket_api.ws_subscribe(second.hass, connection, {
        "id": 80, "entry_id": second.entry.entry_id,
    })
    first.track.playing = True
    assert "left" in listeners
    listeners["left"]()
    assert connection.send_message.call_args.args[0]["event"]["stereo"]["stereo_playback_blocked"] is True
    connection.subscriptions[80]()
    assert sorted(removed) == ["left", "right"]


def test_explicit_pair_clear_is_honored_in_coordinator(stereo_pair):
    from sboom_ha._parsers import parse_state

    first, _ = stereo_pair
    merged = first._merge_state(parse_state(
        b'{"multiroom":{"mode":"NONE","stereoPair":{"active":false,'
        b'"channelFromConfig":"","pairDeviceFromConfig":""}}}'
    ))
    assert merged.device.stereo_pair_active is False
    assert merged.device.stereo_pair_device is None
