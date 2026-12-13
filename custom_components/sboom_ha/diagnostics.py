"""Diagnostics для bug reports.

Settings → Devices → SBoom → ⋮ → Download diagnostics → JSON-файл.
Содержит state coordinator + последний trackInfo + entry.data с редактированием
чувствительных полей (pin-токен, host, serial).
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, is_dataclass
from time import monotonic
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntry

from .coordinator import SboomCoordinator
from .stereo import resolve_stereo, stereo_attributes

# Поля entry.data + state, которые надо вырезать перед публикацией:
# - токен — даёт control над колонкой
# - host/serial/device_id — PII (идентификация устройства/сети пользователя)
# - client_id — UUID клиента, может коррелировать запросы
# - latitude/longitude/location_accuracy — точные координаты дома
# - network_ip — адрес в LAN пользователя
# - raw_state_json/raw — сырые payload'ы колонки: содержат все поля выше
#   строкой, куда async_redact_data не заглядывает
TO_REDACT = {
    "pin_access_token",
    "client_id",
    "device_id",
    "device_name",
    "title",  # Includes track text and auto-generated config titles with a host.
    "artists",
    "album",
    "station_name",
    "playlist_title",
    "host",
    "client_host",  # coordinator snapshot — тот же PII, что и host
    "serial",
    "serial_number",
    "latitude",
    "longitude",
    "location_accuracy",
    "network_ip",
    "raw_state_json",
    "raw",
    "stereo_pair_device",
    # Opaque protocol blocks may contain arbitrary text and unknown IDs.
    # Keep only the separately parsed scalar counters/status fields.
    "alarms",
    "timers",
    "reminders",
    "sbercast_devices",
    "selector_groups",
    "soundbar_group",
}


def _safe_dataclass(obj: Any) -> Any:
    """Сериализовать состояние, исключив внутренние метаданные merge."""
    if is_dataclass(obj):
        obj = asdict(obj)
    if isinstance(obj, dict):
        return {
            key: _safe_dataclass(value)
            for key, value in obj.items()
            if key != "stereo_fields_present"
        }
    if isinstance(obj, (list, tuple)):
        return [_safe_dataclass(value) for value in obj]
    return obj


def _coordinator_snapshot(coord: SboomCoordinator) -> dict[str, Any]:
    # last_update_success сознательно НЕ выгружается: контракт
    # DataUpdateCoordinator обойдён (сбои полла глотаются, UpdateFailed не
    # бросается) — поле всегда True и дезинформировало bug-report'ы.
    # Честная доступность — coord.connected.
    return {
        "connected": coord.connected,
        "update_interval_sec": (
            coord.update_interval.total_seconds() if coord.update_interval else None
        ),
        "stopping": coord.stopping,
        "lyrics_cache_size": len(coord.lyrics.by_track),
        "lyrics_inflight_count": coord.lyrics.inflight_count,
        "client_host": coord.client.host,
        "client_port": coord.client.port,
    }


def _stereo_diagnostics(coord: SboomCoordinator) -> dict[str, Any]:
    """Allowlisted topology with stable pseudonyms across both exports."""
    info = resolve_stereo(coord)
    device = coord.device_state

    def fingerprint(value: str | None) -> str | None:
        return hashlib.sha256(value.encode()).hexdigest()[:24] if value else None

    now = monotonic()

    def age(updated: float | None) -> int | None:
        return max(0, int(now - updated)) if updated is not None else None

    channel = str(info.channel or "").lower()
    mode = device.multiroom_mode if device else None
    attrs = stereo_attributes(coord)
    playing = getattr(coord.track, "playing", None)
    if not getattr(coord.track, "playing_known", True):
        playing = None
    buffering = getattr(coord.track, "buffering", None)
    attempt = getattr(coord, "last_stereo_attempt", None)
    return {
        "status": info.status,
        "device_hash": fingerprint(info.device_id),
        "partner_hash": fingerprint(info.partner_device_id) if info.pair_key else None,
        "peer_format": info.peer_format,
        "match_count": info.match_count,
        "channel": channel if channel in {"left", "right"} else None,
        "mode": mode
        if isinstance(mode, str) and mode in {"NONE", "STEREO_PAIR", "MASTER", "SLAVE", "MULTIROOM"}
        else None,
        "active": attrs["stereo_pair_active"],
        "connected": coord.connected,
        "partner_connected": info.partner.connected if info.partner else None,
        "track_present": coord.track is not None,
        "playing": playing if isinstance(playing, bool) else None,
        "buffering": buffering if isinstance(buffering, bool) else None,
        "stereo_age_sec": age(getattr(coord, "stereo_updated_at", None)),
        "playback_age_sec": age(getattr(coord, "playback_updated_at", None)),
        "playback_blocked": attrs["stereo_playback_blocked"],
        "block_code": attrs["stereo_playback_block_code"],
        "last_attempt": attempt
        if attempt in ("guarded", "accepted", "rejected", "timeout")
        else None,
    }


def _build_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    coord: SboomCoordinator | None = getattr(entry, "runtime_data", None)

    payload: dict[str, Any] = {
        "entry": async_redact_data(
            {
                "version": entry.version,
                "minor_version": getattr(entry, "minor_version", None),
                "data": dict(entry.data),
                "options": dict(entry.options),
                "title": entry.title,
            },
            TO_REDACT,
        ),
        "coordinator": (
            async_redact_data(_coordinator_snapshot(coord), TO_REDACT) if coord else None
        ),
        "stereo": _stereo_diagnostics(coord) if coord else None,
        "track": async_redact_data(_safe_dataclass(coord.track), TO_REDACT) if coord else None,
        "state": (async_redact_data(_safe_dataclass(coord.state), TO_REDACT) if coord else None),
    }
    return payload


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Diagnostics для конкретной интеграции (Settings → Integrations → SBoom)."""
    return _build_diagnostics(hass, entry)


async def async_get_device_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry, device: DeviceEntry
) -> dict[str, Any]:
    """Diagnostics для конкретного устройства (Settings → Devices → SBoom)."""
    return _build_diagnostics(hass, entry)
