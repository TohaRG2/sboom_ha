"""Device actions — команды колонки в конструкторе автоматизаций.

«Устройство: SberBoom → Пауза / Следующий трек / Найти пульт …» без выбора
конкретной entity. Действия ходят через тот же координатор/клиент, что и
entity-команды; нового протокола не требуют.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.components.device_automation import DEVICE_ACTION_BASE_SCHEMA
from homeassistant.const import CONF_DEVICE_ID, CONF_DOMAIN, CONF_TYPE
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import InvalidDeviceAutomationConfig
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.typing import ConfigType

from ._ha_helpers import iter_coordinators
from .const import DOMAIN
from .stereo_player import device_entry_ids, pair_identifiers, stereo_registry

if TYPE_CHECKING:
    from .coordinator import SboomCoordinator

# action_type → как выполнить на координаторе. Медиа-дубли (play/pause/next/
# prev) удобны в UI; уникальные refresh/find_remote/bt_pairing — то, чего нет
# у стандартных media_player-действий.
ACTION_TYPES = (
    "play",
    "pause",
    "next",
    "previous",
    "refresh_metadata",
    "find_remote",
    "bt_pairing",
)

ACTION_SCHEMA = DEVICE_ACTION_BASE_SCHEMA.extend(
    {vol.Required(CONF_TYPE): vol.In(ACTION_TYPES)}
)


async def async_get_actions(
    hass: HomeAssistant, device_id: str
) -> list[dict[str, str]]:
    """Список device-действий для устройства колонки."""
    device = dr.async_get(hass).async_get(device_id)
    actions = ("play", "pause", "next", "previous") if pair_identifiers(device) else ACTION_TYPES
    return [
        {
            CONF_DOMAIN: DOMAIN,
            CONF_DEVICE_ID: device_id,
            CONF_TYPE: action_type,
        }
        for action_type in actions
    ]


def _coordinator(hass: HomeAssistant, ha_device_id: str) -> SboomCoordinator:
    """Координатор колонки по HA registry device_id (через её config entry)."""
    device = dr.async_get(hass).async_get(ha_device_id)
    if device is not None and not pair_identifiers(device):
        ids = device_entry_ids(device)
        matches = [c for entry, c in iter_coordinators(hass) if entry.entry_id in ids]
        if len(matches) == 1:
            return matches[0]
    raise InvalidDeviceAutomationConfig(
        f"SBoom device {ha_device_id} not found or not loaded"
    )


async def async_call_action_from_config(
    hass: HomeAssistant,
    config: ConfigType,
    variables: dict[str, Any],
    context: Context | None,
) -> None:
    """Выполнить device-действие."""
    action = config[CONF_TYPE]
    device = dr.async_get(hass).async_get(config[CONF_DEVICE_ID])
    if ids := pair_identifiers(device):
        if len(ids) != 1 or action not in ("play", "pause", "next", "previous"):
            raise InvalidDeviceAutomationConfig("Для этой команды выберите отдельную колонку.")
        target = stereo_registry(hass).resolve_target(ids[0])
        if not target:
            raise InvalidDeviceAutomationConfig("Стереопара недоступна.")
        await target.command_route().async_execute(action, pair_id=target.pair_id)
        return
    coordinator = _coordinator(hass, config[CONF_DEVICE_ID])
    if action == "play":
        await coordinator.async_execute(action)
        return
    client = coordinator.client

    if action == "refresh_metadata":
        await coordinator.async_request_refresh()
        return

    coro = {
        "pause": client.media_pause,
        "next": client.media_next,
        "previous": client.media_prev,
        "find_remote": client.find_remote,
        "bt_pairing": client.bt_make_discoverable,
    }[action]
    await coro()
