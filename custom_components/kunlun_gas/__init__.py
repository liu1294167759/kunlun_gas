"""昆仑燃气集成入口。"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from . import storage
from .api import KunlunGasApi
from .const import (
    CONF_ACCESS_TOKEN,
    CONF_BADGE_NUMBER,
    CONF_COOKIE,
    CONF_MDM_CODE,
    CONF_MDM_OU_ID,
    CONF_MONTHS,
    CONF_PAY_SIZE,
    CONF_REFRESH_INTERVAL,
    CONF_REFRESH_TOKEN,
    CONF_TOKEN,
    CONF_USER_CODE,
    CONF_WX_CODE,
    DEFAULT_COOKIE,
    DEFAULT_MONTHS,
    DEFAULT_PAY_SIZE,
    DEFAULT_REFRESH_INTERVAL,
    DOMAIN,
)
from .coordinator import KunlunGasCoordinator
from .storage import KunlunGasDataView

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BUTTON]


def _register_view(hass: HomeAssistant) -> None:
    """注册 /kunlun_gas/<户号> 查询接口，只注册一次。"""
    if hass.data.get(DOMAIN, {}).get("_view"):
        return
    try:
        hass.http.register_view(KunlunGasDataView(hass))
    except Exception as err:  # noqa: BLE001 - http 组件未就绪时不影响集成
        _LOGGER.warning("注册本地数据接口失败: %s", err)
        return
    hass.data[DOMAIN]["_view"] = True
    _LOGGER.info("本地数据接口已注册: /kunlun_gas/<户号>")


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """建立协调器、加载缓存、启动定时续期并加载平台。"""
    data = entry.data
    options = entry.options
    api = KunlunGasApi(
        hass,
        mdm_code=data[CONF_MDM_CODE],
        mdm_ou_id=data[CONF_MDM_OU_ID],
        wx_code=data.get(CONF_WX_CODE, ""),
        cookie=data.get(CONF_COOKIE, DEFAULT_COOKIE),
        user_code=data.get(CONF_USER_CODE, ""),
        badge_number=data.get(CONF_BADGE_NUMBER, ""),
        token=data.get(CONF_TOKEN, ""),
        access_token=data.get(CONF_ACCESS_TOKEN, ""),
        refresh_token=data.get(CONF_REFRESH_TOKEN, ""),
        months=options.get(CONF_MONTHS, data.get(CONF_MONTHS, DEFAULT_MONTHS)),
        pay_size=options.get(CONF_PAY_SIZE, data.get(CONF_PAY_SIZE, DEFAULT_PAY_SIZE)),
    )
    # 先加载本地缓存，保证重启/断网时实体仍有数据
    hint = str(data.get(CONF_USER_CODE) or "")
    if not hint and entry.title.isdigit():
        hint = entry.title
    cached = await storage.async_load(hass, hint) if hint else None

    coordinator = KunlunGasCoordinator(hass, entry, api, cached)
    interval = coordinator.update_interval or timedelta(hours=6)
    if cached:
        cached["next_update"] = dt_util.now() + interval
        coordinator.async_set_updated_data(cached)

    # 启动时先看缓存是否还在配置的刷新周期内，未过期就不联网
    last_update = (cached or {}).get("updated_at")
    cache_fresh = isinstance(last_update, datetime) and (
        dt_util.now() - last_update
    ) < interval

    if cache_fresh:
        _LOGGER.debug("本地缓存仍在有效期内（上次更新 %s），跳过启动联网刷新", last_update)
    else:
        try:
            await coordinator.async_config_entry_first_refresh()
        except ConfigEntryNotReady:
            if not cached:
                raise
            _LOGGER.warning("首次刷新失败，使用本地缓存数据继续运行")

    user_code = str((coordinator.data or {}).get("user_code") or hint or "")
    if user_code and entry.title != user_code:
        hass.config_entries.async_update_entry(entry, title=user_code)

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    _register_view(hass)

    # token 续期：间隔可配（1~24 小时），跳过时段内不执行
    refresh_hours = options.get(
        CONF_REFRESH_INTERVAL,
        data.get(CONF_REFRESH_INTERVAL, DEFAULT_REFRESH_INTERVAL),
    )
    try:
        refresh_hours = max(1, min(24, int(refresh_hours)))
    except (TypeError, ValueError):
        refresh_hours = DEFAULT_REFRESH_INTERVAL

    async def _periodic_refresh(_now) -> None:
        await coordinator.async_refresh_token()

    entry.async_on_unload(
        async_track_time_interval(
            hass, _periodic_refresh, timedelta(hours=refresh_hours)
        )
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """卸载平台并清理数据。"""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unloaded
