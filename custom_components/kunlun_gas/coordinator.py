"""昆仑燃气数据协调器。

- 数据按 options 里的间隔（默认 6 小时）刷新
- 拉取失败时不抛错：保留上一次数据，只把 request_ok 置为 False
- 成功数据同时写入本地 JSON，供 HTTP 接口和重启后恢复使用
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from . import storage
from .api import KunlunGasApi, KunlunGasAuthError, KunlunGasError
from .const import (
    CONF_ACCESS_TOKEN,
    CONF_REFRESH_TOKEN,
    CONF_SCAN_INTERVAL,
    CONF_SKIP_HOURS,
    CONF_TOKEN,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SKIP_HOURS,
    DAILY_HISTORY_LIMIT,
    DOMAIN,
    parse_hours,
)

_LOGGER = logging.getLogger(__name__)


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class KunlunGasCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """定时拉取燃气数据，失败时保持旧数据可用。"""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        api: KunlunGasApi,
        cached: dict[str, Any] | None = None,
    ) -> None:
        self.entry = entry
        self.api = api
        self.last_error: str | None = None
        self._reauth_started = False
        self._cache: dict[str, Any] = dict(cached) if cached else {}
        hours = entry.options.get(
            CONF_SCAN_INTERVAL,
            entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        )
        self.skip_hours = parse_hours(
            entry.options.get(
                CONF_SKIP_HOURS, entry.data.get(CONF_SKIP_HOURS, DEFAULT_SKIP_HOURS)
            )
        )
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(hours=hours),
        )

    def in_skip_window(self) -> bool:
        """当前小时是否在配置的跳过时段内。"""
        return dt_util.now().hour in self.skip_hours

    @staticmethod
    def _merge_rows(
        old: list | None, new: list | None, key: str, limit: int
    ) -> list[dict[str, Any]]:
        """按日期/月份合并新旧记录，新的覆盖旧的，只保留最近 limit 条。"""
        merged: dict[str, dict[str, Any]] = {}
        old_rows = old if isinstance(old, list) else []
        new_rows = new if isinstance(new, list) else []
        for row in old_rows + new_rows:
            if isinstance(row, dict) and row.get(key):
                merged[str(row[key])] = row
        rows = [merged[k] for k in sorted(merged)]
        return rows[-limit:] if limit > 0 else rows

    def _merge_history(self, data: dict[str, Any]) -> dict[str, Any]:
        """把本次数据与本地缓存合并，累计日用气/月用气历史。"""
        old = self._cache or {}
        months = max(1, self.api.months)
        monthly = self._merge_rows(
            old.get("monthly_records"), data.get("monthly_records"), "month", months
        )
        daily = self._merge_rows(
            old.get("daily_records"), data.get("daily_records"), "date", DAILY_HISTORY_LIMIT
        )

        if daily:
            recent_days = daily[-31:]
            data["latest_daily_volume"] = recent_days[-1].get("volume")
            data["daily_total"] = round(
                sum(_num(r.get("volume")) or 0.0 for r in recent_days), 2
            )
            data["daily_count"] = len(recent_days)
            data["daily_begin"] = recent_days[0].get("date")
            data["daily_end"] = recent_days[-1].get("date")
        data["daily_records"] = daily
        data["daily_history_count"] = len(daily)

        if monthly:
            recent_months = monthly[-months:]
            data["monthly_total"] = round(
                sum(_num(r.get("volume")) or 0.0 for r in recent_months), 2
            )
            data["monthly_count"] = len(recent_months)
            data["monthly_begin"] = recent_months[0].get("month")
            data["monthly_end"] = recent_months[-1].get("month")
        data["monthly_records"] = monthly

        self._cache = dict(data)
        return data

    async def _async_update_data(self) -> dict[str, Any]:
        if self.data and self.in_skip_window():
            _LOGGER.debug("当前为跳过时段 %s，跳过本次数据刷新", self.skip_hours)
            data = dict(self.data)
            data["next_update"] = dt_util.now() + (self.update_interval or timedelta(hours=6))
            return data

        months = 6 if self._cache.get("monthly_records") else self.api.months
        try:
            data = await self.api.async_fetch_all(months=months)
        except KunlunGasAuthError as err:
            self.last_error = str(err)
            self._start_reauth()
            return self._stale(f"认证失败: {err}")
        except KunlunGasError as err:
            self.last_error = str(err)
            return self._stale(str(err))

        data = self._merge_history(data)

        now = dt_util.now()
        data["request_ok"] = True
        data["request_error"] = None
        data["updated_at"] = now
        data["next_update"] = now + (self.update_interval or timedelta(hours=6))
        self.last_error = None
        self._reauth_started = False

        await storage.async_save(self.hass, data)
        self._persist_tokens()
        return data

    def _stale(self, message: str) -> dict[str, Any]:
        """失败时返回旧数据副本，只更新状态字段。"""
        data = dict(self.data or {})
        data["request_ok"] = False
        data["request_error"] = message
        data["next_update"] = dt_util.now() + (self.update_interval or timedelta(hours=6))
        return data

    def _start_reauth(self) -> None:
        if self._reauth_started:
            return
        self._reauth_started = True
        try:
            self.entry.async_start_reauth(self.hass)
        except Exception as err:  # noqa: BLE001 - 避免认证提示影响数据刷新
            _LOGGER.debug("启动重新授权失败: %s", err)

    def _persist_tokens(self) -> None:
        """把新的登录态写回 config entry。"""
        current = (
            self.entry.data.get(CONF_TOKEN, ""),
            self.entry.data.get(CONF_ACCESS_TOKEN, ""),
            self.entry.data.get(CONF_REFRESH_TOKEN, ""),
        )
        latest = (self.api.token or "", self.api.access_token or "", self.api.refresh_token or "")
        if current == latest:
            return
        self.hass.config_entries.async_update_entry(
            self.entry,
            data={
                **self.entry.data,
                CONF_TOKEN: latest[0],
                CONF_ACCESS_TOKEN: latest[1],
                CONF_REFRESH_TOKEN: latest[2],
            },
        )

    async def async_refresh_token(self) -> None:
        """定时调用：用 refreshToken 续期 token 和 access_token。"""
        if self.in_skip_window():
            _LOGGER.debug("当前为跳过时段 %s，跳过 token 续期", self.skip_hours)
            return
        try:
            if await self.api.async_refresh_user_token():
                self._persist_tokens()
                _LOGGER.debug("登录态已续期")
            else:
                await self.api.async_login()
                self._persist_tokens()
        except KunlunGasError as err:
            _LOGGER.warning("定时续期登录态失败: %s", err)
