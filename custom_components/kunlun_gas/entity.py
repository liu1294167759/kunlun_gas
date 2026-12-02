"""实体共用工具。"""
from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN


def build_device_info(entry_id: str, data: dict[str, Any] | None) -> DeviceInfo:
    """设备名统一为「姓名_户号」。"""
    data = data or {}
    user_code = str(data.get("user_code") or "")
    customer_name = data.get("customer_name") or ""
    if customer_name:
        name = f"{customer_name}_{user_code}"
    else:
        name = user_code or "昆仑燃气"
    return DeviceInfo(
        identifiers={(DOMAIN, entry_id)},
        name=name,
        manufacturer="中国石油昆仑能源",
        model="燃气账户",
        serial_number=user_code or None,
    )
