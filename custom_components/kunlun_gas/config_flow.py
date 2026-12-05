"""昆仑燃气配置流程。"""
from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import selector

from .api import (
    KunlunGasApi,
    KunlunGasAuthError,
    KunlunGasConnectionError,
    KunlunGasError,
)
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
    CONF_SCAN_INTERVAL,
    CONF_SKIP_HOURS,
    CONF_TOKEN,
    CONF_USER_CODE,
    CONF_WX_CODE,
    DEFAULT_COOKIE,
    DEFAULT_MONTHS,
    DEFAULT_PAY_SIZE,
    DEFAULT_REFRESH_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SKIP_HOURS,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


def _scan_interval_selector() -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=1,
            max=48,
            step=1,
            mode=selector.NumberSelectorMode.BOX,
            unit_of_measurement="小时",
        )
    )


def _range_selector(low: int, high: int) -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=low,
            max=high,
            step=1,
            mode=selector.NumberSelectorMode.BOX,
        )
    )


def _hours_validator(value: str) -> str:
    """校验跳过小时列表：0~23 的数字，逗号分隔，允许留空。"""
    text = str(value).strip()
    if not text:
        return ""
    hours: set[int] = set()
    for part in text.replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if not part.isdigit():
            raise vol.Invalid("只能填 0-23 的数字，并用英文逗号分隔")
        hour = int(part)
        if hour > 23:
            raise vol.Invalid("小时必须在 0-23 之间")
        hours.add(hour)
    return ",".join(str(hour) for hour in sorted(hours))


class KunlunGasConfigFlow(ConfigFlow, domain=DOMAIN):
    """添加集成时填写燃气账户信息。"""

    VERSION = 1

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            wx_code = str(user_input.get(CONF_WX_CODE, "")).strip()
            refresh_token = str(user_input.get(CONF_REFRESH_TOKEN, "")).strip()
            access_token = str(user_input.get(CONF_ACCESS_TOKEN, "")).strip()
            mdm_code = str(user_input.get(CONF_MDM_CODE, "")).strip()
            mdm_ou_id = str(user_input.get(CONF_MDM_OU_ID, "")).strip()
            cookie = str(user_input.get(CONF_COOKIE, "")).strip()

            # 基础必填项
            for key, value in (
                (CONF_MDM_CODE, mdm_code),
                (CONF_MDM_OU_ID, mdm_ou_id),
                (CONF_COOKIE, cookie),
            ):
                if not value:
                    errors[key] = "required"

            # 新增规则：wx_code、refresh_token 至少要有一个
            if not wx_code and not refresh_token:
                errors["base"] = "auth_missing"

            if not errors:
                api = KunlunGasApi(
                    self.hass,
                    mdm_code=mdm_code,
                    mdm_ou_id=mdm_ou_id,
                    wx_code=wx_code,
                    cookie=cookie,
                    user_code=user_input.get(CONF_USER_CODE, ""),
                    badge_number=user_input.get(CONF_BADGE_NUMBER, ""),
                    access_token=access_token,
                    refresh_token=refresh_token,
                )
                try:
                    await api.async_fetch_all()
                except KunlunGasAuthError as err:
                    _LOGGER.warning("授权失败: %s", err)
                    errors["base"] = "invalid_auth"
                except KunlunGasConnectionError as err:
                    _LOGGER.warning("连接失败: %s", err)
                    errors["base"] = "cannot_connect"
                except KunlunGasError as err:
                    _LOGGER.warning("校验失败: %s", err)
                    errors["base"] = "unknown"
                else:
                    unique_id = api.open_id or f"{mdm_code}_{api.user_code}"
                    await self.async_set_unique_id(unique_id)
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title=api.user_code or mdm_code,
                        data={
                            **user_input,
                            CONF_WX_CODE: wx_code,
                            CONF_MDM_CODE: mdm_code,
                            CONF_MDM_OU_ID: mdm_ou_id,
                            CONF_COOKIE: cookie,
                            CONF_TOKEN: api.token or "",
                            CONF_ACCESS_TOKEN: api.access_token or "",
                            CONF_REFRESH_TOKEN: api.refresh_token or "",
                        },
                    )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_WX_CODE, default=""): str,
                    vol.Optional(CONF_REFRESH_TOKEN, default=""): str,
                    vol.Optional(CONF_ACCESS_TOKEN, default=""): str,
                    vol.Required(CONF_MDM_CODE, default=""): str,
                    vol.Required(CONF_MDM_OU_ID, default=""): str,
                    vol.Required(CONF_COOKIE, default=""): str,
                    vol.Optional(CONF_USER_CODE, default=""): str,
                    vol.Optional(CONF_BADGE_NUMBER, default=""): str,
                    vol.Optional(
                        CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL
                    ): _scan_interval_selector(),
                }
            ),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            api = KunlunGasApi(
                self.hass,
                mdm_code=entry.data[CONF_MDM_CODE],
                mdm_ou_id=entry.data[CONF_MDM_OU_ID],
                wx_code=user_input[CONF_WX_CODE],
                cookie=entry.data.get(CONF_COOKIE, DEFAULT_COOKIE),
                user_code=entry.data.get(CONF_USER_CODE, ""),
                badge_number=entry.data.get(CONF_BADGE_NUMBER, ""),
            )
            try:
                await api.async_fetch_all()
            except KunlunGasAuthError:
                errors["base"] = "invalid_auth"
            except KunlunGasConnectionError:
                errors["base"] = "cannot_connect"
            except KunlunGasError:
                errors["base"] = "unknown"
            else:
                self.hass.config_entries.async_update_entry(
                    entry,
                    data={
                        **entry.data,
                        CONF_WX_CODE: user_input[CONF_WX_CODE],
                        CONF_USER_CODE: api.user_code or entry.data.get(CONF_USER_CODE, ""),
                        CONF_BADGE_NUMBER: api.badge_number
                        or entry.data.get(CONF_BADGE_NUMBER, ""),
                        CONF_TOKEN: api.token or "",
                        CONF_ACCESS_TOKEN: api.access_token or "",
                        CONF_REFRESH_TOKEN: api.refresh_token or "",
                    },
                )
                return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_WX_CODE): str}),
            description_placeholders={CONF_USER_CODE: entry.data.get(CONF_USER_CODE, "-")},
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> KunlunGasOptionsFlow:
        try:
            return KunlunGasOptionsFlow()
        except TypeError:
            return KunlunGasOptionsFlow(config_entry)


class KunlunGasOptionsFlow(OptionsFlow):
    """修改刷新间隔、户号、表号、凭证。"""

    async def async_step_init(self, user_input=None) -> ConfigFlowResult:
        entry = self.config_entry
        errors: dict[str, str] = {}

        if user_input is not None:
            skip_raw = str(user_input.get(CONF_SKIP_HOURS, "")).strip()
            try:
                skip_hours = _hours_validator(skip_raw)
            except vol.Invalid:
                errors[CONF_SKIP_HOURS] = "invalid_hours"
            if not errors:
                new_data = dict(entry.data)
                wx_code = user_input.get(CONF_WX_CODE, "").strip()
                refresh_token = user_input.get(CONF_REFRESH_TOKEN, "").strip()
                access_token = user_input.get(CONF_ACCESS_TOKEN, "").strip()

                # 如果填入新 wx_code，清空旧凭证，走微信登录
                if wx_code:
                    new_data[CONF_WX_CODE] = wx_code
                    new_data[CONF_TOKEN] = ""
                    new_data[CONF_ACCESS_TOKEN] = ""
                    new_data[CONF_REFRESH_TOKEN] = ""
                else:
                    new_data[CONF_REFRESH_TOKEN] = refresh_token
                    new_data[CONF_ACCESS_TOKEN] = access_token

                new_data[CONF_USER_CODE] = user_input.get(CONF_USER_CODE, "")
                new_data[CONF_BADGE_NUMBER] = user_input.get(CONF_BADGE_NUMBER, "")
                new_data[CONF_COOKIE] = (
                    user_input.get(CONF_COOKIE, "").strip()
                    or entry.data.get(CONF_COOKIE, DEFAULT_COOKIE)
                )
                self.hass.config_entries.async_update_entry(entry, data=new_data)
                return self.async_create_entry(
                    title="",
                    data={
                        CONF_SCAN_INTERVAL: user_input[CONF_SCAN_INTERVAL],
                        CONF_MONTHS: user_input[CONF_MONTHS],
                        CONF_PAY_SIZE: user_input[CONF_PAY_SIZE],
                        CONF_REFRESH_INTERVAL: user_input[CONF_REFRESH_INTERVAL],
                        CONF_SKIP_HOURS: skip_hours,
                    },
                )

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_WX_CODE, default=entry.data.get(CONF_WX_CODE, "")): str,
                    vol.Optional(CONF_REFRESH_TOKEN, default=entry.data.get(CONF_REFRESH_TOKEN, "")): str,
                    vol.Optional(CONF_ACCESS_TOKEN, default=entry.data.get(CONF_ACCESS_TOKEN, "")): str,
                    vol.Optional(
                        CONF_USER_CODE, default=entry.data.get(CONF_USER_CODE, "")
                    ): str,
                    vol.Optional(
                        CONF_BADGE_NUMBER, default=entry.data.get(CONF_BADGE_NUMBER, "")
                    ): str,
                    vol.Optional(
                        CONF_COOKIE,
                        default=entry.data.get(CONF_COOKIE, DEFAULT_COOKIE),
                    ): str,
                    vol.Optional(
                        CONF_SCAN_INTERVAL,
                        default=entry.options.get(
                            CONF_SCAN_INTERVAL,
                            entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                        ),
                    ): _scan_interval_selector(),
                    vol.Optional(
                        CONF_MONTHS,
                        default=entry.options.get(
                            CONF_MONTHS, entry.data.get(CONF_MONTHS, DEFAULT_MONTHS)
                        ),
                    ): _range_selector(1, 24),
                    vol.Optional(
                        CONF_PAY_SIZE,
                        default=entry.options.get(
                            CONF_PAY_SIZE, entry.data.get(CONF_PAY_SIZE, DEFAULT_PAY_SIZE)
                        ),
                    ): _range_selector(1, 50),
                    vol.Optional(
                        CONF_REFRESH_INTERVAL,
                        default=entry.options.get(
                            CONF_REFRESH_INTERVAL,
                            entry.data.get(
                                CONF_REFRESH_INTERVAL, DEFAULT_REFRESH_INTERVAL
                            ),
                        ),
                    ): _range_selector(1, 24),
                    vol.Optional(
                        CONF_SKIP_HOURS,
                        default=entry.options.get(
                            CONF_SKIP_HOURS,
                            entry.data.get(CONF_SKIP_HOURS, DEFAULT_SKIP_HOURS),
                        ),
                    ): str,
                }
            ),
            description_placeholders={
                CONF_USER_CODE: entry.data.get(CONF_USER_CODE, "-"),
                CONF_MDM_CODE: entry.data.get(CONF_MDM_CODE, "-"),
            },
            errors=errors,
        )
