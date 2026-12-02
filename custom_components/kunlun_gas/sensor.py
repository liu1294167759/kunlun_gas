"""昆仑燃气传感器。

实体设计：
  - 账户信息：一个实体，其余信息放属性
  - 31 天 / 月用气：state = 合计，属性 = 明细
  - 缴费记录：state = 总金额，属性 = 明细
  - 会变化的数值：各自独立实体
  - 所有实体都带「更新时间」「下次更新」两个属性
"""
from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, STATUS_FAIL, STATUS_OK
from .coordinator import KunlunGasCoordinator
from .entity import build_device_info

VALUE_SENSORS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="gas_fee",
        translation_key="gas_fee",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="CNY",
        icon="mdi:cash",
    ),
    SensorEntityDescription(
        key="owe_amount",
        translation_key="owe_amount",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="CNY",
        icon="mdi:cash-alert",
    ),
    SensorEntityDescription(
        key="meter_balance",
        translation_key="meter_balance",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="CNY",
        icon="mdi:wallet",
    ),
    SensorEntityDescription(
        key="last_reading",
        translation_key="last_reading",
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        state_class=SensorStateClass.TOTAL,
        icon="mdi:gauge",
    ),
    SensorEntityDescription(
        key="latest_daily_volume",
        translation_key="latest_daily_volume",
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:fire",
    ),
    SensorEntityDescription(
        key="last_communication",
        translation_key="last_communication",
        device_class=SensorDeviceClass.TIMESTAMP,
        icon="mdi:clock-outline",
    ),
)


def _fmt_dt(value: Any) -> str:
    if value is None:
        return "-"
    try:
        return value.strftime("%Y-%m-%d %H:%M:%S")
    except AttributeError:
        return str(value)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: KunlunGasCoordinator = hass.data[DOMAIN][entry.entry_id]
    data = coordinator.data or {}
    device_info = build_device_info(entry.entry_id, data)

    entities: list[SensorEntity] = [
        KunlunGasStatusSensor(coordinator, device_info),
        KunlunGasAccountSensor(coordinator, device_info),
        KunlunGasDailySensor(coordinator, device_info),
        KunlunGasMonthlySensor(coordinator, device_info),
        KunlunGasPaymentSensor(coordinator, device_info),
        KunlunGasTierSensor(coordinator, device_info),
    ]
    entities.extend(
        KunlunGasValueSensor(coordinator, description, device_info)
        for description in VALUE_SENSORS
    )
    async_add_entities(entities)


class KunlunGasBaseSensor(CoordinatorEntity[KunlunGasCoordinator], SensorEntity):
    """公共基类：统一带更新时间 / 下次更新。

    实体 ID 统一为 sensor.<户号>_<类型>，例如 sensor.1234567890_payment_records。
    """

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: KunlunGasCoordinator,
        unique_key: str,
        translation_key: str,
        device_info: DeviceInfo,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{unique_key}"
        self._attr_translation_key = translation_key
        self._attr_device_info = device_info

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        user_code = str(self._data.get("user_code") or "")
        if not user_code:
            return
        desired = f"sensor.{user_code}_{self._attr_translation_key}"
        if self.entity_id == desired:
            return
        registry = er.async_get(self.hass)
        if registry.async_get(desired) is None:
            registry.async_update_entity(self.entity_id, new_entity_id=desired)

    @property
    def available(self) -> bool:
        """只要有数据就保持可用，失败时由状态实体体现。"""
        return self.coordinator.data is not None

    @property
    def _data(self) -> dict[str, Any]:
        return self.coordinator.data or {}

    @property
    def _time_attrs(self) -> dict[str, str]:
        return {
            "更新时间": _fmt_dt(self._data.get("updated_at")),
            "下次更新": _fmt_dt(self._data.get("next_update")),
        }

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self._time_attrs


class KunlunGasStatusSensor(KunlunGasBaseSensor):
    """数据请求状态：成功/失败。失败时其他实体继续显示上一次的数据。"""

    _attr_icon = "mdi:cloud-check"

    def __init__(self, coordinator: KunlunGasCoordinator, device_info: DeviceInfo) -> None:
        super().__init__(coordinator, "request_status", "request_status", device_info)

    @property
    def native_value(self) -> Any:
        ok = self._data.get("request_ok")
        if ok is None:
            return None
        return STATUS_OK if ok else STATUS_FAIL

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = dict(self._time_attrs)
        attrs["错误信息"] = self._data.get("request_error") or "-"
        return attrs


class KunlunGasAccountSensor(KunlunGasBaseSensor):
    """账户信息：state = 户号，其余静态信息放属性。"""

    _attr_icon = "mdi:account-card"

    def __init__(self, coordinator: KunlunGasCoordinator, device_info: DeviceInfo) -> None:
        super().__init__(coordinator, "account", "account", device_info)

    @property
    def native_value(self) -> Any:
        return self._data.get("user_code")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = dict(self._time_attrs)
        data = self._data
        attrs.update({
            "户名": data.get("customer_name") or "-",
            "地址": data.get("address") or "-",
            "表号": data.get("badge_number") or "-",
            "表类型": data.get("meter_type") or "-",
            "账户ID": data.get("account_id") or "-",
            "燃气公司": self.coordinator.api.mdm_code,
            "绑定时间": data.get("bind_time") or "-",
            "手机号": data.get("phone") or "-",
        })
        return attrs


class KunlunGasDailySensor(KunlunGasBaseSensor):
    """31 天用气：state = 合计，属性 = 每日明细。"""

    _attr_icon = "mdi:counter"
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: KunlunGasCoordinator, device_info: DeviceInfo) -> None:
        super().__init__(coordinator, "daily_usage", "daily_usage", device_info)

    @property
    def native_value(self) -> Any:
        return self._data.get("daily_total")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = dict(self._time_attrs)
        data = self._data
        attrs.update({
            "统计天数": data.get("daily_count"),
            "历史天数": data.get("daily_history_count"),
            "统计区间": f"{data.get('daily_begin', '-')} ~ {data.get('daily_end', '-')}",
            "明细": data.get("daily_records", []),
        })
        return attrs


class KunlunGasMonthlySensor(KunlunGasBaseSensor):
    """月用气：state = 合计，属性 = 每月明细。"""

    _attr_icon = "mdi:calendar-month"
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: KunlunGasCoordinator, device_info: DeviceInfo) -> None:
        super().__init__(coordinator, "monthly_usage", "monthly_usage", device_info)

    @property
    def native_value(self) -> Any:
        return self._data.get("monthly_total")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = dict(self._time_attrs)
        data = self._data
        attrs.update({
            "统计月数": data.get("monthly_count"),
            "统计区间": f"{data.get('monthly_begin', '-')} ~ {data.get('monthly_end', '-')}",
            "明细": data.get("monthly_records", []),
        })
        return attrs


class KunlunGasPaymentSensor(KunlunGasBaseSensor):
    """缴费记录：state = 总金额，属性 = 记录明细。"""

    _attr_icon = "mdi:receipt-text"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "CNY"

    def __init__(self, coordinator: KunlunGasCoordinator, device_info: DeviceInfo) -> None:
        super().__init__(coordinator, "payment_records", "payment_records", device_info)

    @property
    def native_value(self) -> Any:
        return self._data.get("payment_total")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = dict(self._time_attrs)
        data = self._data
        attrs.update({
            "笔数": data.get("payment_count"),
            "明细": data.get("payment_records", []),
        })
        return attrs


class KunlunGasTierSensor(KunlunGasBaseSensor):
    """阶梯气价：state = 当前阶梯，属性 = 阶梯明细与估算。"""

    _attr_icon = "mdi:stairs"

    def __init__(self, coordinator: KunlunGasCoordinator, device_info: DeviceInfo) -> None:
        super().__init__(coordinator, "gas_tier", "gas_tier", device_info)

    @property
    def native_value(self) -> Any:
        return self._data.get("tier_name")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = dict(self._time_attrs)
        data = self._data
        attrs.update({
            "计价周期": data.get("tier_cycle") or "-",
            "年度累计用量": data.get("tier_acc_volume"),
            "当前单价": data.get("tier_price"),
            "进入下一阶梯还需": data.get("tier_next_need"),
            "年度估算气费": data.get("tier_estimate_fee"),
            "阶梯明细": data.get("tier_records", []),
        })
        return attrs


class KunlunGasValueSensor(KunlunGasBaseSensor):
    """单个数值型实体。"""

    def __init__(
        self,
        coordinator: KunlunGasCoordinator,
        description: SensorEntityDescription,
        device_info: DeviceInfo,
    ) -> None:
        super().__init__(
            coordinator, description.key, description.translation_key or description.key, device_info
        )
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        return self._data.get(self.entity_description.key)
