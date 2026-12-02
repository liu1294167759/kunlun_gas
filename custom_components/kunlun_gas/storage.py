"""本地 JSON 数据缓存与对外 HTTP 查询接口。

- 每次成功拉取后把完整数据写入 <config>/kunlun_gas/<户号>.json
- HA 重启时先读缓存，接口暂时不可用也不会变空
- GET /kunlun_gas/<户号> 一次性返回全部数据（无需鉴权，供局域网内调用）
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import CACHE_DIR

_LOGGER = logging.getLogger(__name__)

_DATETIME_KEYS = ("updated_at", "next_update", "last_communication")

# 旧版缓存里的中文键名 → 英文键名（读取时自动迁移，下次保存后即为英文）
_LEGACY_KEY_MAP = {
    "日期": "date",
    "月份": "month",
    "用气量": "volume",
    "累计读数": "reading",
    "时间": "time",
    "金额": "amount",
    "状态": "status",
    "支付方式": "pay_method",
    "类型": "type",
    "阶梯": "tier",
    "单价": "price",
    "年度区间": "year_range",
    "本阶梯剩余": "remaining",
}
_RECORD_KEYS = ("daily_records", "monthly_records", "payment_records", "tier_records")


def cache_path(hass: HomeAssistant, user_code: str) -> str:
    return hass.config.path(CACHE_DIR, f"{user_code}.json")


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8") as fp:
        return fp.read()


def _write_text(path: str, text: str) -> None:
    """先写临时文件再替换，避免写一半导致缓存损坏。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fp:
        fp.write(text)
        fp.flush()
        os.fsync(fp.fileno())
    os.replace(tmp, path)


def _dump(data: dict[str, Any]) -> str:
    payload: dict[str, Any] = {}
    for key, value in data.items():
        if hasattr(value, "isoformat"):
            payload[key] = value.isoformat()
        else:
            payload[key] = value
    payload["saved_at"] = dt_util.now().isoformat()
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _loads(text: str) -> dict[str, Any]:
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("缓存内容不是 JSON 对象")
    for key in _DATETIME_KEYS:
        value = data.get(key)
        if isinstance(value, str):
            data[key] = dt_util.parse_datetime(value) or value
    for key in _RECORD_KEYS:
        rows = data.get(key)
        if not isinstance(rows, list):
            continue
        data[key] = [
            {_LEGACY_KEY_MAP.get(k, k): v for k, v in row.items()}
            if isinstance(row, dict)
            else row
            for row in rows
        ]
    return data


def _backup_broken(path: str) -> None:
    """把损坏的缓存改名备份，下一次成功拉取会自动重建。"""
    try:
        os.replace(path, f"{path}.broken")
    except OSError:
        pass


async def async_load(hass: HomeAssistant, user_code: str) -> dict[str, Any] | None:
    """读取本地缓存；文件损坏时备份并返回 None，由下一次刷新重建。"""
    if not user_code:
        return None
    path = cache_path(hass, user_code)
    if not os.path.isfile(path):
        return None
    try:
        text = await hass.async_add_executor_job(_read_text, path)
        return _loads(text)
    except (ValueError, UnicodeDecodeError) as err:
        _LOGGER.warning("本地缓存损坏，已备份并等待重建: %s", err)
        await hass.async_add_executor_job(_backup_broken, path)
        return None
    except OSError as err:
        _LOGGER.warning("读取本地缓存失败: %s", err)
        return None


async def async_save(hass: HomeAssistant, data: dict[str, Any]) -> None:
    """把数据写入本地 JSON。"""
    user_code = str(data.get("user_code") or "")
    if not user_code:
        return
    path = cache_path(hass, user_code)
    try:
        await hass.async_add_executor_job(_write_text, path, _dump(data))
    except OSError as err:
        _LOGGER.warning("写入本地缓存失败: %s", err)


class KunlunGasDataView(HomeAssistantView):
    """GET /kunlun_gas/<户号> 返回该户号最近一次成功拉取的完整数据。"""

    url = "/kunlun_gas/{user_code}"
    name = "kunlun_gas:data"
    requires_auth = False

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def get(self, request: web.Request, user_code: str) -> web.Response:
        path = cache_path(self.hass, user_code)
        if not os.path.isfile(path):
            return self.json_message(
                f"没有户号 {user_code} 的本地数据，请先在集成里成功刷新一次",
                status_code=404,
            )
        try:
            text = await self.hass.async_add_executor_job(_read_text, path)
        except OSError as err:
            return self.json_message(f"读取失败: {err}", status_code=500)
        return web.Response(text=text, content_type="application/json")
