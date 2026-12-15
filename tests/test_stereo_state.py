"""Trustworthy stereo snapshots from complete, partial and malformed GET_STATE."""

from __future__ import annotations

import json

import pytest
from sboom_ha import _parsers
from sboom_ha._models import DeviceState, SpeakerState


def _paired_device() -> DeviceState:
    return _parsers.parse_device_state(
        {
            "multiroom": {
                "mode": "STEREO_PAIR",
                "stereoPair": {
                    "active": True,
                    "channelFromConfig": "left",
                    "pairDeviceFromConfig": "DEV-PEER",
                },
            },
            "network": {"connection_type": "wifi"},
        }
    )


def test_volume_only_update_preserves_whole_paired_device():
    """Robustness: a synthetic volume-only update cannot remove known topology."""
    old = _paired_device()
    update = _parsers.parse_state(b'{"volume":{"percent":42,"muted":false}}')

    merged = _parsers.merge_stereo_device_state(old, update.device)

    assert update.device is None
    assert merged is old
    assert merged.stereo_pair_device == "DEV-PEER"
    assert merged.network_type == "wifi"
    assert not _parsers.state_has_stereo_update(update)


def test_partial_active_update_preserves_peer_channel_and_mode():
    old = _paired_device()
    update = _parsers.parse_device_state(
        {"multiroom": {"stereoPair": {"active": False}}}
    )

    merged = _parsers.merge_stereo_device_state(old, update)

    assert merged.stereo_pair_active is False
    assert merged.stereo_pair_device == "DEV-PEER"
    assert merged.stereo_pair_channel == "left"
    assert merged.multiroom_mode == "STEREO_PAIR"
    assert old.stereo_pair_active is True
    assert _parsers.state_has_stereo_update(SpeakerState(device=update))


@pytest.mark.parametrize("empty", ["", None])
def test_explicit_empty_pair_config_clears_previous_values(empty):
    update = _parsers.parse_device_state(
        {
            "multiroom": {
                "mode": "NONE",
                "stereoPair": {
                    "active": False,
                    "channelFromConfig": empty,
                    "pairDeviceFromConfig": empty,
                },
            }
        }
    )

    merged = _parsers.merge_stereo_device_state(_paired_device(), update)

    assert merged.stereo_pair_active is False
    assert merged.stereo_pair_channel is None
    assert merged.stereo_pair_device is None
    assert merged.multiroom_mode == "NONE"
    assert _parsers.state_has_stereo_update(SpeakerState(device=update))


@pytest.mark.parametrize("invalid", [0, 1, "false", "", None, {}, []])
def test_invalid_active_cannot_erase_trusted_activity(invalid):
    update = _parsers.parse_device_state(
        {"multiroom": {"stereoPair": {"active": invalid}}}
    )

    assert update.stereo_pair_active is None
    merged = _parsers.merge_stereo_device_state(_paired_device(), update)
    assert merged.stereo_pair_active is True
    assert merged.stereo_pair_device == "DEV-PEER"
    assert not _parsers.state_has_stereo_update(SpeakerState(device=update))


@pytest.mark.parametrize("invalid", [0, 123, True, {}, [], "x" * 257])
def test_invalid_partner_cannot_replace_or_erase_trusted_peer(invalid):
    update = _parsers.parse_device_state(
        {"multiroom": {"stereoPair": {"pairDeviceFromConfig": invalid}}}
    )

    assert update.stereo_pair_device is None
    merged = _parsers.merge_stereo_device_state(_paired_device(), update)
    assert merged.stereo_pair_device == "DEV-PEER"
    assert not _parsers.state_has_stereo_update(SpeakerState(device=update))


@pytest.mark.parametrize("invalid", [0, True, {}, [], "center", "LEFT/RIGHT"])
def test_unknown_channel_cannot_erase_trusted_channel(invalid):
    update = _parsers.parse_device_state(
        {"multiroom": {"stereoPair": {"channelFromConfig": invalid}}}
    )

    assert update.stereo_pair_channel is None
    merged = _parsers.merge_stereo_device_state(_paired_device(), update)
    assert merged.stereo_pair_channel == "left"
    assert not _parsers.state_has_stereo_update(SpeakerState(device=update))


@pytest.mark.parametrize("channel, normalized", [("LEFT", "left"), (" Right ", "right")])
def test_valid_channel_and_peer_are_normalized(channel, normalized):
    update = _parsers.parse_device_state(
        {
            "multiroom": {
                "stereoPair": {
                    "active": True,
                    "channelFromConfig": channel,
                    "pairDeviceFromConfig": " DEV-OTHER ",
                }
            }
        }
    )

    assert update.stereo_pair_active is True
    assert update.stereo_pair_channel == normalized
    assert update.stereo_pair_device == "DEV-OTHER"


@pytest.mark.parametrize("invalid", [{}, [], 1, False])
def test_invalid_mode_cannot_replace_trusted_mode(invalid):
    update = _parsers.parse_device_state({"multiroom": {"mode": invalid}})

    assert update.multiroom_mode is None
    merged = _parsers.merge_stereo_device_state(_paired_device(), update)
    assert merged.multiroom_mode == "STEREO_PAIR"
    assert not _parsers.state_has_stereo_update(SpeakerState(device=update))


def test_mode_preserves_unconfirmed_native_string_without_enum():
    update = _parsers.parse_device_state({"multiroom": {"mode": "UNCONFIRMED_NATIVE_MODE"}})

    assert update.multiroom_mode == "UNCONFIRMED_NATIVE_MODE"
    assert _parsers.state_has_stereo_update(SpeakerState(device=update))


@pytest.mark.parametrize("multiroom", [None, "invalid", [], {}, {"stereoPair": None}, {"stereoPair": []}])
def test_missing_or_malformed_multiroom_does_not_clear_trusted_pair(multiroom):
    update = _parsers.parse_device_state({"multiroom": multiroom})

    merged = _parsers.merge_stereo_device_state(_paired_device(), update)

    assert merged.stereo_pair_active is True
    assert merged.stereo_pair_channel == "left"
    assert merged.stereo_pair_device == "DEV-PEER"
    assert merged.multiroom_mode == "STEREO_PAIR"
    assert not _parsers.state_has_stereo_update(SpeakerState(device=update))


def test_non_stereo_subsystems_keep_existing_replacement_semantics():
    update = _parsers.parse_device_state({"network": {"connection_type": "ethernet"}})

    merged = _parsers.merge_stereo_device_state(_paired_device(), update)

    assert merged.network_type == "ethernet"
    assert merged.stereo_pair_device == "DEV-PEER"
    assert not _parsers.state_has_stereo_update(SpeakerState(device=update))


def test_manually_constructed_device_is_complete_snapshot():
    update = DeviceState(stereo_pair_active=False)

    merged = _parsers.merge_stereo_device_state(_paired_device(), update)

    assert merged.stereo_pair_active is False
    assert merged.stereo_pair_channel is None
    assert merged.stereo_pair_device is None
    assert merged.multiroom_mode is None
    assert _parsers.state_has_stereo_update(SpeakerState(device=update))


def test_first_stereo_snapshot_is_used_without_old_device():
    update = _paired_device()

    merged = _parsers.merge_stereo_device_state(None, update)

    assert merged is update
    assert _parsers.merge_stereo_device_state(None, None) is None


def test_raw_json_remains_internal_and_solo_fixture_is_unchanged(device_state_raw):
    state = _parsers.parse_state(device_state_raw)

    assert state.raw_state_json == device_state_raw[2:-2].decode()
    assert state.device.multiroom_mode == "NONE"
    assert state.device.stereo_pair_active is False
    assert state.device.stereo_pair_channel is None
    assert state.device.stereo_pair_device is None
    assert state.device.led_brightness == 100
    assert _parsers.state_has_stereo_update(state)


@pytest.mark.parametrize(
    "field, malformed",
    [
        ("pairDeviceFromConfig", 123),
        ("pairDeviceFromConfig", {"id": "DEV-PEER"}),
        ("channelFromConfig", 1),
        ("channelFromConfig", "center"),
        ("active", "false"),
        ("active", None),
    ],
)
async def test_malformed_first_snapshot_blocks_native_start(field, malformed):
    from sboom_ha import stereo

    from tests._fakes import build_coordinator

    config = {"active": False, "channelFromConfig": "", "pairDeviceFromConfig": ""}
    config[field] = malformed
    state = _parsers.parse_state(json.dumps({"multiroom": {"stereoPair": config}}).encode())
    coord = build_coordinator(state=state)
    calls = []

    assert stereo.resolve_stereo(coord).status == "conflict"
    with pytest.raises(stereo.StereoPlaybackError):
        async with stereo.async_stereo_playback(coord):
            calls.append("native")
    assert calls == []


@pytest.mark.parametrize(
    "native_field, malformed, valid_clear, marker, model_field, cleared_value",
    [
        (
            "pairDeviceFromConfig", 123, "", "invalid_stereo_pair_device",
            "stereo_pair_device", None,
        ),
        (
            "channelFromConfig", 7, "", "invalid_stereo_pair_channel",
            "stereo_pair_channel", None,
        ),
        ("active", "false", False, "invalid_stereo_pair_active", "stereo_pair_active", False),
    ],
)
def test_invalid_marker_survives_unrelated_partial_update_until_valid_clear(
    native_field, malformed, valid_clear, marker, model_field, cleared_value,
):
    first = _parsers.parse_device_state(
        {"multiroom": {"stereoPair": {native_field: malformed}}}
    )
    unrelated = _parsers.parse_device_state({"multiroom": {"mode": "NONE"}})
    merged = _parsers.merge_stereo_device_state(first, unrelated)

    assert marker in first.stereo_fields_present
    assert marker in merged.stereo_fields_present
    assert not _parsers.state_has_stereo_update(SpeakerState(device=first))

    valid = _parsers.parse_device_state(
        {"multiroom": {"stereoPair": {native_field: valid_clear}}}
    )
    cleared = _parsers.merge_stereo_device_state(merged, valid)
    assert marker not in cleared.stereo_fields_present
    assert getattr(cleared, model_field) is cleared_value
    assert _parsers.state_has_stereo_update(SpeakerState(device=valid))


async def test_explicit_valid_solo_snapshot_clears_invalid_configuration():
    from sboom_ha import stereo

    from tests._fakes import build_coordinator

    first = _parsers.parse_device_state(
        {"multiroom": {"stereoPair": {"pairDeviceFromConfig": 123}}}
    )
    valid = _parsers.parse_device_state(
        {
            "multiroom": {
                "stereoPair": {
                    "active": False,
                    "channelFromConfig": "",
                    "pairDeviceFromConfig": "",
                }
            }
        }
    )
    merged = _parsers.merge_stereo_device_state(first, valid)
    coord = build_coordinator(state=SpeakerState(device=merged))
    calls = []

    assert "invalid_stereo_pair_device" in first.stereo_fields_present
    assert stereo.resolve_stereo(coord).status == "unpaired"
    async with stereo.async_stereo_playback(coord):
        calls.append("native")
    assert calls == ["native"]


def test_explicit_peer_clear_survives_partial_update_before_topology_resolution():
    from sboom_ha import stereo

    from tests._fakes import build_coordinator, make_entry
    from tests._ha_stubs import HomeAssistant

    hass = HomeAssistant()
    first = build_coordinator(
        hass=hass,
        entry=make_entry(device_id="dev-a", entry_id="entry-a"),
        state=SpeakerState(device=_parsers.parse_device_state({})),
    )
    second = build_coordinator(
        hass=hass,
        entry=make_entry(device_id="dev-b", entry_id="entry-b"),
        state=SpeakerState(device=_parsers.parse_device_state(
            {"multiroom": {"stereoPair": {"pairDeviceFromConfig": "dev-a"}}}
        )),
    )
    assert stereo.resolve_stereo(first).status == "incomplete"

    cleared = _parsers.merge_stereo_device_state(
        second.device_state,
        _parsers.parse_device_state(
            {"multiroom": {"stereoPair": {"pairDeviceFromConfig": ""}}}
        ),
    )
    partial = _parsers.parse_device_state({"multiroom": {"stereoPair": {"active": False}}})
    # No topology resolution between the explicit clear and this partial update.
    second.state = SpeakerState(device=_parsers.merge_stereo_device_state(cleared, partial))

    assert stereo.resolve_stereo(first).status == "unpaired"
    assert stereo.resolve_stereo(second).status == "unpaired"
