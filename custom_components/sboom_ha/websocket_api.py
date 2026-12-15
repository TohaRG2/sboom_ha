"""WebSocket API для встроенной панели sboom_ha.

Мост frontend ↔ backend: панель зовёт эти команды через
``hass.callWS({type: "sboom/..."})`` и получает результат из
``connection.send_result``. По образцу референс-панели ha-sberhome
(custom_components/sberhome/websocket_api), но всё в одном модуле —
у sboom_ha команд немного.

Команды (type):
- ``sboom/state``      — текущий now-playing + громкость + состояние из coordinator.
- ``sboom/search``     — {query} → ZvukClient.search (каталог Sber Звук).
- ``sboom/play``       — {deeplink | url | id + kind/pt} → собрать staros-deeplink
                          и проиграть его на колонке через play_deeplink.
- ``sboom/track_meta`` — {ids} → ZvukClient.get_tracks (обогащение метаданными).
- ``sboom/command``    — {action, value} → media/volume-команды колонки.

Доступ к координатору — через ``entry.runtime_data`` (IQS bronze runtime-data,
как в services.py). ZvukClient — один инстанс, кешируется в hass.data.
"""
from __future__ import annotations

import logging
import re
from collections import Counter
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from ._deeplink import play_deeplink, send_server_action
from ._ha_helpers import get_zvuk_client, iter_coordinators
from .const import DOMAIN
from .coordinator import COMMAND_SPECS, PlaybackRejectedError, SboomCoordinator
from .helpers import cover_url, sber_device_id
from .play_history import async_get_play_history, async_record_play
from .stereo import TRACK_COMMANDS, StereoPlaybackError, control_track_id, stereo_attributes
from .stereo_player import StereoTarget, stereo_registry
from .zvuk_client import ZvukClient

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from ._models import SpeakerState, TrackInfo

_LOGGER = logging.getLogger(__name__)

# Свободный deeplink из фронтенда уходит на колонку как есть — принимаем
# только staros://-схему с безопасным набором символов (без пробелов/кавычек:
# инъекция параметров и разрыв payload'а невозможны). Аудит #41.
_DEEPLINK_RE = re.compile(r"^staros://[\w.~%/?&=:-]+$")


def _is_valid_deeplink(deeplink: str) -> bool:
    """True, если строка — безопасный staros:// deeplink."""
    return bool(_DEEPLINK_RE.match(deeplink))


# ─────────────────────────── доступ к состоянию ───────────────────────────


def _get_coordinator(
    hass: HomeAssistant, entry_id: str | None = None
) -> SboomCoordinator | None:
    """Координатор выбранной колонки (по entry_id) или первой доступной.

    Колонок может быть несколько — панель адресует команды по entry_id.
    """
    for entry, coordinator in iter_coordinators(hass):
        if entry_id is None or entry.entry_id == entry_id:
            return coordinator
    return None


# ─────────────────────────── сериализация ─────────────────────────────────


def _serialize_track(
    track: TrackInfo | None, fallback_cover: str | None = None
) -> dict[str, Any] | None:
    """TrackInfo → JSON-safe dict для панели (плоский now-playing).

    fallback_cover — обложка, найденная по title+artist (BT/радио, у которых
    нет каталожного id) — тот же фолбэк, что в media_player и camera.
    """
    if track is None:
        return None
    return {
        "title": track.title,
        "artists": list(track.artists),
        "album": track.album,
        "track_id": track.track_id,
        "release_id": track.release_id,
        "artist_ids": list(track.artist_ids),
        "playlist_title": track.playlist_title,
        "playlist_type": track.playlist_type,
        "playlist_id": track.playlist_id,
        "media_source": track.media_source,
        "station_name": track.station_name,
        "provider": track.provider,
        "duration_sec": track.duration_sec,
        "position_sec": track.position_sec,
        # снимок позиции + метка времени (unix ms) — панель крутит прогресс
        # локально от этой точки, как media_player.media_position_updated_at.
        "position_ts_ms": track.position_ts_ms,
        # Часы HA в момент получения снимка: часы колонки (position_ts_ms)
        # могут расходиться с реальностью — фронтенд предпочитает эту метку.
        "received_ts_ms": (
            int(track.received_ts * 1000) if track.received_ts else None
        ),
        "playing": track.playing,
        "shuffle": track.shuffle,
        "repeat": track.repeat,
        "explicit": track.explicit,
        "liked": track.liked,
        "has_lyrics": track.has_lyrics,
        "playback_speed": track.playback_speed,
        "cover_url": cover_url(track) or fallback_cover,
    }


def _serialize_state(state: SpeakerState | None) -> dict[str, Any] | None:
    """SpeakerState → JSON-safe dict (без сырого raw_state_json)."""
    if state is None:
        return None
    return {
        "volume_percent": state.volume_percent,
        "muted": state.muted,
    }


# ─────────────────────────── команды ──────────────────────────────────────


def _resolve_target(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any],
) -> SboomCoordinator | StereoTarget | None:
    """Keep legacy automatic selection only for requests without an explicit pair."""
    if "pair_id" in msg:
        uid = msg["pair_id"]
        if "entry_id" in msg or not isinstance(uid, str) or not uid.strip():
            connection.send_error(msg["id"], "invalid_args", "Укажите одну цель воспроизведения.")
            return None
        target = stereo_registry(hass).resolve_target(uid)
        if not target:
            connection.send_error(msg["id"], "stereo_pair_unavailable", "Стереопара недоступна.")
        return target
    coordinator = _get_coordinator(hass, msg.get("entry_id"))
    if coordinator is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
    return coordinator


def _read_source(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any],
) -> SboomCoordinator | None:
    target = _resolve_target(hass, connection, msg)
    if not isinstance(target, StereoTarget):
        return target
    source = target.source
    if not source:
        connection.send_error(msg["id"], "stereo_source_unknown", "Нет актуального трека пары.")
    return source


def _state_payload(
    hass: HomeAssistant, coordinator: SboomCoordinator | StereoTarget
) -> dict[str, Any]:
    """JSON-safe снимок состояния колонки для панели (state + now-playing)."""
    if isinstance(coordinator, StereoTarget):
        source = coordinator.source
        return {
            "pair_id": coordinator.pair_id,
            "connected": all(c.connected for c in coordinator.members),
            "version": hass.data.get(f"{DOMAIN}_version"),
            "state": _serialize_state(coordinator.route.state) if coordinator.route.connected else None,
            "track": _serialize_track(source.track, source.current_cover()) if source else None,
            "stereo": {
                **coordinator.attributes(),
                **coordinator.control_state(),
                "source_entry_id": source.entry.entry_id if source else None,
            },
        }
    return {
        "connected": coordinator.connected,
        "version": hass.data.get(f"{DOMAIN}_version"),
        "state": _serialize_state(coordinator.state),
        "track": _serialize_track(coordinator.track, coordinator.current_cover()),
        "stereo": stereo_attributes(coordinator),
    }


def _speaker_display_name(hass: HomeAssistant, entry: ConfigEntry) -> str:
    """Видимое имя медиаплеера HA с резервом на устройство и запись."""
    names = []
    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if not entity.entity_id.startswith("media_player.") or str(
            getattr(entity, "unique_id", "")
        ).startswith("sboom_ha_stereo_"):
            continue
        state = hass.states.get(entity.entity_id)
        if state is not None:
            names.append(state.attributes.get("friendly_name"))
        names.append(entity.name)
        break
    serial = sber_device_id(entry)
    if serial:
        device_registry = dr.async_get(hass)
        for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
            if (DOMAIN, serial) in device.identifiers:
                names.append(device.name_by_user)
                break
    names.append(entry.title)
    return next(
        (name.strip() for name in names if isinstance(name, str) and name.strip()),
        "SberBoom",
    )


@websocket_api.websocket_command({vol.Required("type"): "sboom/devices"})
@callback
def ws_devices(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Список колонок с именами HA и известной топологией стереопары."""
    devices = []
    for entry, coordinator in iter_coordinators(hass):
        device = {
            "entry_id": entry.entry_id,
            "name": _speaker_display_name(hass, entry),
            "serial": sber_device_id(entry),
        }
        stereo = stereo_attributes(coordinator)
        if stereo["stereo_pair_status"] != "unpaired":
            device["stereo"] = stereo
        devices.append(device)
    name_counts = Counter(device["name"] for device in devices)
    used_names = {
        device["name"] for device in devices if name_counts[device["name"]] == 1
    }
    for device in sorted(devices, key=lambda item: item["entry_id"]):
        if name_counts[device["name"]] == 1:
            continue
        identifier = device["serial"] or device["entry_id"]
        preferred_name = f'{device["name"]} ({identifier[-6:]})'
        name = preferred_name
        index = 2
        while name in used_names:
            name = f"{preferred_name} {index}"
            index += 1
        device["name"] = name
        used_names.add(name)
    pairs = [target.describe() for target in stereo_registry(hass).targets()]
    if len(pairs) > 1:
        for pair in pairs:
            pair["name"] += f' ({pair["pair_id"][-6:]})'
    connection.send_result(msg["id"], {"devices": devices, "pairs": pairs})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sboom/state",
        vol.Optional("pair_id"): str,
        vol.Optional("entry_id"): vol.Any(str, None),
    }
)
@callback
def ws_state(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Текущее состояние колонки: now-playing + громкость (разовый запрос)."""
    coordinator = _resolve_target(hass, connection, msg)
    if coordinator is None:
        return
    connection.send_result(msg["id"], _state_payload(hass, coordinator))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sboom/subscribe",
        vol.Optional("pair_id"): str,
        vol.Optional("entry_id"): vol.Any(str, None),
    }
)
@callback
def ws_subscribe(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Follow both members until the selected topology changes or a connection stops."""
    target = _resolve_target(hass, connection, msg)
    if target is None:
        return
    registry = stereo_registry(hass)
    ended = False

    @callback
    def _emit(payload: dict[str, Any]) -> None:
        connection.send_message(websocket_api.event_message(msg["id"], payload))

    @callback
    def _changed() -> None:
        nonlocal ended
        if not ended:
            ended = True
            change = {"topology_changed": True}
            if not isinstance(target, StereoTarget):
                # Older physical-only clients reconnect on terminated.
                change["terminated"] = True
            _emit(change)

    @callback
    def _forward() -> None:
        if ended:
            return
        if isinstance(target, StereoTarget) and registry.resolve_target(target.pair_id) != target:
            _changed()
            return
        _emit(_state_payload(hass, target))

    @callback
    def _on_stop() -> None:
        nonlocal ended
        if not ended:
            ended = True
            _emit({"terminated": True})

    removers = [registry.watch(_changed)]
    for _, peer in iter_coordinators(hass):
        selected = peer in target.members if isinstance(target, StereoTarget) else peer is target
        removers.append(peer.async_add_listener(_forward))
        removers.append(peer.async_add_stop_listener(_on_stop if selected else _forward))

    @callback
    def _unsubscribe() -> None:
        nonlocal ended
        ended = True
        for remove in removers:
            remove()
        removers.clear()

    connection.subscriptions[msg["id"]] = _unsubscribe
    connection.send_result(msg["id"])
    _forward()  # начальное состояние


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sboom/search",
        vol.Required("query"): str,
        vol.Optional("limit"): vol.All(int, vol.Range(min=1, max=100)),
    }
)
@websocket_api.async_response
async def ws_search(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Поиск по каталогу Sber Звук.

    Возвращает категоризированный результат: {best, artists, releases,
    tracks, playlists}. Каждый элемент — {id, type, title, subtitle,
    cover_url, pt, explicit, duration}.
    """
    zvuk = get_zvuk_client(hass)
    query: str = msg["query"]
    limit: int = msg.get("limit", 8)
    try:
        results = await zvuk.search(query, limit=limit)
    except Exception as exc:
        _LOGGER.debug("sboom/search failed for %r: %s", query, exc)
        connection.send_error(msg["id"], "zvuk_error", str(exc))
        return
    connection.send_result(msg["id"], results)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sboom/artist",
        # content_id, НЕ "id": ключ "id" зарезервирован WS-протоколом HA.
        vol.Required("content_id"): str,
    }
)
@websocket_api.async_response
async def ws_artist(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Детали артиста (drill-down): релизы + топ-треки из каталога Звука."""
    zvuk = get_zvuk_client(hass)
    try:
        artist = await zvuk.get_artist(msg["content_id"])
    except Exception as exc:
        _LOGGER.debug("sboom/artist failed for %s: %s", msg["content_id"], exc)
        connection.send_error(msg["id"], "zvuk_error", str(exc))
        return
    if artist is None:
        connection.send_error(msg["id"], "not_found", "Artist not found")
        return
    connection.send_result(msg["id"], artist)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sboom/release",
        # content_id, НЕ "id": ключ "id" зарезервирован WS-протоколом HA.
        vol.Required("content_id"): str,
    }
)
@websocket_api.async_response
async def ws_release(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Детали релиза (drill-down): шапка + треклист из каталога Звука."""
    zvuk = get_zvuk_client(hass)
    try:
        release = await zvuk.get_release(msg["content_id"])
    except Exception as exc:
        _LOGGER.debug("sboom/release failed for %s: %s", msg["content_id"], exc)
        connection.send_error(msg["id"], "zvuk_error", str(exc))
        return
    if release is None:
        connection.send_error(msg["id"], "not_found", "Release not found")
        return
    connection.send_result(msg["id"], release)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sboom/play",
        vol.Optional("replace_track_id"): str,
        vol.Optional("release_id"): str,
        vol.Exclusive("deeplink", "target"): str,
        vol.Exclusive("url", "target"): str,
        # content_id — НЕ "id": ключ "id" зарезервирован WS-протоколом HA
        # (номер сообщения, int) и вызывает конфликт схемы.
        vol.Exclusive("content_id", "target"): str,
        # kind / pt — синонимы (pt = playlist type в терминах Звука).
        vol.Optional("kind"): str,
        vol.Optional("pt"): str,
        vol.Optional("history_item"): {
            vol.Optional("title"): vol.All(str, vol.Length(max=512)),
            vol.Optional("subtitle"): vol.All(str, vol.Length(max=512)),
            vol.Optional("cover_url"): vol.All(str, vol.Length(max=2048)),
        },
        vol.Optional("pair_id"): str,
        vol.Optional("entry_id"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_play(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Проиграть контент на колонке по deeplink / zvuk-URL / (id + kind|pt)."""
    target = _resolve_target(hass, connection, msg)
    if target is None:
        return

    deeplink: str | None = msg.get("deeplink")
    if "replace_track_id" in msg and (not isinstance(target, StereoTarget) or not msg["replace_track_id"]):
        connection.send_error(msg["id"], "invalid_args", "Замена доступна только для стереопары.")
        return
    if deeplink is not None and not _is_valid_deeplink(deeplink):
        connection.send_error(
            msg["id"], "invalid_args", "invalid deeplink"
        )
        return
    if deeplink is None and (url := msg.get("url")):
        # Разбор/валидация zvuk-URL — единый источник в ZvukClient (хост
        # zvuk.com, известный kind, числовой id).
        parsed = ZvukClient.parse_zvuk_url(url)
        if parsed is None:
            connection.send_error(
                msg["id"], "invalid_args", f"Unrecognized url: {url}"
            )
            return
        deeplink = ZvukClient.build_deeplink(*parsed)
    if deeplink is None and (item_id := msg.get("content_id")):
        pt = msg.get("pt") or msg.get("kind")
        if not pt:
            connection.send_error(
                msg["id"], "invalid_args", "id requires kind or pt"
            )
            return
        deeplink = ZvukClient.deeplink_for(pt, item_id)
        if deeplink is None:
            connection.send_error(
                msg["id"], "invalid_args", f"invalid pt/id: {pt}/{item_id}"
            )
            return
    if deeplink is None:
        connection.send_error(
            msg["id"], "invalid_args", "one of deeplink/url/id is required"
        )
        return

    release_id = msg.get("release_id")
    if release_id is not None and not (
        isinstance(target, StereoTarget) and "content_id" in msg
        and (msg.get("pt") or msg.get("kind")) == "track" and re.fullmatch("[0-9]+", release_id)
    ):
        connection.send_error(msg["id"], "invalid_args", "Укажите альбом для трека стереопары.")
        return

    try:
        if isinstance(target, StereoTarget) and "deeplink" not in msg:
            response = await target.async_play_catalog(deeplink, msg.get("replace_track_id"), release_id)
        elif isinstance(target, StereoTarget):
            response = await target.command_route().async_play_deeplink(
                deeplink, pair_id=target.pair_id, replace_track_id=msg.get("replace_track_id"),
            )
        else:
            response = await target.async_play_deeplink(deeplink)
    except TimeoutError:
        connection.send_error(msg["id"], "command_timeout", "Колонка не ответила вовремя.")
        return
    except StereoPlaybackError as exc:
        connection.send_error(msg["id"], exc.code, str(exc))
        return
    except PlaybackRejectedError as exc:
        connection.send_error(msg["id"], "command_rejected", str(exc))
        return
    except Exception as exc:
        _LOGGER.debug("sboom/play failed for %r: %s", deeplink, exc)
        connection.send_error(msg["id"], "command_failed", str(exc))
        return
    if not response:
        connection.send_error(msg["id"], "command_rejected", "Колонка отклонила запуск.")
        return
    user_id = getattr(getattr(connection, "user", None), "id", None)
    if user_id:
        try:
            await async_record_play(hass, user_id, deeplink, msg.get("history_item"))
        except Exception as exc:  # a storage error cannot undo accepted playback
            _LOGGER.debug("Unable to save playback history: %s", exc)
    connection.send_result(
        msg["id"], {"success": True, "deeplink": deeplink, "response": response}
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sboom/cover_color",
        vol.Required("url"): str,
    }
)
@websocket_api.async_response
async def ws_cover_color(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Доминирующий цвет обложки (hex) для ambient-glow панели.

    Считается на сервере (CDN Звука без CORS → клиентский canvas невозможен),
    кешируется по URL в ZvukClient.
    """
    zvuk = get_zvuk_client(hass)
    try:
        color = await zvuk.dominant_cover_color(msg["url"])
    except Exception as exc:
        _LOGGER.debug("sboom/cover_color failed: %s", exc)
        connection.send_result(msg["id"], {"color": None})
        return
    connection.send_result(msg["id"], {"color": color})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sboom/track_meta",
        vol.Required("ids"): vol.All([str], vol.Length(min=1)),
    }
)
@websocket_api.async_response
async def ws_track_meta(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Метаданные треков по id из каталога Звука (обложки/исполнители/длит.)."""
    zvuk = get_zvuk_client(hass)
    ids: list[str] = msg["ids"]
    try:
        tracks = await zvuk.get_tracks(ids)
    except Exception as exc:
        _LOGGER.debug("sboom/track_meta failed for %s: %s", ids, exc)
        connection.send_error(msg["id"], "zvuk_error", str(exc))
        return
    connection.send_result(msg["id"], {"tracks": tracks})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sboom/command",
        vol.Optional("channel"): vol.In(("left", "right")),
        vol.Optional("track_id"): str,
        vol.Required("action"): vol.In(sorted(COMMAND_SPECS)),
        vol.Optional("value"): vol.Any(int, float, bool, str),
        vol.Optional("pair_id"): str,
        vol.Optional("entry_id"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_command(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """media/volume-команды колонки (play/pause/volume/seek/shuffle/…).

    Тонкий адаптер над единым командным слоем coordinator.async_execute
    (аудит #18): optimistic-патч и refresh-политика — там, панель получает
    мгновенное обновление через async_update_listeners.
    """
    target = _resolve_target(hass, connection, msg)
    if target is None:
        return

    try:
        if "channel" in msg:
            if not isinstance(target, StereoTarget) or msg["action"] != "volume":
                raise ValueError("Канал используется только для громкости стереопары.")
            await target.set_channel_volume(msg["channel"], msg.get("value"))
        elif isinstance(target, StereoTarget):
            action, value = msg["action"], msg.get("value")
            route = target.command_route()
            if action in TRACK_COMMANDS:
                if "track_id" in msg and msg["track_id"] != control_track_id(route, target.pair_id):
                    raise StereoPlaybackError("stereo_track_changed", "Текущий трек изменился.", {})
                if action == "shuffle" and type(value) is not bool:
                    raise ValueError("Укажите режим перемешивания.")
                if action == "repeat" and value not in ("none", "off", "all", "one"):
                    raise ValueError("Неизвестный режим повтора.")
                if action == "playback_speed" and (type(value) not in (int, float) or not 0.5 <= value <= 2):
                    raise ValueError("Неизвестная скорость воспроизведения.")
                if action == "seek":
                    duration = getattr(route.track, "duration_sec", None)
                    if not duration or type(value) is not int or not 0 <= value <= duration:
                        raise ValueError("Позиция вне трека.")
            elif action not in ("play", "pause", "volume", "mute", "unmute", "find_remote"):
                raise ValueError("Для этой команды выберите отдельную колонку.")
            if action == "volume" and (type(value) is not int or not 0 <= value <= 100):
                raise ValueError("Укажите громкость от 0 до 100.")
            await route.async_execute(action, value, pair_id=target.pair_id)
        else:
            await target.async_execute(msg["action"], msg.get("value"))
    except TimeoutError:
        connection.send_error(msg["id"], "command_timeout", "Колонка не ответила вовремя.")
        return
    except PlaybackRejectedError as exc:
        connection.send_error(msg["id"], "command_rejected", str(exc))
        return
    except StereoPlaybackError as exc:
        connection.send_error(msg["id"], exc.code, str(exc))
        return
    except (ValueError, TypeError) as exc:
        connection.send_error(msg["id"], "invalid_args", str(exc))
        return
    except Exception as exc:
        _LOGGER.debug("sboom/command %s failed: %s", msg["action"], exc)
        connection.send_error(msg["id"], "command_failed", str(exc))
        return
    connection.send_result(msg["id"], {"success": True})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sboom/queue",
        vol.Optional("pair_id"): str,
        vol.Optional("entry_id"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_queue(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Очередь воспроизведения (op17), обогащённая метаданными Звука.

    Колонка отдаёт только track_id — названия/обложки добираем из каталога
    Звука одним batch-запросом. Переключение на трек делается панелью через
    ``sboom/play`` с этим track_id (pt=track).
    """
    coordinator = _read_source(hass, connection, msg)
    if coordinator is None:
        return
    try:
        queue = await coordinator.client.get_queue()
    except Exception as exc:
        _LOGGER.debug("sboom/queue get_queue failed: %s", exc)
        connection.send_error(msg["id"], "command_failed", str(exc))
        return

    ids = [q.track_id for q in queue if getattr(q, "track_id", None)]
    meta_by_id: dict[str, dict[str, Any]] = {}
    if ids:
        try:
            for track in await get_zvuk_client(hass).get_tracks(ids):
                meta_by_id[str(track.get("id"))] = track
        except Exception as exc:  # обогащение best-effort — очередь важнее
            _LOGGER.debug("sboom/queue enrich failed: %s", exc)

    items = []
    for q in queue:
        tid = getattr(q, "track_id", None)
        meta = meta_by_id.get(str(tid), {})
        items.append(
            {
                "track_id": tid,
                "explicit": getattr(q, "explicit", None),
                "title": meta.get("title"),
                "artists": meta.get("artists"),
                "album": meta.get("album"),
                "cover_url": meta.get("cover_url"),
                "duration": meta.get("duration"),
            }
        )
    connection.send_result(msg["id"], {"queue": items})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sboom/bluetooth",
        vol.Optional("action", default="status"): vol.In(
            ("status", "scan", "pair", "connect", "disconnect", "remove")
        ),
        vol.Optional("mac_address"): str,
        vol.Optional("entry_id"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_bluetooth(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Read and control Bluetooth through the selected speaker's existing WS."""
    coordinator = _get_coordinator(hass, msg.get("entry_id"))
    if coordinator is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return
    try:
        result = await coordinator.async_bluetooth(msg.get("action", "status"), msg.get("mac_address"))
    except (ValueError, TypeError) as exc:
        connection.send_error(msg["id"], "invalid_args", str(exc))
        return
    except Exception as exc:
        _LOGGER.debug("Bluetooth command failed: %s", exc)
        connection.send_error(msg["id"], "command_failed", str(exc) or "Bluetooth command failed")
        return
    connection.send_result(msg["id"], result)


def _history_user(connection: websocket_api.ActiveConnection, msg_id: int) -> str | None:
    """History scope comes exclusively from the authenticated HA connection."""
    user_id = getattr(getattr(connection, "user", None), "id", None)
    if not isinstance(user_id, str) or not user_id:
        connection.send_error(msg_id, "unauthorized", "Authenticated user required")
        return None
    return user_id


def _history_scope(hass: HomeAssistant, connection: websocket_api.ActiveConnection,
                   msg: dict[str, Any], user_id: str) -> str | None:
    if msg.get("scope", "launches") == "launches":
        if "pair_id" in msg and _resolve_target(hass, connection, msg) is None:
            return None
        return user_id
    if msg.get("scope") != "played":
        connection.send_error(msg["id"], "invalid_args", "Unknown history scope")
        return None
    coordinator = _read_source(hass, connection, msg)
    if coordinator is None:
        return None
    return f"speaker:{coordinator.entry.entry_id}"


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sboom/history",
        vol.Optional("order", default="recent"): vol.In(("recent", "frequent")),
        vol.Optional("scope", default="launches"): vol.In(("launches", "played")),
        vol.Optional("pair_id"): str,
        vol.Optional("entry_id"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_history(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """List personal launches or the selected speaker's observed playback."""
    user_id = _history_user(connection, msg["id"])
    if user_id is None:
        return
    scope = _history_scope(hass, connection, msg, user_id)
    if scope is None:
        return
    try:
        if msg.get("scope") == "played":
            await _get_coordinator(hass, scope.removeprefix("speaker:")).async_flush_listening()
        history = await async_get_play_history(hass)
        items = await history.async_list(scope, msg.get("order", "recent"))
    except Exception as exc:
        connection.send_error(msg["id"], "history_error", str(exc))
        return
    connection.send_result(msg["id"], {"items": items})


@websocket_api.websocket_command({
    vol.Required("type"): "sboom/history_clear",
    vol.Optional("scope", default="launches"): vol.In(("launches", "played")),
    vol.Optional("entry_id"): vol.Any(str, None),
})
@websocket_api.async_response
async def ws_history_clear(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Clear this user's history without touching other users."""
    if "pair_id" in msg:
        connection.send_error(msg["id"], "invalid_args", "Выберите отдельную колонку.")
        return
    user_id = _history_user(connection, msg["id"])
    if user_id is None:
        return
    scope = _history_scope(hass, connection, msg, user_id)
    if scope is None:
        return
    try:
        if msg.get("scope") == "played":
            await _get_coordinator(hass, msg.get("entry_id")).async_flush_listening()
        history = await async_get_play_history(hass)
        await history.async_clear(scope)
    except Exception as exc:
        connection.send_error(msg["id"], "history_error", str(exc))
        return
    connection.send_result(msg["id"], {"success": True})


_COMMANDS = (
    ws_devices,
    ws_state,
    ws_subscribe,
    ws_search,
    ws_artist,
    ws_release,
    ws_play,
    ws_track_meta,
    ws_queue,
    ws_command,
    ws_cover_color,
    ws_bluetooth,
    ws_history,
    ws_history_clear,
)


@callback
def async_setup_websocket_api(hass: HomeAssistant) -> None:
    """Идемпотентная регистрация WS-команд панели sboom_ha."""
    marker = f"{DOMAIN}_ws_registered"
    if hass.data.get(marker):
        return
    hass.data[marker] = True
    for command in _COMMANDS:
        websocket_api.async_register_command(hass, command)
    _LOGGER.debug("sboom_ha WebSocket API registered")


__all__ = [
    "async_setup_websocket_api",
    "play_deeplink",
    "send_server_action",
    "ws_artist",
    "ws_command",
    "ws_cover_color",
    "ws_devices",
    "ws_play",
    "ws_queue",
    "ws_release",
    "ws_search",
    "ws_state",
    "ws_subscribe",
    "ws_track_meta",
]
