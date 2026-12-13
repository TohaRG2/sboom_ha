"""Native stereo topology and playback exclusion, without opening transports."""

from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError
from datetime import timedelta
from types import SimpleNamespace

import pytest
from homeassistant.exceptions import HomeAssistantError
from sboom_ha import stereo
from sboom_ha._models import DeviceState, TrackInfo
from sboom_ha.const import CONF_DEVICE_ID, CONF_DEVICE_MODEL, CONF_HOST, DOMAIN

from tests._ha_stubs import HomeAssistant


def speaker(hass, device_id, entry_id, peer=None, channel=None, active=None):
    entry = SimpleNamespace(
        entry_id=entry_id,
        data={CONF_DEVICE_ID: device_id},
        runtime_data=None,
    )
    coord = SimpleNamespace(
        hass=hass,
        entry=entry,
        connected=True,
        track=TrackInfo(),
        device_state=DeviceState(
            stereo_pair_device=peer,
            stereo_pair_channel=channel,
            stereo_pair_active=active,
        ),
        update_interval=timedelta(seconds=5),
    )
    entry.runtime_data = coord
    hass.config_entries.add(entry)
    return coord


@pytest.fixture
def pair():
    hass = HomeAssistant()
    left = speaker(hass, "dev-a", "entry-a", "dev-b", "left", False)
    right = speaker(hass, "dev-b", "entry-b", "dev-a", "RIGHT", False)
    return left, right


def register(coord, entity_id):
    registry_entry = SimpleNamespace(
        config_entry_id=coord.entry.entry_id,
        unique_id=f"{DOMAIN}_{coord.entry.data[CONF_DEVICE_ID]}",
        entity_id=entity_id,
        platform=DOMAIN,
    )
    coord.hass.data.setdefault("entity_registry", {}).setdefault("test-device", []).append(
        registry_entry,
    )
    return registry_entry


def test_reciprocal_pair_is_confirmed_when_currently_inactive(pair):
    left, right = pair
    info = stereo.resolve_stereo(left)
    assert info.status == "confirmed"
    assert info.device_id == "dev-a"
    assert info.partner_device_id == "dev-b"
    assert info.partner is right
    assert info.members == ("entry-a", "entry-b")
    assert info.pair_key == ("dev-a", "dev-b")
    assert info.channel == "left"
    with pytest.raises(FrozenInstanceError):
        info.status = "unpaired"


def native_speaker(hass, serial, entry_id, peer=None, channel=None, model="sberboom-r2"):
    coord = speaker(hass, serial, entry_id, peer, channel, True if channel else None)
    coord.entry.data[CONF_DEVICE_MODEL] = model
    return coord


@pytest.mark.parametrize("reverse", [None, "a" * 24, "sberboom-r2_" + "a" * 24])
async def test_real_peer_formats(reverse):
    hass = HomeAssistant()
    a, b = "a" * 24, "b" * 24
    left = native_speaker(hass, a, "L", f"sberboom-r2_{b}", "left")
    right = native_speaker(hass, b, "R", reverse, "right" if reverse else None)
    for own, other, serial in ((left, right, b), (right, left, a)):
        info = stereo.resolve_stereo(own)
        assert info.status == ("confirmed" if reverse else "incomplete")
        assert info.partner is other
        assert info.partner_device_id == serial
        assert info.pair_key == (a, b)
        assert info.members == ("L", "R")
        if reverse is None:
            with pytest.raises(stereo.StereoPlaybackError) as error:
                async with stereo.async_stereo_playback(own):
                    pytest.fail("one-sided pair reached native playback")
            assert error.value.code == "stereo_pair_incomplete"
    assert stereo.stereo_attributes(left)["stereo_pair_device"] == f"sberboom-r2_{b}"


def test_pair_digest_preserves_beta_identity_across_channel_and_order_changes():
    assert stereo.pair_digest(("a" * 24, "b" * 24)) == "504644658c6af35ed0548beb"
    assert stereo.pair_digest(("b" * 24, "a" * 24)) == "504644658c6af35ed0548beb"


def test_match_only_full_target_alias_with_underscores_and_unrelated_speakers():
    hass = HomeAssistant()
    left = native_speaker(hass, "dev_a", "L", "model_2_dev_b", "left", model="model_1")
    right = native_speaker(hass, "dev_b", "R", "model_1_dev_a", "right", model="model_2")
    solo = native_speaker(hass, "b", "solo")
    other = native_speaker(hass, "another_dev_b", "unrelated")
    assert stereo.resolve_stereo(left).partner is right
    assert stereo.resolve_stereo(right).status == "confirmed"
    assert stereo.resolve_stereo(solo).status == "unpaired"
    assert stereo.resolve_stereo(other).status == "unpaired"
    left.device_state.stereo_pair_channel = "right"
    assert stereo.resolve_stereo(right).status == "conflict"
    right.device_state.stereo_pair_channel = "left"
    assert stereo.resolve_stereo(left).pair_key == ("dev_a", "dev_b")


@pytest.mark.parametrize("model", ["sberboom-r2", None])
@pytest.mark.parametrize("peer", ["wrong_B", "sberboom-r2_b", "SBERBOOM-R2_B"])
def test_mismatching_alias_never_confirms_or_selects_by_suffix(model, peer):
    hass = HomeAssistant()
    left = native_speaker(hass, "A", "L", peer)
    right = native_speaker(hass, "B", "R", "A", model=model)
    for coord in (left, right):
        assert stereo.resolve_stereo(coord).status == "conflict"
        assert stereo.stereo_attributes(coord)["stereo_playback_blocked"] is True


@pytest.mark.parametrize("native", [None, "192.0.2.11", "2001:db8::11"])
def test_host_or_ip_cannot_confirm_a_pair(native):
    hass = HomeAssistant()
    host = native or "192.0.2.11"
    left = native_speaker(hass, "A", "L", host)
    right = native_speaker(hass, native, "R", "A")
    right.entry.data[CONF_HOST] = host
    for coord in (left, right):
        assert stereo.resolve_stereo(coord).status != "confirmed"
        assert stereo.stereo_attributes(coord)["stereo_playback_blocked"] is True


def test_ambiguous_raw_and_model_alias_blocks_both_candidates():
    hass = HomeAssistant()
    source = native_speaker(hass, "A", "L", "sberboom-r2_B")
    first = native_speaker(hass, "B", "R")
    second = native_speaker(hass, "sberboom-r2_B", "C")
    for coord in (source, first, second):
        assert stereo.resolve_stereo(coord).status == "conflict"
        assert stereo.stereo_attributes(coord)["stereo_playback_blocked"] is True


def test_prefixed_self_and_third_party_claims_conflict():
    hass = HomeAssistant()
    first = native_speaker(hass, "A", "L", "sberboom-r2_A")
    assert stereo.resolve_stereo(first).status == "conflict"
    first.device_state.stereo_pair_device = "sberboom-r2_B"
    second = native_speaker(hass, "B", "R", "A")
    native_speaker(hass, "C", "third", "sberboom-r2_A")
    assert stereo.resolve_stereo(first).status == "conflict"
    assert stereo.resolve_stereo(second).status == "conflict"


def test_cached_prefixed_reference_resolves_after_discovery_and_explicit_clear():
    hass = HomeAssistant()
    first = native_speaker(hass, "A", "L", "sberboom-r2_B")
    assert stereo.resolve_stereo(first).status == "unresolved"
    first.entry.runtime_data = None
    second = native_speaker(hass, "B", "R")
    assert stereo.resolve_stereo(second).status == "unresolved"
    reloaded = native_speaker(hass, "A", "L")
    reloaded.device_state = None
    assert stereo.resolve_stereo(second).status == "incomplete"
    reloaded.device_state = DeviceState(
        stereo_pair_device="", stereo_fields_present=frozenset({"stereo_pair_device"})
    )
    assert stereo.resolve_stereo(second).status == "unpaired"


async def test_alias_change_does_not_bypass_pending_reservation():
    hass = HomeAssistant()
    left = native_speaker(hass, "A", "L", "sberboom-r2_B")
    right = native_speaker(hass, "B", "R", "sberboom-r2_A")
    async with stereo.async_stereo_playback(left):
        pass
    left.device_state.stereo_pair_device = "B"
    right.device_state.stereo_pair_device = "A"
    assert (
        stereo.stereo_attributes(right)["stereo_playback_block_code"] == "stereo_partner_reserved"
    )
    with pytest.raises(stereo.StereoPlaybackError) as error:
        async with stereo.async_stereo_playback(right):
            pytest.fail("alias change bypassed existing reservation")
    assert error.value.code == "stereo_partner_reserved"


@pytest.mark.parametrize("missing", [False, True])
async def test_own_unknown_or_stale_playback_blocks_paired_start(pair, monkeypatch, missing):
    left, _ = pair
    monkeypatch.setattr(stereo, "monotonic", lambda: 100.0)
    if missing:
        left.track = None
    else:
        left.playback_updated_at = 1.0
    with pytest.raises(stereo.StereoPlaybackError) as error:
        async with stereo.async_stereo_playback(left):
            pytest.fail("start with unknown local state")
    assert error.value.code == ("stereo_member_unknown" if missing else "stereo_member_stale")


@pytest.fixture
def active_pair(pair):
    for member in pair:
        member.device_state.stereo_pair_active = True
        member.device_state.multiroom_mode = "NONE"
    return pair


@pytest.mark.parametrize(
    ("own_mode", "other_mode", "expected"),
    [
        ("NONE", "NONE", None),
        ("MASTER", "SLAVE", None),
        ("MASTER", "NONE", None),
        ("NONE", "SLAVE", None),
        ("SLAVE", "MASTER", "stereo_route_unknown"),
        ("SLAVE", "NONE", "stereo_route_unknown"),
        ("NONE", "MASTER", "stereo_route_unknown"),
        ("MASTER", "MASTER", "stereo_pair_conflict"),
        ("SLAVE", "SLAVE", "stereo_pair_conflict"),
        ("MULTIROOM", "MULTIROOM", "stereo_route_unknown"),
        (None, None, "stereo_route_unknown"),
    ],
)
async def test_logical_target_checks_the_selected_route(
    active_pair, own_mode, other_mode, expected
):
    left, right = active_pair
    left.device_state.multiroom_mode = own_mode
    right.device_state.multiroom_mode = other_mode
    pair_id = stereo.pair_digest(("dev-a", "dev-b"))
    if expected:
        assert stereo.pair_route_error(left, right).code == expected
        assert stereo.pair_start_error(left).code == expected
        with pytest.raises(stereo.StereoPlaybackError) as error:
            async with stereo.async_stereo_playback(left, pair_id=pair_id):
                pytest.fail("unsafe route reached native playback")
        assert error.value.code == expected
    else:
        assert stereo.pair_route_error(left, right) is None
        assert stereo.pair_start_error(left) is None
        async with stereo.async_stereo_playback(left, pair_id=pair_id):
            pass


@pytest.mark.parametrize("inactive", [0, 1])
def test_inactive_member_prevents_logical_routing_not_physical_start(active_pair, inactive):
    left, right = active_pair
    active_pair[inactive].device_state.stereo_pair_active = False
    assert stereo.pair_route_error(left, right).code == "stereo_route_unknown"
    assert stereo.pair_start_error(left).code == "stereo_route_unknown"
    assert stereo.stereo_attributes(left)["stereo_playback_blocked"] is False


def test_conflicting_track_requires_two_fresh_active_ids(active_pair, monkeypatch):
    left, right = active_pair
    monkeypatch.setattr(stereo, "monotonic", lambda: 100.0)
    left.track.playing = True
    left.track.track_id, right.track.track_id = "1", "2"
    assert stereo.pair_route_error(left, right) is None
    right.track.buffering = True
    assert stereo.pair_route_error(left, right).code == "stereo_pair_conflict"
    assert stereo.pair_start_error(left).code == "stereo_pair_conflict"
    right.playback_updated_at = 10.0
    assert stereo.pair_route_error(left, right) is None
    right.playback_updated_at = 99.0
    right.track.track_id = "1"
    assert stereo.pair_route_error(left, right) is None
    assert stereo.pair_start_error(left).code == "stereo_partner_busy"


@pytest.mark.parametrize("busy", ["playing", "buffering"])
async def test_pair_start_guards_own_busy_state_without_changing_physical_route(active_pair, busy):
    left, _ = active_pair
    pair_id = stereo.pair_digest(("dev-a", "dev-b"))
    setattr(left.track, busy, True)
    assert stereo.pair_start_error(left).code == "stereo_member_busy"
    with pytest.raises(stereo.StereoPlaybackError) as error:
        async with stereo.async_stereo_playback(left, pair_id=pair_id):
            pytest.fail("pair command reached busy member")
    assert error.value.code == "stereo_member_busy"
    async with stereo.async_stereo_playback(left):
        pass


async def test_pair_start_blocks_same_owner_until_reservation_expires(active_pair, monkeypatch):
    left, right = active_pair
    pair_id = stereo.pair_digest(("dev-a", "dev-b"))
    monkeypatch.setattr(stereo, "monotonic", lambda: 10.0)
    assert stereo.pair_start_error(left) is None
    async with stereo.async_stereo_playback(left, pair_id=pair_id):
        pass
    for member in (left, right):
        assert stereo.pair_start_error(member).code == "stereo_partner_reserved"
        with pytest.raises(stereo.StereoPlaybackError) as error:
            async with stereo.async_stereo_playback(member, pair_id=pair_id):
                pytest.fail("second pair start bypassed the reservation")
        assert error.value.code == "stereo_partner_reserved"
    monkeypatch.setattr(stereo, "monotonic", lambda: 26.0)
    assert stereo.pair_start_error(left) is None


async def test_pair_start_never_falls_back_to_unpaired_or_mismatched_target(pair):
    left, right = pair
    for target in ("wrong", stereo.pair_digest(("dev-a", "dev-b"))):
        with pytest.raises(stereo.StereoPlaybackError) as error:
            async with stereo.async_stereo_playback(left, pair_id=target):
                pytest.fail("invalid pair activation")
        assert error.value.code == "stereo_pair_conflict"
        left.device_state = right.device_state = DeviceState()
    assert stereo.pair_start_error(left).code == "stereo_pair_conflict"


@pytest.mark.parametrize("change", ["unpair", "busy", "reservation", "offline", "role"])
async def test_pair_start_rechecks_members_after_waiting(active_pair, change):
    left, right = active_pair
    pair_id = stereo.pair_digest(("dev-a", "dev-b"))

    async def waiter():
        async with stereo.async_stereo_playback(left, pair_id=pair_id):
            pytest.fail("invalid pair activation after lock")

    async with stereo.async_stereo_playback(left, pair_id=pair_id):
        waiting = asyncio.create_task(waiter())
        await asyncio.sleep(0)
        if change == "unpair":
            left.device_state = right.device_state = DeviceState()
        if change == "busy":
            left.track.playing = True
        if change == "offline":
            left.connected = False
        if change == "role":
            right.device_state.multiroom_mode = "MASTER"
    with pytest.raises(stereo.StereoPlaybackError) as error:
        await waiting
    assert (
        error.value.code
        == {
            "unpair": "stereo_pair_conflict",
            "busy": "stereo_member_busy",
            "reservation": "stereo_partner_reserved",
            "offline": "stereo_member_offline",
            "role": "stereo_route_unknown",
        }[change]
    )


@pytest.mark.parametrize("reload_own", [False, True])
async def test_pair_waiter_does_not_use_reloaded_runtime_with_same_serial(active_pair, reload_own):
    left, right = active_pair
    pair_id = stereo.pair_digest(("dev-a", "dev-b"))

    async def waiter():
        async with stereo.async_stereo_playback(left, pair_id=pair_id):
            pytest.fail("waiter reached reloaded runtime")

    with pytest.raises(RuntimeError):
        async with stereo.async_stereo_playback(left):
            waiting = asyncio.create_task(waiter())
            await asyncio.sleep(0)
            if reload_own:
                speaker(left.hass, "dev-a", "entry-a", "dev-b", "left", True)
            else:
                speaker(right.hass, "dev-b", "entry-b", "dev-a", "right", True)
            raise RuntimeError("no prior ACK or reservation")
    with pytest.raises(stereo.StereoPlaybackError) as error:
        await waiting
    assert error.value.code == "stereo_pair_conflict"


async def test_two_independent_pairs_have_separate_reservations():
    hass = HomeAssistant()
    left = native_speaker(hass, "A", "1L", "sberboom-r2_B")
    one_right = native_speaker(hass, "B", "1R", "sberboom-r2_A")
    two_left = native_speaker(hass, "C", "2L", "sberboom-r2_D")
    right = native_speaker(hass, "D", "2R", "C")
    for member in (left, one_right, two_left, right):
        member.device_state.stereo_pair_active = True
        member.device_state.multiroom_mode = "NONE"
    async with stereo.async_stereo_playback(left, pair_id=stereo.pair_digest(("A", "B"))):
        pass
    assert stereo.pair_start_error(right) is None
    async with stereo.async_stereo_playback(right, pair_id=stereo.pair_digest(("C", "D"))):
        pass
    assert stereo.pair_start_error(right).code == "stereo_partner_reserved"


def test_names_rooms_and_equal_tracks_do_not_create_pair():
    hass = HomeAssistant()
    first = speaker(hass, "dev-a", "entry-a")
    second = speaker(hass, "dev-b", "entry-b")
    first.track = second.track = TrackInfo(title="Same song", playing=True)
    first.entry.data["device_name"] = second.entry.data["device_name"] = "Same speaker"
    assert stereo.resolve_stereo(first).status == "unpaired"
    assert stereo.stereo_attributes(first)["stereo_playback_blocked"] is False


@pytest.mark.parametrize("peer", [True, 7, [], {}, "   "])
def test_malformed_peer_is_a_conflict(peer):
    coord = speaker(HomeAssistant(), "dev-a", "entry-a", peer)
    assert stereo.resolve_stereo(coord).status == "conflict"
    assert stereo.stereo_attributes(coord)["stereo_playback_blocked"] is True


def test_self_reference_is_rejected():
    coord = speaker(HomeAssistant(), "dev-a", "entry-a", "dev-a")
    assert stereo.resolve_stereo(coord).status == "conflict"


def test_unknown_peer_keeps_raw_identity_without_inventing_an_entity():
    coord = speaker(HomeAssistant(), "dev-a", "entry-a", "not-loaded")
    info = stereo.resolve_stereo(coord)
    assert info.status == "unresolved"
    assert info.partner_device_id == "not-loaded"
    attrs = stereo.stereo_attributes(coord)
    assert attrs["stereo_pair_device"] == "not-loaded"
    assert attrs["stereo_partner_entity_id"] is None
    assert attrs["stereo_members"] == []
    assert attrs["stereo_playback_blocked"] is True
    assert attrs["stereo_playback_block_reason"]


def test_configured_but_unloaded_peer_is_unresolved(pair):
    left, right = pair
    right.entry.runtime_data = None
    info = stereo.resolve_stereo(left)
    assert info.status == "unresolved"
    assert info.partner is None
    assert info.members == ("entry-a", "entry-b")


def test_duplicate_native_identity_cannot_choose_arbitrary_partner(pair):
    left, _ = pair
    speaker(left.hass, "dev-b", "duplicate", "dev-a")
    assert stereo.resolve_stereo(left).status == "conflict"


def test_duplicate_own_identity_rejects_pair(pair):
    left, _ = pair
    speaker(left.hass, "dev-a", "duplicate", "dev-b")
    assert stereo.resolve_stereo(left).status == "conflict"


def test_one_sided_pair_is_incomplete_from_both_members(pair):
    left, right = pair
    right.device_state.stereo_pair_device = None
    assert stereo.resolve_stereo(left).status == "incomplete"
    assert stereo.resolve_stereo(right).status == "incomplete"
    assert stereo.resolve_stereo(right).partner is left


def test_unilateral_conflicting_reference_rejects_both_members(pair):
    left, right = pair
    right.device_state.stereo_pair_device = "dev-c"
    speaker(left.hass, "dev-c", "entry-c", "dev-b")
    assert stereo.resolve_stereo(left).status == "conflict"
    assert stereo.resolve_stereo(right).status == "conflict"


def test_additional_inbound_reference_cannot_confirm_ambiguous_pair(pair):
    left, right = pair
    speaker(left.hass, "dev-c", "entry-c", "dev-a")
    assert stereo.resolve_stereo(left).status == "conflict"
    assert stereo.resolve_stereo(right).status == "conflict"


@pytest.mark.parametrize(
    ("left_channel", "right_channel", "status"),
    [
        ("LEFT", "right", "confirmed"),
        ("left", "LEFT", "conflict"),
        (None, "right", "confirmed"),
        ("future-a", "future-b", "confirmed"),
        ("1", "2", "confirmed"),
    ],
)
def test_channels_compare_known_left_right_case_insensitively_without_guessed_enums(
    pair,
    left_channel,
    right_channel,
    status,
):
    left, right = pair
    left.device_state.stereo_pair_channel = left_channel
    right.device_state.stereo_pair_channel = right_channel
    assert stereo.resolve_stereo(left).status == status


def test_registry_renames_are_read_dynamically(pair):
    left, right = pair
    register(left, "media_player.original_a")
    partner_entity = register(right, "media_player.original_b")
    attrs = stereo.stereo_attributes(left)
    assert attrs["stereo_partner_entry_id"] == "entry-b"
    assert attrs["stereo_partner_entity_id"] == "media_player.original_b"
    assert attrs["stereo_members"] == ["media_player.original_a", "media_player.original_b"]
    assert attrs["stereo_pair_entry_ids"] == ["entry-a", "entry-b"]
    assert attrs["stereo_pair_active"] is False
    partner_entity.entity_id = "media_player.renamed_b"
    assert stereo.stereo_attributes(left)["stereo_partner_entity_id"] == "media_player.renamed_b"


def test_absent_registry_entry_does_not_invent_entity_id(pair):
    left, right = pair
    register(left, "media_player.actual_a")
    attrs = stereo.stereo_attributes(right)
    assert attrs["stereo_partner_entity_id"] == "media_player.actual_a"
    assert attrs["stereo_members"] == ["media_player.actual_a"]


@pytest.mark.parametrize("busy_field", ["playing", "buffering"])
async def test_busy_or_buffering_partner_blocks_native_start(pair, busy_field):
    left, right = pair
    setattr(right.track, busy_field, True)
    calls = []
    with pytest.raises(stereo.StereoPlaybackError) as error:
        async with stereo.async_stereo_playback(left):
            calls.append("native")
    assert calls == []
    assert isinstance(error.value, HomeAssistantError)
    assert error.value.code == "stereo_partner_busy"
    assert error.value.details["partner_entry_id"] == "entry-b"
    assert stereo.stereo_attributes(left)["stereo_playback_blocked"] is True


async def test_both_members_playing_does_not_guess_owner(pair):
    left, right = pair
    left.track.playing = right.track.playing = True
    for coord in pair:
        with pytest.raises(stereo.StereoPlaybackError):
            async with stereo.async_stereo_playback(coord):
                pytest.fail("both-playing pair reached native playback")
    right.track.playing = False
    async with stereo.async_stereo_playback(left):
        pass


async def test_offline_partner_blocks_even_with_configured_reciprocal_pair(pair):
    left, right = pair
    right.connected = False
    assert stereo.resolve_stereo(left).status == "confirmed"
    with pytest.raises(stereo.StereoPlaybackError) as error:
        async with stereo.async_stereo_playback(left):
            pytest.fail("offline partner reached native playback")
    assert error.value.code == "stereo_partner_offline"


@pytest.mark.parametrize("status", ["incomplete", "unresolved", "conflict"])
async def test_incomplete_or_conflicting_pair_fails_closed(pair, status):
    left, right = pair
    if status == "incomplete":
        right.device_state.stereo_pair_device = None
    elif status == "unresolved":
        left.device_state.stereo_pair_device = "unknown"
        right.device_state.stereo_pair_device = None
    else:
        right.device_state.stereo_pair_device = "other"
    with pytest.raises(stereo.StereoPlaybackError) as error:
        async with stereo.async_stereo_playback(left):
            pytest.fail("unsafe topology reached native playback")
    assert error.value.code == f"stereo_pair_{status}"


async def test_one_way_known_partner_still_reports_busy(pair):
    left, right = pair
    right.device_state.stereo_pair_device = None
    right.track.playing = True
    with pytest.raises(stereo.StereoPlaybackError) as error:
        async with stereo.async_stereo_playback(left):
            pytest.fail("known busy partner reached native playback")
    assert error.value.code == "stereo_partner_busy"


async def test_concurrent_starts_allow_only_one_native_callback(pair):
    left, right = pair
    entered, finish = asyncio.Event(), asyncio.Event()
    native_calls = []

    async def start(coord):
        async with stereo.async_stereo_playback(coord):
            native_calls.append(coord.entry.entry_id)
            entered.set()
            await finish.wait()

    first = asyncio.create_task(start(left))
    await entered.wait()
    second = asyncio.create_task(start(right))
    await asyncio.sleep(0)
    assert native_calls == ["entry-a"]
    finish.set()
    results = await asyncio.gather(first, second, return_exceptions=True)
    assert results[0] is None
    assert isinstance(results[1], stereo.StereoPlaybackError)
    assert native_calls == ["entry-a"]


async def test_reservation_expires_without_a_timer(pair, monkeypatch):
    left, right = pair
    now = [100.0]
    monkeypatch.setattr(stereo, "monotonic", lambda: now[0])
    async with stereo.async_stereo_playback(left):
        pass
    assert stereo.stereo_attributes(right)["stereo_playback_blocked"] is True
    now[0] = 114.9
    with pytest.raises(stereo.StereoPlaybackError) as error:
        async with stereo.async_stereo_playback(right):
            pytest.fail("reservation was ignored")
    assert error.value.code == "stereo_partner_reserved"
    now[0] = 115.0
    async with stereo.async_stereo_playback(right):
        pass


async def test_reservation_owner_can_start_another_track(pair):
    left, _ = pair
    async with stereo.async_stereo_playback(left):
        pass
    async with stereo.async_stereo_playback(left):
        pass


async def test_native_failure_does_not_reserve_or_lock_partner(pair):
    left, right = pair
    with pytest.raises(RuntimeError, match="native failure"):
        async with stereo.async_stereo_playback(left):
            raise RuntimeError("native failure")
    async with stereo.async_stereo_playback(right):
        pass


async def test_cancelled_native_start_releases_lock_and_reservation(pair):
    left, right = pair
    entered = asyncio.Event()

    async def start():
        async with stereo.async_stereo_playback(left):
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(start())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with stereo.async_stereo_playback(right):
        pass


async def test_cancelling_lock_waiter_does_not_release_owner_reservation(pair):
    left, right = pair
    entered, finish = asyncio.Event(), asyncio.Event()

    async def start(coord):
        async with stereo.async_stereo_playback(coord):
            entered.set()
            await finish.wait()

    owner = asyncio.create_task(start(left))
    await entered.wait()
    waiter = asyncio.create_task(start(right))
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    finish.set()
    await owner
    with pytest.raises(stereo.StereoPlaybackError):
        async with stereo.async_stereo_playback(right):
            pytest.fail("cancelled waiter removed successful owner's reservation")


@pytest.mark.parametrize("stale_member", [0, 1])
async def test_known_stale_pair_blocks_playback(pair, monkeypatch, stale_member):
    monkeypatch.setattr(stereo, "monotonic", lambda: 100.0)
    pair[stale_member].stereo_updated_at = 69.9
    with pytest.raises(stereo.StereoPlaybackError) as error:
        async with stereo.async_stereo_playback(pair[0]):
            pytest.fail("stale topology reached native playback")
    assert error.value.code == "stereo_partner_stale"
    assert stereo.stereo_attributes(pair[0])["stereo_playback_blocked"] is True


async def test_freshness_allows_three_configured_poll_intervals(pair, monkeypatch):
    left, right = pair
    monkeypatch.setattr(stereo, "monotonic", lambda: 100.0)
    right.update_interval = timedelta(seconds=20)
    right.stereo_updated_at = 40.0
    async with stereo.async_stereo_playback(left):
        pass


async def test_old_firmware_without_stereo_fields_is_unaffected():
    coord = speaker(HomeAssistant(), "dev-a", "entry-a")
    coord.stereo_updated_at = 0
    coord.connected = False
    calls = []
    async with stereo.async_stereo_playback(coord):
        calls.append("native")
    assert calls == ["native"]


def test_unloaded_known_partner_retains_registry_and_entry_identity(pair):
    left, right = pair
    register(right, "media_player.known_unloaded_partner")
    right.entry.runtime_data = None
    attrs = stereo.stereo_attributes(left)
    assert attrs["stereo_partner_entry_id"] == "entry-b"
    assert attrs["stereo_partner_entity_id"] == "media_player.known_unloaded_partner"
    assert attrs["stereo_playback_blocked"] is True


@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
async def test_failed_same_owner_retry_preserves_prior_success_until_original_expiry(
    pair,
    monkeypatch,
    failure,
):
    left, right = pair
    now = [100.0]
    monkeypatch.setattr(stereo, "monotonic", lambda: now[0])
    async with stereo.async_stereo_playback(left):
        pass
    now[0] = 110.0
    with pytest.raises(failure):
        async with stereo.async_stereo_playback(left):
            raise failure()
    now[0] = 114.9
    with pytest.raises(stereo.StereoPlaybackError) as error:
        async with stereo.async_stereo_playback(right):
            pytest.fail("failed retry erased a previous successful start")
    assert error.value.code == "stereo_partner_reserved"
    now[0] = 115.0
    async with stereo.async_stereo_playback(right):
        pass


async def test_observed_inbound_only_partner_unload_remains_blocked():
    hass = HomeAssistant()
    first = speaker(hass, "dev-a", "entry-a")
    second = speaker(hass, "dev-b", "entry-b", "dev-a")
    assert stereo.resolve_stereo(first).status == "incomplete"
    second.entry.runtime_data = None
    info = stereo.resolve_stereo(first)
    assert info.status == "unresolved"
    assert info.partner_device_id == "dev-b"
    assert info.members == ("entry-a", "entry-b")
    with pytest.raises(stereo.StereoPlaybackError):
        async with stereo.async_stereo_playback(first):
            pytest.fail("unloaded previously observed inbound partner was forgotten")


def test_observed_inbound_partner_reload_without_state_keeps_observed_identity():
    hass = HomeAssistant()
    first = speaker(hass, "dev-a", "entry-a")
    second = speaker(hass, "dev-b", "entry-b", "dev-a")
    assert stereo.resolve_stereo(first).status == "incomplete"
    second.entry.runtime_data = None
    stereo.resolve_stereo(first)
    reloaded = speaker(hass, "dev-b", "entry-b")
    reloaded.device_state = None
    assert stereo.resolve_stereo(first).status == "incomplete"
    assert stereo.resolve_stereo(first).partner is reloaded
    reloaded.device_state = DeviceState(
        stereo_pair_device="",
        stereo_pair_active=False,
        stereo_fields_present=frozenset({"stereo_pair_device", "stereo_pair_active"}),
    )
    assert stereo.resolve_stereo(first).status == "unpaired"


def test_reload_partial_active_update_does_not_clear_observed_peer():
    hass = HomeAssistant()
    first = speaker(hass, "dev-a", "entry-a")
    speaker(hass, "dev-b", "entry-b", "dev-a")
    assert stereo.resolve_stereo(first).status == "incomplete"
    reloaded = speaker(hass, "dev-b", "entry-b")
    reloaded.device_state = DeviceState(
        stereo_pair_active=False,
        stereo_fields_present=frozenset({"stereo_pair_active"}),
    )
    assert stereo.resolve_stereo(first).status == "incomplete"


def test_observed_peer_is_not_reused_for_an_entry_with_a_different_native_id():
    hass = HomeAssistant()
    first = speaker(hass, "dev-a", "entry-a")
    speaker(hass, "dev-b", "entry-b", "dev-a")
    assert stereo.resolve_stereo(first).status == "incomplete"
    replacement = speaker(hass, "dev-c", "entry-b")
    replacement.device_state = None
    assert stereo.resolve_stereo(first).status == "unpaired"


async def test_connected_partner_without_playback_metadata_fails_closed(pair):
    left, right = pair
    right.track = None
    assert stereo.stereo_attributes(left)["stereo_playback_blocked"] is True
    with pytest.raises(stereo.StereoPlaybackError) as error:
        async with stereo.async_stereo_playback(left):
            pytest.fail("missing playback metadata was treated as idle")
    assert error.value.code == "stereo_partner_unknown"


async def test_fresh_topology_does_not_make_old_playback_metadata_fresh(pair, monkeypatch):
    left, right = pair
    monkeypatch.setattr(stereo, "monotonic", lambda: 100.0)
    left.stereo_updated_at = right.stereo_updated_at = 100.0
    right.track.received_monotonic = 69.9
    with pytest.raises(stereo.StereoPlaybackError) as error:
        async with stereo.async_stereo_playback(left):
            pytest.fail("fresh GET_STATE concealed stale playback metadata")
    assert error.value.code == "stereo_partner_stale"


async def test_real_metadata_receipt_refreshes_unchanged_position_snapshot(pair, monkeypatch):
    left, right = pair
    monkeypatch.setattr(stereo, "monotonic", lambda: 100.0)
    right.track.received_monotonic = 1.0
    right.playback_updated_at = 100.0
    async with stereo.async_stereo_playback(left):
        pass


@pytest.mark.parametrize("field", ["device", "channel", "active"])
async def test_invalid_stereo_presence_metadata_blocks_first_snapshot(field):
    coord = speaker(HomeAssistant(), "dev-a", "entry-a")
    coord.device_state.stereo_fields_present = frozenset({f"invalid_stereo_pair_{field}"})
    assert stereo.resolve_stereo(coord).status == "conflict"
    with pytest.raises(stereo.StereoPlaybackError):
        async with stereo.async_stereo_playback(coord):
            pytest.fail("malformed first snapshot was treated as an independent speaker")
