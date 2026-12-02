"""昆仑燃气 API 客户端。

登录链路：
  微信 code -> token(48h) -> authCode(5min) -> access_token(12h)
业务接口统一走 Authorization: Bearer <access_token>
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from datetime import datetime, timedelta
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .const import (
    BASE_URL,
    DAYS,
    DEFAULT_MONTHS,
    DEFAULT_PAY_SIZE,
    USER_AGENT,
)

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)


class KunlunGasError(Exception):
    """昆仑燃气通用异常。"""


class KunlunGasAuthError(KunlunGasError):
    """登录态失效，需要重新授权。"""


class KunlunGasConnectionError(KunlunGasError):
    """网络异常。"""


def _jwt_exp(token: str | None) -> int | None:
    if not token:
        return None
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        return json.loads(base64.urlsafe_b64decode(part)).get("exp")
    except (IndexError, ValueError, json.JSONDecodeError):
        return None


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=dt_util.DEFAULT_TIME_ZONE
        )
    except ValueError:
        return None


def _month_text(index: int) -> str:
    year, month = divmod(index, 12)
    return f"{year:04d}-{month + 1:02d}"


def _month_label(text: str) -> str:
    return text.replace("-", "/")


class KunlunGasApi:
    """封装登录与数据查询。"""

    def __init__(
        self,
        hass: HomeAssistant,
        mdm_code: str,
        mdm_ou_id: str,
        wx_code: str = "",
        cookie: str = "",
        user_code: str = "",
        badge_number: str = "",
        token: str = "",
        access_token: str = "",
        refresh_token: str = "",
        months: int = DEFAULT_MONTHS,
        pay_size: int = DEFAULT_PAY_SIZE,
    ) -> None:
        self._session = async_get_clientsession(hass)
        self.mdm_code = mdm_code
        self.mdm_ou_id = str(mdm_ou_id)
        self.wx_code = wx_code
        self.cookie = cookie or f"X-Mdm-Code={mdm_code}"
        self.user_code = user_code
        self.badge_number = badge_number
        self.token = token
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.months = max(1, min(24, int(months)))
        self.pay_size = max(1, min(50, int(pay_size)))
        self.open_id = ""
        self.mobile = ""

    # ------------------------------------------------------------------ HTTP
    def _headers(self, referer: str = "/retail/h5/", extra: dict | None = None) -> dict:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "X-Requested-With": "com.tencent.mm",
            "Origin": BASE_URL,
            "Accept-Encoding": "gzip, deflate",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Cookie": self.cookie,
            "Referer": BASE_URL + referer,
        }
        if extra:
            headers.update(extra)
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        headers: dict | None = None,
        referer: str = "/retail/h5/",
    ) -> tuple[int, Any, str]:
        try:
            async with self._session.request(
                method,
                BASE_URL + path,
                json=body,
                headers=self._headers(referer, headers),
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                text = await resp.text()
                status = resp.status
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise KunlunGasConnectionError(str(err)) from err

        try:
            payload = json.loads(text)
        except ValueError:
            payload = None
        return status, payload, text

    @staticmethod
    def _extract(status: int, payload: Any, text: str, label: str) -> Any:
        if payload is None:
            raise KunlunGasError(f"{label} 返回异常(HTTP {status}): {text[:150]}")
        if payload.get("code") in (200, 1) or payload.get("success") is True:
            return payload.get("data", payload)
        message = payload.get("message") or payload.get("msg") or str(payload)[:150]
        if status in (401, 403) or payload.get("code") in (401, 403):
            raise KunlunGasAuthError(f"{label} 失败: {message}")
        raise KunlunGasError(f"{label} 失败: {message}")

    # ------------------------------------------------------------------ 登录
    async def async_sso(self) -> None:
        """用当前 user token 换 access_token（12h）。"""
        status, payload, text = await self._request(
            "POST",
            "/api/v1/open/crossAuth/generateAuthCode",
            {"targetSystem": "gas-hall-v2", "targetPath": ""},
            headers={"token": self.token},
            referer="/h5/",
        )
        auth = self._extract(status, payload, text, "生成 authCode")

        status, payload, text = await self._request(
            "POST",
            "/retail/hallauth/hallAuth/ssoLogin",
            {"authCode": auth.get("authCode"), "mdmCode": self.mdm_code},
        )
        login = self._extract(status, payload, text, "SSO 登录")
        self.access_token = login.get("access_token")
        if not self.access_token:
            raise KunlunGasAuthError("SSO 登录未返回 access_token")
        self.mobile = login.get("mobile") or self.mobile

    async def async_refresh_user_token(self) -> bool:
        """用 refreshToken 换新 token（48h）+ 新 refreshToken（约180天）。"""
        if not self.refresh_token:
            return False
        status, payload, text = await self._request(
            "POST",
            "/api/v1/open/user/refreshToken",
            {"refresh_token": self.refresh_token},
            referer="/h5/",
        )
        if not isinstance(payload, dict) or payload.get("code") != 1:
            message = payload.get("message") if isinstance(payload, dict) else text[:150]
            raise KunlunGasAuthError(f"refreshToken 续期失败: {message or text[:150]}")
        data = payload.get("data") or {}
        token = data.get("token")
        if not token:
            raise KunlunGasAuthError("refreshToken 续期未返回 token")
        self.token = token
        self.refresh_token = data.get("refreshToken") or self.refresh_token
        await self.async_sso()
        return True

    async def async_login(self, force: bool = False) -> None:
        """确保拿到可用的 access_token，必要时逐级降级登录。"""
        if force:
            self.access_token = ""
        now = int(time.time())
        exp = _jwt_exp(self.access_token)
        if self.access_token and exp and exp > now:
            return

        token_exp = _jwt_exp(self.token)
        if not self.token or (token_exp and token_exp <= now):
            if self.refresh_token:
                try:
                    await self.async_refresh_user_token()
                    return
                except KunlunGasError as err:
                    _LOGGER.warning("refreshToken 续期失败，改用微信 code: %s", err)
                    self.refresh_token = ""
            if not self.wx_code:
                raise KunlunGasAuthError("缺少微信授权 code，请重新获取")
            status, payload, text = await self._request(
                "POST",
                "/api/v1/open/wechat/userAuthorization",
                {"cid": "99999", "code": self.wx_code, "unionFlag": "GZH"},
                referer="/h5/",
            )
            data = self._extract(status, payload, text, "微信授权")
            token = data.get("token")
            if not token:
                raise KunlunGasAuthError("微信授权未返回 token，code 可能已过期")
            self.token = token
            self.refresh_token = data.get("refreshToken") or self.refresh_token
            self.open_id = data.get("openId") or self.open_id
            self.mobile = data.get("mobile") or self.mobile

        await self.async_sso()

    async def _call(
        self, method: str, path: str, body: dict | None = None, label: str = ""
    ) -> Any:
        headers = {"Authorization": f"Bearer {self.access_token}"} if self.access_token else {}
        status, payload, text = await self._request(method, path, body, headers)
        if status in (401, 403):
            _LOGGER.debug("%s 鉴权失败，重新登录", label)
            await self.async_login(force=True)
            headers = {"Authorization": f"Bearer {self.access_token}"}
            status, payload, text = await self._request(method, path, body, headers)
        return self._extract(status, payload, text, label)

    # ------------------------------------------------------------------ 月用气
    async def _fetch_monthly(
        self, customer_code: str, badge: str, today, months: int | None = None
    ) -> list[dict]:
        """接口单次最多 6 个月，按 6 个月分段查询后合并。"""
        months = max(1, min(24, int(months or self.months)))
        end_index = today.year * 12 + (today.month - 1)
        first_index = end_index - months + 1
        merged: dict[str, dict] = {}
        start = first_index
        while start <= end_index:
            end = min(start + 5, end_index)
            rows = await self._call(
                "POST",
                "/retail/hall/close/smartMeterGasRecords/smartMeterGasMonthsRecords",
                {
                    "mdmCode": self.mdm_code,
                    "pageNumber": 1,
                    "pageSize": 99999,
                    "badgeNumber": badge,
                    "customerCode": customer_code,
                    "startMonth": _month_text(start),
                    "endMonth": _month_text(end),
                },
                label=f"月用气 {_month_text(start)}~{_month_text(end)}",
            ) or []
            for row in rows:
                if isinstance(row, dict):
                    merged[row.get("gasYearMonth")] = row
            start = end + 1
        return [merged[key] for key in sorted(merged)]

    # ------------------------------------------------------------------ 数据
    async def async_fetch_all(self, months: int | None = None) -> dict[str, Any]:
        """登录并拉取全部数据，返回扁平化字典。

        months 用于控制本次月用气查询范围（首次回填 24 个月，之后只查最近 6 个月）。
        """
        fetch_months = max(1, min(24, int(months or self.months)))
        await self.async_login()

        try:
            bind = await self._call(
                "GET",
                f"/retail/hall/close/userCodeBind/getDefaultUserCode?mdmOuId={self.mdm_ou_id}",
                label="默认户号",
            ) or {}
        except KunlunGasAuthError:
            raise
        except KunlunGasError as err:
            _LOGGER.warning("获取绑定户号失败: %s", err)
            bind = {}

        customer_code = self.user_code or bind.get("customerCode") or ""
        badge = self.badge_number or bind.get("badgeMnb") or ""
        if not customer_code:
            raise KunlunGasError("未获取到户号，请在集成配置里填写户号")
        self.user_code = customer_code
        self.badge_number = badge

        debt = await self._call(
            "GET",
            "/retail/preservice/gasFeePay/getDebt4Wsyyt"
            f"?userCode={customer_code}&mdmCode={self.mdm_code}",
            label="余额信息",
        ) or {}
        account_id = str(bind.get("accountId") or debt.get("accountId") or "")

        today = dt_util.now().date()
        daily: list = []
        monthly: list = []
        if badge:
            daily = await self._call(
                "POST",
                "/retail/hall/close/smartMeterGasRecords/smartMeterGasDaysRecords",
                {
                    "mdmCode": self.mdm_code,
                    "pageNumber": 1,
                    "pageSize": 99999,
                    "badgeNumber": badge,
                    "customerCode": customer_code,
                    "beginDate": (today - timedelta(days=DAYS)).strftime("%Y-%m-%d"),
                    "endDate": today.strftime("%Y-%m-%d"),
                },
                label="日用气",
            ) or []
            monthly = await self._fetch_monthly(customer_code, badge, today, months)
        else:
            _LOGGER.warning("未获取到表号，跳过用气记录查询")

        tiers: dict = {}
        payments: dict = {}
        if account_id:
            try:
                tiers = await self._call(
                    "GET",
                    "/retail/hall/close/smartMeterGasRecords/getCalculateBillLine"
                    f"?accountId={account_id}",
                    label="阶梯信息",
                ) or {}
            except KunlunGasAuthError:
                raise
            except KunlunGasError as err:
                _LOGGER.warning("获取阶梯信息失败: %s", err)
            try:
                payments = await self._call(
                    "GET",
                    "/retail/hall/close/recharge/getRechargeList"
                    f"?accountId={account_id}&mdmCode={self.mdm_ou_id}"
                    f"&pageNum=1&pageSize={self.pay_size}",
                    label="缴费记录",
                ) or {}
            except KunlunGasAuthError:
                raise
            except KunlunGasError as err:
                _LOGGER.warning("获取缴费记录失败: %s", err)

        daily_rows = [r for r in daily if isinstance(r, dict) and r.get("gasVolume") not in (None, "")]
        monthly_rows = [
            r for r in monthly if isinstance(r, dict) and r.get("gasVolume") not in (None, "")
        ]

        daily_total = round(sum(_num(r.get("gasVolume")) or 0.0 for r in daily_rows), 2)
        monthly_total = round(sum(_num(r.get("gasVolume")) or 0.0 for r in monthly_rows), 2)

        payment_rows = payments.get("rows") or []
        payment_records = []
        payment_total = 0.0
        for item in payment_rows:
            amount = item.get("amount")
            if amount in (None, ""):
                amount = item.get("billAmount")
            payment_total += _num(amount) or 0.0
            payment_records.append({
                "time": item.get("createTime") or "-",
                "amount": _num(amount),
                "status": item.get("payStatus_dictText") or "-",
                "pay_method": item.get("paymentType_dictText")
                or item.get("paySource_dictText") or "-",
                "type": item.get("payType_dictText") or "-",
            })

        tier_info = self._build_tiers(tiers)

        return {
            # 账户（基本不变）
            "user_code": debt.get("userCode") or customer_code,
            "customer_name": debt.get("customerName") or bind.get("name") or "",
            "address": debt.get("address") or bind.get("address") or "",
            "badge_number": badge,
            "meter_type": debt.get("meterTypeDesc") or bind.get("meterType_dictText") or "",
            "account_id": account_id,
            "bind_time": bind.get("bindTime") or "",
            "phone": debt.get("phone") or bind.get("phone") or "",
            # 会变化的数值
            "gas_fee": _num(debt.get("gasFee")),
            "owe_amount": _num(debt.get("oweAmount")),
            "meter_balance": _num(debt.get("remoteMeterBalance")),
            "last_reading": _num(debt.get("readingLastTime")),
            "last_communication": _parse_dt(debt.get("remoteMeterLastCommunicationTime")),
            "latest_daily_volume": _num(daily_rows[0].get("gasVolume")) if daily_rows else None,
            # 31 天用气
            "daily_total": daily_total,
            "daily_count": len(daily_rows),
            "daily_begin": (today - timedelta(days=DAYS)).strftime("%Y-%m-%d"),
            "daily_end": today.strftime("%Y-%m-%d"),
            "daily_records": [
                {
                    "date": r.get("gasYearMonth"),
                    "volume": _num(r.get("gasVolume")),
                    "reading": _num(r.get("gasFeeOrReading")),
                }
                for r in daily_rows
            ],
            # 月用气
            "monthly_total": monthly_total,
            "monthly_count": len(monthly_rows),
            "monthly_begin": _month_label(
                _month_text(today.year * 12 + today.month - 1 - fetch_months + 1)
            ),
            "monthly_end": _month_label(today.strftime("%Y-%m")),
            "monthly_records": [
                {
                    "month": r.get("gasYearMonth"),
                    "volume": _num(r.get("gasVolume")),
                    "reading": _num(r.get("gasFeeOrReading")),
                }
                for r in monthly_rows
            ],
            # 缴费记录
            "payment_total": round(payment_total, 2),
            "payment_count": len(payment_records),
            "payment_records": payment_records,
            # 阶梯
            **tier_info,
        }

    @staticmethod
    def _build_tiers(tiers: dict) -> dict[str, Any]:
        lines = sorted(
            tiers.get("billCalculationLineDtoList") or [],
            key=lambda item: item.get("billBillingSort") or 0,
        )
        if not lines:
            return {
                "tier_name": None,
                "tier_price": None,
                "tier_acc_volume": None,
                "tier_next_need": None,
                "tier_estimate_fee": None,
                "tier_cycle": None,
                "tier_records": [],
            }

        acc = _num(tiers.get("accVolume")) or 0.0
        current = lines[-1]
        for item in lines:
            if acc < (_num(item.get("endVolume")) or 0.0):
                current = item
                break

        records = []
        cost = 0.0
        for item in lines:
            begin = _num(item.get("beginVolume")) or 0.0
            end = _num(item.get("endVolume")) or 0.0
            price = _num(item.get("price")) or 0.0
            unlimited = end >= 9999999
            records.append({
                "tier": item.get("rateItemName") or "-",
                "price": price,
                "year_range": f"{begin:g} 以上" if unlimited else f"{begin:g} - {end:g}",
                "remaining": None if unlimited else round(max(0.0, end - max(begin, acc)), 2),
            })
            used = min(acc, end) - begin
            if used > 0:
                cost += used * price

        current_end = _num(current.get("endVolume")) or 0.0
        cycle_start = (lines[0].get("currentCycleStartTime") or "")[:10]
        cycle_end = (lines[0].get("currentCycleEndTime") or "")[:10]
        return {
            "tier_name": current.get("rateItemName"),
            "tier_price": _num(current.get("price")),
            "tier_acc_volume": round(acc, 2),
            "tier_next_need": None if current_end >= 9999999 else round(max(0.0, current_end - acc), 2),
            "tier_estimate_fee": round(cost, 2),
            "tier_cycle": f"{cycle_start} ~ {cycle_end}",
            "tier_records": records,
        }
