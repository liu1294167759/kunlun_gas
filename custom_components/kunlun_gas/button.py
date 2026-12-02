"""手动更新按钮。

按下后：
  - 上一次更新时间距今超过 1 小时 → 联网刷新，并把下一次轮询重置为配置的间隔
  - 未超过 1 小时 → 只从本地 JSON 重新加载，不发网络请求
"""
from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import storage
from .const import DOMAIN
from .coordinator import KunlunGasCoordinator
from .entity import build_device_info

MANUAL_REFRESH_GAP = timedelta(hours=1)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: KunlunGasCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([KunlunGasUpdateButton(coordinator)])


class KunlunGasUpdateButton(CoordinatorEntity[KunlunGasCoordinator], ButtonEntity):
    """手动更新按钮。"""

    _attr_has_entity_name = True
    _attr_translation_key = "manual_update"
    _attr_icon = "mdi:refresh"

    def __init__(self, coordinator: KunlunGasCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_manual_update"
        self._attr_device_info = build_device_info(
            coordinator.entry.entry_id, coordinator.data
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        user_code = str((self.coordinator.data or {}).get("user_code") or "")
        if not user_code:
            return
        desired = f"button.{user_code}_manual_update"
        if self.entity_id == desired:
            return
        registry = er.async_get(self.hass)
        if registry.async_get(desired) is None:
            registry.async_update_entity(self.entity_id, new_entity_id=desired)

    async def async_press(self) -> None:
        data = self.coordinator.data or {}
        last = data.get("updated_at")
        fresh = isinstance(last, datetime) and (
            dt_util.now() - last
        ) < MANUAL_REFRESH_GAP

        if fresh:
            user_code = str(data.get("user_code") or "")
            cached = await storage.async_load(self.hass, user_code)
            if cached:
                cached["next_update"] = dt_util.now() + (
                    self.coordinator.update_interval or timedelta(hours=6)
                )
                self.coordinator.async_set_updated_data(cached)
                return

        # 超过 1 小时（或本地缓存不可用）：联网刷新，下一次轮询从此刻重新计时
        await self.coordinator.async_refresh()
