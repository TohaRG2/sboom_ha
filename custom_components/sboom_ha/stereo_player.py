"""Optional beta controller for an existing, mutually reported native stereo pair.

This entity never creates a pair or a transport. Commands target one member via
its existing coordinator; the shared playback guard remains authoritative.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from contextlib import ExitStack
from dataclasses import dataclass
from time import monotonic
from typing import Any

from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import validate_before_send
from .coordinator import SboomCoordinator
from .media_player import SboomMediaPlayer
from .stereo import (
    StereoPlaybackError,
    _playback_stale,
    control_track_id,
    pair_digest,
    pair_route_error,
    pair_start_error,
    pair_track_finished,
    replaceable_track_id,
    resolve_stereo,
    stereo_attributes,
    verify_selection,
)

_TRACK_CONFIRM_TIMEOUT = 8.0
_DATA_KEY = "sboom_ha_stereo_players"
PAIR_DOMAIN = "sber_stereo_pair"


def pair_identifiers(device: Any) -> list[str]:
    """Only these identifiers allow a device to act as a logical pair."""
    return [uid for domain, uid in getattr(device, "identifiers", ()) if domain == PAIR_DOMAIN]


def device_entry_ids(device: Any) -> set[str]:
    """Prefer the per-entry registry API while supporting older merged devices."""
    if entry_id := getattr(device, "config_entry_id", None):
        return {entry_id}
    return set(getattr(device, "config_entries", ()))


def _role(coord: SboomCoordinator) -> str:
    return str(getattr(coord.device_state, "multiroom_mode", "")).upper()


def _active(coord: SboomCoordinator) -> bool:
    return bool(coord.track and (coord.track.playing or coord.track.buffering))


def metadata_source(
    members: list[SboomCoordinator], *, now: float
) -> SboomCoordinator | None:
    """Choose one fresh report, without combining metadata from different tracks."""
    fresh = [
        coord for coord in members
        if coord.connected and coord.track and not _playback_stale(coord, now)
    ]
    if len(fresh) == 2:
        for master, slave in (fresh, fresh[::-1]):
            if pair_track_finished(master, slave):
                return master
    playing = [coord for coord in fresh if _active(coord)]
    if len({c.track.track_id for c in playing if c.track.track_id}) > 1:
        return None
    return max(playing or fresh, key=lambda c: _role(c) == "MASTER", default=None)


@dataclass(frozen=True)
class StereoTarget:
    """A snapshot of two physical entries. The coordinator revalidates it under lock."""

    key: tuple[str, str]
    members: list[SboomCoordinator]

    @property
    def pair_id(self) -> str:
        return pair_digest(self.key)

    @property
    def source(self) -> SboomCoordinator | None:
        return metadata_source(self.members, now=monotonic())

    @property
    def route(self) -> SboomCoordinator:
        # Either R2 can become MASTER from NONE/NONE. Ties use stable serial order.
        return max(self.members, key=lambda c: (
            _role(c) == "MASTER", _role(c) != "SLAVE", _active(c),
        ))

    def command_route(self) -> SboomCoordinator:
        route = self.route
        partner = next(c for c in self.members if c is not route)
        if error := pair_route_error(route, partner):
            route.last_stereo_attempt = "guarded"
            raise error
        if not all(c.connected for c in self.members):
            raise StereoPlaybackError("stereo_partner_offline", "Одна из колонок недоступна.", {})
        return route

    def describe(self) -> dict[str, Any]:
        error = pair_start_error(self.route)
        return {
            "pair_id": self.pair_id,
            "name": "Стереопара",
            "members": [
                {"entry_id": c.entry.entry_id, "channel": resolve_stereo(c).channel}
                for c in self.members
            ],
            "can_start": error is None,
            "block_code": error.code if error else None,
            "block_reason": error.reason if error else None,
        }

    def attributes(self) -> dict[str, Any]:
        info = self.describe()
        return {
            **stereo_attributes(self.route),
            "stereo_pair_channel": None,
            "stereo_pair_device": None,
            "stereo_partner_entry_id": None,
            "stereo_partner_entity_id": None,
            "members": info["members"],
            "stereo_playback_blocked": not info["can_start"],
            "stereo_playback_block_code": info["block_code"],
            "stereo_playback_block_reason": info["block_reason"],
        }

    def control_state(self) -> dict[str, Any]:
        return {
            "replace_track_id": replaceable_track_id(self.route, self.pair_id),
            "control_track_id": control_track_id(self.route, self.pair_id),
            "shared_volume": True,
            "can_skip_paused": True,
        }

    @property
    def volume_percent(self) -> int | None:
        # A follower's last poll can lag one interval behind the master.
        route = self.route
        return getattr(route.state, "volume_percent", None) if route.connected else None

    async def async_play_catalog(
        self, deeplink: str, replace_track_id: str | None, release_id: str | None = None,
    ) -> bool:
        """For a specific track, wait for both R2s instead of trusting a DEEPLINK ACK."""
        match = re.fullmatch(r"staros://music\?tid=([0-9]+)&pt=track", deeplink)
        route = self.command_route()
        if not match:
            return await route.async_play_deeplink(
                deeplink, pair_id=self.pair_id, replace_track_id=replace_track_id,
            )
        track_id = match[1]
        if release_id:
            deeplink = f"staros://music?pid={release_id}&pt=release&tid={track_id}"
        updated = asyncio.Event()
        expected = resolve_stereo(route)
        with ExitStack() as listeners:
            for member in self.members:
                listeners.callback(member.async_add_listener(updated.set))
            started = monotonic()
            accepted = await route.async_play_deeplink(
                deeplink, pair_id=self.pair_id, replace_track_id=replace_track_id,
            )
            if not accepted:
                return False
            try:
                async with asyncio.timeout(_TRACK_CONFIRM_TIMEOUT):
                    while True:
                        updated.clear()
                        verify_selection(route, expected)
                        if control_track_id(route, self.pair_id) == track_id and all(
                            c.track.playing and (c.playback_updated_at or 0) > started
                            and (not release_id or c.track.playlist_id == release_id)
                            for c in self.members
                        ):
                            return True
                        await updated.wait()
            except TimeoutError:
                raise StereoPlaybackError(
                    "stereo_play_unconfirmed",
                    "Команда принята, но обе колонки не подтвердили выбранный трек. "
                    "Проверьте воспроизведение или выберите трек в альбоме.",
                    {},
                ) from None

    async def set_channel_volume(self, channel: str, value: int) -> None:
        if channel not in ("left", "right") or type(value) is not int or not 0 <= value <= 100:
            raise ValueError("Укажите канал и громкость от 0 до 100.")
        members = [c for c in self.members if resolve_stereo(c).channel == channel]
        if len(members) != 1:
            raise ValueError("Канал стереопары недоступен.")
        member = members[0]
        expected = resolve_stereo(member)

        def check() -> None:
            current = verify_selection(member, expected)
            if (not member.connected or current.channel != channel or current.status != "confirmed"
                    or current.pair_key != self.key):
                raise StereoPlaybackError("stereo_pair_conflict", "Канал пары изменился.", {})

        check()
        with validate_before_send(check):
            await member.async_execute("volume", value)


def stereo_registry(hass: HomeAssistant) -> StereoPlayerRegistry:
    return hass.data.setdefault(_DATA_KEY, StereoPlayerRegistry())


class SboomStereoPlayer(SboomMediaPlayer):
    """Optional controller for a confirmed pair using its existing connections."""

    _attr_name = None
    _attr_entity_registry_enabled_default = False
    _attr_icon = "mdi:speaker-multiple"
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.VOLUME_SET | MediaPlayerEntityFeature.NEXT_TRACK
        | MediaPlayerEntityFeature.PREVIOUS_TRACK
        | MediaPlayerEntityFeature.SEEK | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.SHUFFLE_SET | MediaPlayerEntityFeature.REPEAT_SET
        | MediaPlayerEntityFeature.VOLUME_STEP
    )

    def __init__(self, registry: StereoPlayerRegistry, key: tuple[str, str], owner: str) -> None:
        self._registry = registry
        self._stereo_pair_key = key
        self._owner_entry_id = owner
        self._attached = False
        coordinator = registry.coordinators[owner]
        super().__init__(coordinator, coordinator.entry)
        self._pair_id = pair_digest(key)
        self._attr_unique_id = f"sboom_ha_stereo_{self._pair_id}"
        self._attr_device_info = DeviceInfo(
            identifiers={(PAIR_DOMAIN, self._pair_id)},
            name="Стереопара SberBoom", manufacturer="SberDevices", model="SberBoom",
        )

    @property
    def _target(self) -> StereoTarget | None:
        return self._registry.resolve_target(self._pair_id)

    @property
    def _media_source(self) -> SboomCoordinator | None:
        return target.source if (target := self._target) else None

    @property
    def volume_level(self) -> float | None:
        target = self._target
        level = target.volume_percent if target else None
        return level / 100 if level is not None else None

    @property
    def is_volume_muted(self) -> bool | None:
        return getattr(target.route.state, "muted", None) if (target := self._target) else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        target = self._target
        if not target:
            return {"pair_id": self._pair_id, "stereo_pair_status": "unavailable"}
        return {**super().extra_state_attributes, **target.attributes(), "pair_id": self._pair_id}

    @property
    def available(self) -> bool:
        target = self._target
        return bool(target and all(c.connected for c in target.members))

    async def async_added_to_hass(self) -> None:
        # The registry already listens to both members, including before opt-in.
        self._attached = True
        self.async_on_remove(self._detach)

    @callback
    def _detach(self) -> None:
        self._attached = False

    async def _run_command(self, coro: Awaitable[None], *, action: str) -> None:
        # Inherited controls would otherwise address the HA registry owner.
        if hasattr(coro, "close"):
            coro.close()
        raise HomeAssistantError("Выберите отдельную колонку для этой команды.")

    async def _pair_command(self, action: str, *args: int | str) -> None:
        if not (target := self._target):
            raise HomeAssistantError("Стереопара недоступна. Проверьте состав пары.")
        route = target.command_route()
        await super()._run_command(route.async_execute(action, *args, pair_id=self._pair_id), action=action)

    async def async_set_volume_level(self, volume: float) -> None:
        await self._pair_command("volume", max(0, min(100, round(volume * 100))))

    async def _step_volume(self, delta: float) -> None:
        if (level := self.volume_level) is None:
            raise HomeAssistantError("Дождитесь обновления громкости стереопары.")
        await self.async_set_volume_level(level + delta)

    async def async_volume_up(self) -> None:
        await self._step_volume(0.05)

    async def async_volume_down(self) -> None:
        await self._step_volume(-0.05)

    async def async_mute_volume(self, mute: bool) -> None:
        await self._pair_command("mute" if mute else "unmute")

    async def async_media_seek(self, position: float) -> None:
        await self._pair_command("seek", max(0, int(position)))

    async def async_set_shuffle(self, shuffle: bool) -> None:
        await self._pair_command("shuffle", shuffle)

    async def async_set_repeat(self, repeat: str) -> None:
        await self._pair_command("repeat", repeat)

    async def async_media_next_track(self) -> None:
        await self._pair_command("next")

    async def async_media_previous_track(self) -> None:
        await self._pair_command("previous")

    async def async_media_play(self) -> None:
        await self._pair_command("play")

    async def async_media_pause(self) -> None:
        await self._pair_command("pause")


class StereoPlayerRegistry:
    """Discover pairs from existing coordinators and own their listeners."""

    def __init__(self) -> None:
        self.coordinators: dict[str, SboomCoordinator] = {}
        self._add_entities: dict[str, AddEntitiesCallback] = {}
        self._unsubscribers: dict[str, Callable[[], None]] = {}
        self._entities: dict[tuple[str, str], SboomStereoPlayer] = {}
        self._topology: tuple = ()
        self._watchers: set[Callable[[], None]] = set()

    def watch(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._watchers.add(listener)
        return lambda: self._watchers.discard(listener)

    def targets(self) -> list[StereoTarget]:
        groups: dict[tuple[str, str], list[SboomCoordinator]] = {}
        for coord in self.coordinators.values():
            info = resolve_stereo(coord)
            if info.status == "confirmed" and info.pair_key:
                groups.setdefault(info.pair_key, []).append(coord)
        return [
            StereoTarget(key, sorted(coords, key=lambda c: resolve_stereo(c).device_id))
            for key, coords in groups.items() if len(coords) == 2
        ]

    def resolve_target(self, pair_id: str) -> StereoTarget | None:
        matches = [target for target in self.targets() if target.pair_id == pair_id]
        return matches[0] if len(matches) == 1 else None

    @callback
    def attach(self, coordinator: SboomCoordinator, add_entities: AddEntitiesCallback) -> None:
        entry_id = coordinator.entry.entry_id
        if entry_id in self.coordinators:
            self.detach(entry_id)
        self.coordinators[entry_id] = coordinator
        self._add_entities[entry_id] = add_entities
        self._unsubscribers[entry_id] = coordinator.async_add_listener(self.refresh)
        coordinator.entry.async_on_unload(lambda: self.detach(entry_id, coordinator))
        self.refresh()

    @callback
    def refresh(self) -> None:
        targets = self.targets()
        topology = (
            tuple(self.coordinators),
            tuple((t.key, tuple((c.entry.entry_id, resolve_stereo(c).channel) for c in t.members))
                  for t in targets),
        )
        if self._topology != topology:
            self._topology = topology
            for watcher in tuple(self._watchers):
                watcher()
        for target in targets:
            if target.key in self._entities:
                continue
            owner = target.members[0].entry.entry_id
            entity = SboomStereoPlayer(self, target.key, owner)
            self._entities[target.key] = entity
            self._add_entities[owner]([entity])
        for entity in self._entities.values():
            if entity._attached:
                entity.async_write_ha_state()

    @callback
    def detach(self, entry_id: str, expected: SboomCoordinator | None = None) -> None:
        if expected is not None and self.coordinators.get(entry_id) is not expected:
            return
        if unsubscribe := self._unsubscribers.pop(entry_id, None):
            unsubscribe()
        self.coordinators.pop(entry_id, None)
        self._add_entities.pop(entry_id, None)
        for key, entity in tuple(self._entities.items()):
            if entity._owner_entry_id == entry_id:
                self._entities.pop(key)
        self.refresh()


@callback
def async_register_stereo_players(
    hass: HomeAssistant,
    coordinator: SboomCoordinator,
    add_entities: AddEntitiesCallback,
) -> None:
    """Attach one entry's existing coordinator to shared pair discovery."""
    stereo_registry(hass).attach(coordinator, add_entities)
