"""Reproduce the two StarOS address formats in the diagnostics sent to issue #7."""

import json

import pytest
from sboom_ha import diagnostics
from sboom_ha._models import DeviceState, SpeakerState

from tests._fakes import build_coordinator, make_entry, make_track
from tests._ha_stubs import HomeAssistant


def _speaker(hass, serial, peer, channel):
    coord = build_coordinator(
        hass=hass,
        entry=make_entry(
            device_id=serial,
            entry_id=channel,
            device_model="sberboom-r2",
            device_name=f"SberBoom {serial}",
        ),
        track=make_track(playing=False, title="Private track"),
        state=SpeakerState(
            device=DeviceState(
                stereo_pair_device=peer,
                stereo_pair_channel=channel,
                stereo_pair_active=True,
                multiroom_mode="NONE",
            )
        ),
    )
    coord.entry.title = f"SberBoom {coord.client.host}"
    coord.connected = True
    return coord


async def test_real_native_ids_and_diagnostics_are_correlated_and_redacted(monkeypatch):
    hass = HomeAssistant()
    a, b = "a" * 24, "b" * 24
    left = _speaker(hass, a, f"sberboom-r2_{b}", "left")
    right = _speaker(hass, b, a, "right")
    monkeypatch.setattr(diagnostics, "monotonic", lambda: 102.0)
    left.stereo_updated_at = 99.0
    left.playback_updated_at = 100.0
    left.last_stereo_attempt = "guarded"
    left.track.artists = ["Private artist"]
    left.track.station_name = "Private station"
    left.track.album = "Private album"
    left.track.playlist_title = "Private playlist"
    left.track.raw = {"deeplink": "staros://private-deeplink"}
    right.last_stereo_attempt = "staros://private-deeplink"
    right.track.playing = True
    right.track.buffering = False
    exports = [
        await diagnostics.async_get_config_entry_diagnostics(hass, coord.entry)
        for coord in (left, right)
    ]
    first, second = [export["stereo"] for export in exports]
    assert first["device_hash"] == second["partner_hash"]
    assert second["device_hash"] == first["partner_hash"]
    assert first["status"] == second["status"] == "confirmed"
    assert first["peer_format"] == "model_serial"
    assert second["peer_format"] == "bare"
    assert first["match_count"] == second["match_count"] == 1
    assert first["track_present"] is True
    assert second["playing"] is True
    assert second["buffering"] is False
    assert first["stereo_age_sec"] == 3
    assert first["playback_age_sec"] == 2
    assert first["block_code"] == "stereo_partner_busy"
    assert first["last_attempt"] == "guarded"
    assert second["last_attempt"] is None
    serialized = json.dumps(exports)
    for private in (a, b, "private-deeplink", "Private ", "192.0.2.10", "test-pin-token"):
        assert private not in serialized


@pytest.mark.parametrize("stage", ["accepted", "rejected", "timeout", None])
async def test_unknown_peer_and_no_track_do_not_invent_diagnostic_values(stage):
    hass = HomeAssistant()
    left = _speaker(hass, "left-serial", "sberboom-r2_unloaded", "left")
    left.track = None
    left.last_stereo_attempt = stage
    result = await diagnostics.async_get_config_entry_diagnostics(hass, left.entry)
    section = result["stereo"]
    assert section["peer_format"] == "unknown"
    assert section["match_count"] == 0
    assert section["partner_hash"] is None
    assert section["last_attempt"] == stage
    assert section["track_present"] is False
    assert section["playing"] is section["buffering"] is None
    assert section["playback_age_sec"] is section["stereo_age_sec"] is None
    assert section["block_code"] == "stereo_pair_unresolved"


async def test_ambiguous_alias_has_no_canonical_diagnostic_partner():
    hass = HomeAssistant()
    left = _speaker(hass, "A", "sberboom-r2_B", "left")
    _speaker(hass, "B", "A", "right")
    _speaker(hass, "sberboom-r2_B", "A", "other")
    result = await diagnostics.async_get_config_entry_diagnostics(hass, left.entry)
    section = result["stereo"]
    assert section["status"] == "conflict"
    assert section["match_count"] == 2
    assert section["peer_format"] == "unknown"
    assert section["partner_hash"] is None
