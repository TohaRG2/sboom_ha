"""HA media_player entity для SberBoom-колонки."""
from __future__ import annotations

import logging
from datetime import UTC, datetime

from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    RepeatMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from ._entity_base import SboomEntity
from .api import TrackInfo
from .const import REPEAT_TO_CANONICAL
from .coordinator import SboomCoordinator
from .helpers import cover_url, provider_label
from .stereo import stereo_attributes

_LOGGER = logging.getLogger(__name__)

# Команды идут к колонке через единый WS с собственным lock — HA-параллелизм не нужен.
PARALLEL_UPDATES = 0

SUPPORTED = (
    MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
    | MediaPlayerEntityFeature.SEEK
    | MediaPlayerEntityFeature.SHUFFLE_SET
    | MediaPlayerEntityFeature.REPEAT_SET
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    from .stereo_player import async_register_stereo_players

    coordinator: SboomCoordinator = entry.runtime_data
    async_add_entities([SboomMediaPlayer(coordinator, entry)])
    async_register_stereo_players(hass, coordinator, async_add_entities)


class SboomMediaPlayer(SboomEntity, MediaPlayerEntity):
    _attr_name = None  # = device name (через has_entity_name из SboomEntity)
    _attr_device_class = "speaker"  # строка == MediaPlayerDeviceClass.SPEAKER
    _attr_supported_features = SUPPORTED

    def __init__(self, coordinator: SboomCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = self._device_unique_prefix

    @property
    def _media_source(self) -> SboomCoordinator | None:
        return self.coordinator

    @property
    def _media_track(self) -> TrackInfo | None:
        source = self._media_source
        return source.track if source else None

    # ─────────────────── state derivation ───────────────────

    @property
    def state(self) -> MediaPlayerState | None:
        track = self._media_track
        if track is None:
            return MediaPlayerState.IDLE
        return MediaPlayerState.PLAYING if track.playing else MediaPlayerState.PAUSED

    @property
    def volume_level(self) -> float | None:
        st = self.coordinator.state
        if not st or st.volume_percent is None:
            return None
        return st.volume_percent / 100.0

    @property
    def is_volume_muted(self) -> bool | None:
        st = self.coordinator.state
        return st.muted if st else None

    @property
    def media_title(self) -> str | None:
        track = self._media_track
        return track.title if track else None

    @property
    def media_artist(self) -> str | None:
        track = self._media_track
        if not track:
            return None
        return ", ".join(track.artists) or None

    @property
    def media_album_name(self) -> str | None:
        track = self._media_track
        return track.album if track else None

    @property
    def media_content_id(self) -> str | None:
        track = self._media_track
        return track.track_id if track else None

    @property
    def media_channel(self) -> str | None:
        """Радиостанция (штатное поле HA для радио/ТВ-каналов)."""
        track = self._media_track
        return track.station_name if track else None

    @property
    def media_content_type(self) -> str | None:
        # Без этого HA в more-info не выводит media_artist и фолбэкает на app_name.
        return MediaType.MUSIC if self._media_track else None

    @property
    def media_duration(self) -> int | None:
        track = self._media_track
        return track.duration_sec if track else None

    @property
    def media_position(self) -> int | None:
        track = self._media_track
        return track.position_sec if track else None

    @property
    def media_position_updated_at(self) -> datetime | None:
        """Когда позиция была зафиксирована (UTC). HA сам инкрементит её со временем.

        Берём момент получения данных на стороне HA, а не timestamp часов
        колонки: рассинхрон часов ломал бы позицию во frontend.
        """
        track = self._media_track
        if not track:
            return None
        if track.received_ts is not None:
            return datetime.fromtimestamp(track.received_ts, tz=UTC)
        if track.position_ts_ms is not None:  # fallback для старых данных
            return datetime.fromtimestamp(track.position_ts_ms / 1000, tz=UTC)
        return None

    @property
    def app_name(self) -> str | None:
        track = self._media_track
        return provider_label(track.provider) if track else None

    @property
    def shuffle(self) -> bool | None:
        track = self._media_track
        return track.shuffle if track else None

    @property
    def repeat(self) -> RepeatMode | None:
        track = self._media_track
        if not track or not track.repeat:
            return None
        # Канон REPEAT_TO_CANONICAL совпадает со значениями RepeatMode.
        canon = REPEAT_TO_CANONICAL.get(track.repeat.lower(), "off")
        return RepeatMode(canon)

    @property
    def media_image_url(self) -> str | None:
        source = self._media_source
        if not source or not source.track:
            return None
        # Каталог Zvuk → CDN по release_id; BT/радио → найденная по title+artist.
        return cover_url(source.track) or source.current_cover()

    @property
    def media_image_remotely_accessible(self) -> bool:
        """Cover URLs are public CDN — let HA hand them to clients directly."""
        return True

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Контекст трека и общая read-only топология стереопары."""
        attrs: dict[str, object] = stereo_attributes(self.coordinator)
        t = self._media_track
        if t is None:
            return attrs
        for key, value in (
            ("playlist", t.playlist_title),
            ("playlist_type", t.playlist_type),
            ("media_source", t.media_source),
            ("provider", t.provider),
        ):
            if value:
                attrs[key] = value
        for key, value in (
            ("playlist_liked", t.playlist_liked),
            ("child_mode", t.child_mode),
            ("buffering", t.buffering),
        ):
            if value is not None:
                attrs[key] = value
        return attrs

    # ─────────────────── commands ───────────────────
    #
    # Политика подтверждения (optimistic-патч + когда нужен refresh) живёт
    # в едином командном слое coordinator.async_execute (аудит #18) —
    # entity лишь маппит HA-вызовы на action-имена.

    async def async_set_volume_level(self, volume: float) -> None:
        target = max(0, min(100, int(volume * 100)))
        await self._run_command(
            self.coordinator.async_execute("volume", target), action="set volume"
        )

    async def async_volume_up(self) -> None:
        st = self.coordinator.state
        # Optimistic-патч в async_execute гарантирует аккумуляцию повторных
        # нажатий (3 × volume_up = +15, а не +5) в окне поллинга.
        cur = st.volume_percent if st and st.volume_percent is not None else 50
        await self._run_command(
            self.coordinator.async_execute("volume", min(100, cur + 5)),
            action="volume up",
        )

    async def async_volume_down(self) -> None:
        st = self.coordinator.state
        cur = st.volume_percent if st and st.volume_percent is not None else 50
        await self._run_command(
            self.coordinator.async_execute("volume", max(0, cur - 5)),
            action="volume down",
        )

    async def async_media_play(self) -> None:
        await self._run_command(self.coordinator.async_execute("play"), action="play")

    async def async_media_pause(self) -> None:
        await self._run_command(self.coordinator.async_execute("pause"), action="pause")

    async def async_media_next_track(self) -> None:
        await self._run_command(self.coordinator.async_execute("next"), action="next track")

    async def async_media_previous_track(self) -> None:
        await self._run_command(
            self.coordinator.async_execute("prev"), action="previous track"
        )

    async def async_media_seek(self, position: float) -> None:
        await self._run_command(
            self.coordinator.async_execute("seek", int(position)), action="seek"
        )

    async def async_mute_volume(self, mute: bool) -> None:
        await self._run_command(
            self.coordinator.async_execute("mute" if mute else "unmute"),
            action="mute" if mute else "unmute",
        )

    async def async_set_shuffle(self, shuffle: bool) -> None:
        await self._run_command(
            self.coordinator.async_execute("shuffle", shuffle), action="set shuffle"
        )

    async def async_set_repeat(self, repeat: str) -> None:
        await self._run_command(
            self.coordinator.async_execute("repeat", repeat), action="set repeat"
        )
