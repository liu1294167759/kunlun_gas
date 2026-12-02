#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
昆仑燃气（荆门）本地单文件版
=============================
功能：自动登录 → 用户信息 → 余额/欠费 → 阶梯气价 → 缴费记录 → 日用气 → 月用气
依赖：仅 Python 3 标准库，无需 pip 安装

使用：
    1. 修改下面【配置区】的 WX_CODE（从燃气 H5 链接里 ?code= 后面取）
    2. 运行：python kunlun_gas_local.py
    3. 也可以临时传：python kunlun_gas_local.py <新的code>（不用改文件）
    4. 测试 refreshToken 续期：python kunlun_gas_local.py --test-refresh
    5. 强制续期：python kunlun_gas_local.py --force

登录态优先级（都会打印有效期）：
    access_token(12h) → refreshToken(约180天) → token(48h) → 微信 code

接口限制（已做自动处理）：
    - 月用气：单次最多 6 个月，总范围最多 24 个月 → 脚本自动分段查询并合并
    - 日用气：只支持 10 天或 31 天 → 不合法时自动按 31 天
"""
import base64
import gzip
import json
import os
import sys
import time
import zlib
from datetime import datetime, timedelta, timezone
from urllib import error, request

# ============================== 配置区 ==============================
MDM_CODE = "9AK2"                 # 燃气公司编码（荆门）
MDM_OU_ID = "131800"              # 机构 ID
WX_CODE = ""                 # 微信授权 code，会过期；也可用命令行参数传入
REFRESH_TOKEN = ""                # refreshToken（约180天），首次授权后自动写入缓存
USER_CODE = ""                    # 户号，留空自动取
BADGE_NUMBER = ""                 # 表号，留空自动取
ACCOUNT_ID = ""                   # 账户ID，留空自动取
DAYS = 31                         # 日用气天数，只能是 10 或 31
MONTHS = 24                       # 月用气月数，1~24（接口每次最多 6 个月）
PAY_SIZE = 10                     # 缴费记录条数
TOKEN_FILE = "kunlun_gas_token.json"   # 登录态缓存文件，空字符串=不缓存
# ====================================================================

# 命令行参数
_ARGS = sys.argv[1:]
TEST_REFRESH = "--test-refresh" in _ARGS
FORCE_REFRESH = "--force" in _ARGS
_CODES = [arg for arg in _ARGS if not arg.startswith("--")]
if _CODES:
    WX_CODE = _CODES[0]

# 参数兜底
if DAYS not in (10, 31):
    DAYS = 31
MONTHS = max(1, min(24, MONTHS))

BASE_URL = "https://bol.grs.petrochina.com.cn"
USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 13; M2105K81C Build/TKQ1.221114.001; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/156.0.8078.79 "
    "Safari/537.36 XWEB/1560039 MMWEBSDK/20260902 MicroMessenger/8.0.80 "
    "WeChat/arm64 Weixin Android Tablet NetType/WIFI Language/zh_CN ABI/arm64"
)
BJ_TZ = timezone(timedelta(hours=8))
TIMEOUT = 30

TOKEN = ""          # 用户 token（48h），登录后自动填充
ACCESS_TOKEN = ""   # 业务 access_token（12h），登录后自动填充


class GasError(Exception):
    """业务异常。"""


class AuthError(GasError):
    """登录态问题。"""


def log(*args):
    print("[%s]" % datetime.now(BJ_TZ).strftime("%H:%M:%S"), *args, flush=True)


# ------------------------------------------------------------------ HTTP
def http(method, path, body=None, headers=None, referer="/retail/h5/"):
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")

    hdrs = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "X-Requested-With": "com.tencent.mm",
        "Origin": BASE_URL,
        "Accept-Encoding": "gzip, deflate",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Cookie": "X-Mdm-Code=%s" % MDM_CODE,
        "Referer": BASE_URL + referer,
    }
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    if headers:
        hdrs.update(headers)

    req = request.Request(BASE_URL + path, data=data, headers=hdrs, method=method)
    try:
        with request.urlopen(req, timeout=TIMEOUT) as resp:
            raw, status, resp_headers = resp.read(), resp.status, dict(resp.headers)
    except error.HTTPError as exc:
        raw, status, resp_headers = exc.read(), exc.code, dict(exc.headers)
    except error.URLError as exc:
        raise GasError("网络异常: %s" % exc.reason) from exc

    encoding = str(resp_headers.get("Content-Encoding", "")).lower()
    try:
        if "gzip" in encoding:
            raw = gzip.decompress(raw)
        elif "deflate" in encoding:
            raw = zlib.decompress(raw)
    except OSError:
        pass

    text = raw.decode("utf-8", errors="replace")
    try:
        payload = json.loads(text)
    except ValueError:
        payload = None
    return status, payload, text


def extract(status, payload, text, label):
    if payload is None:
        raise GasError("%s 返回异常(HTTP %s): %s" % (label, status, text[:150]))
    if payload.get("code") in (200, 1) or payload.get("success") is True:
        return payload.get("data", payload)
    message = payload.get("message") or payload.get("msg") or str(payload)[:150]
    if label == "微信授权" or status in (401, 403):
        raise AuthError(
            "%s 失败: %s —— WX_CODE 无效或已过期，请重新在微信里打开燃气页面，"
            "复制链接里 ?code= 后面到 & 之前的那串" % (label, message)
        )
    raise GasError("%s 失败: %s" % (label, message))


def jwt_exp(token):
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        return json.loads(base64.urlsafe_b64decode(part)).get("exp")
    except (IndexError, ValueError):
        return None


# ------------------------------------------------------------------ 登录
# ------------------------------------------------------------------ 登录态缓存
def state_path():
    """缓存文件路径，相对路径按脚本所在目录解析。"""
    if not TOKEN_FILE:
        return ""
    if os.path.isabs(TOKEN_FILE):
        return TOKEN_FILE
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), TOKEN_FILE)


def load_state():
    global TOKEN, ACCESS_TOKEN, REFRESH_TOKEN
    path = state_path()
    if not path or not os.path.exists(path):
        return
    try:
        with open(path, encoding="utf-8") as fp:
            data = json.load(fp)
    except (OSError, ValueError):
        return
    TOKEN = data.get("token") or ""
    REFRESH_TOKEN = data.get("refresh_token") or ""
    ACCESS_TOKEN = data.get("access_token") or ""


def save_state():
    path = state_path()
    if not path:
        return
    try:
        with open(path, "w", encoding="utf-8") as fp:
            json.dump({
                "token": TOKEN,
                "refresh_token": REFRESH_TOKEN,
                "access_token": ACCESS_TOKEN,
                "token_exp": jwt_exp(TOKEN),
                "refresh_exp": jwt_exp(REFRESH_TOKEN),
                "access_exp": jwt_exp(ACCESS_TOKEN),
                "updateTime": datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S"),
            }, fp, ensure_ascii=False, indent=2)
    except OSError as exc:
        log("登录态缓存写入失败: %s" % exc)


def show_tokens():
    log("  token        : %s" % (TOKEN or "-"))
    log("  token 过期   : %s" % fmt_ts(jwt_exp(TOKEN)))
    log("  refreshToken : %s" % (REFRESH_TOKEN or "-"))
    log("  refresh 过期 : %s" % fmt_ts(jwt_exp(REFRESH_TOKEN)))
    log("  access_token : %s" % (ACCESS_TOKEN or "-"))
    log("  access 过期  : %s" % fmt_ts(jwt_exp(ACCESS_TOKEN)))


def refresh_user_token(refresh_token):
    """用 refreshToken 换新 token（48h）和新 refreshToken（约180天）。"""
    status, payload, text = http(
        "POST",
        "/api/v1/open/user/refreshToken",
        {"refresh_token": refresh_token},
        referer="/h5/",
    )
    if not isinstance(payload, dict) or payload.get("code") != 1:
        message = payload.get("message") if isinstance(payload, dict) else text[:150]
        raise GasError("refreshToken 续期失败: %s" % (message or text[:150]))
    data = payload.get("data") or {}
    token = data.get("token")
    if not token:
        raise GasError("refreshToken 续期未返回 token")
    return token, data.get("refreshToken") or refresh_token


def sso_login(token):
    """用 user token 换 12 小时的 access_token。"""
    global ACCESS_TOKEN
    status, payload, text = http(
        "POST",
        "/api/v1/open/crossAuth/generateAuthCode",
        {"targetSystem": "gas-hall-v2", "targetPath": ""},
        headers={"token": token},
        referer="/h5/",
    )
    auth = extract(status, payload, text, "生成 authCode")

    status, payload, text = http(
        "POST",
        "/retail/hallauth/hallAuth/ssoLogin",
        {"authCode": auth.get("authCode"), "mdmCode": MDM_CODE},
    )
    result = extract(status, payload, text, "SSO 登录")
    ACCESS_TOKEN = result.get("access_token")
    if not ACCESS_TOKEN:
        raise AuthError("SSO 登录未返回 access_token")
    log("  access_token 有效至 %s" % fmt_ts(jwt_exp(ACCESS_TOKEN)))


# ------------------------------------------------------------------ 登录
def login(force=False):
    """四级复用：access_token → refreshToken → user token → 微信 code。"""
    global TOKEN, ACCESS_TOKEN, REFRESH_TOKEN
    now = int(time.time())

    if not force and ACCESS_TOKEN and (jwt_exp(ACCESS_TOKEN) or 0) > now + 60:
        log("使用缓存的 access_token（有效至 %s）" % fmt_ts(jwt_exp(ACCESS_TOKEN)))
        return

    if REFRESH_TOKEN and (jwt_exp(REFRESH_TOKEN) or 0) > now:
        try:
            log("用 refreshToken 续期 token ...")
            TOKEN, REFRESH_TOKEN = refresh_user_token(REFRESH_TOKEN)
            sso_login(TOKEN)
            save_state()
            log("  refreshToken 续期成功")
            show_tokens()
            return
        except AuthError:
            raise
        except GasError as exc:
            log("  refreshToken 续期失败（%s），继续降级" % exc)
            REFRESH_TOKEN = ""

    if TOKEN and (jwt_exp(TOKEN) or 0) > now + 60:
        try:
            log("用缓存的 user token 续期 access_token ...")
            sso_login(TOKEN)
            save_state()
            return
        except AuthError:
            raise
        except GasError as exc:
            log("  缓存 token 续期失败（%s），改用 WX_CODE 重新登录" % exc)
            TOKEN = ""

    log("登录中 ...")
    if not WX_CODE:
        raise AuthError("本地缓存已失效，且未填写 WX_CODE，请重新复制 H5 链接里的 ?code=")
    status, payload, text = http(
        "POST",
        "/api/v1/open/wechat/userAuthorization",
        {"cid": "99999", "code": WX_CODE, "unionFlag": "GZH"},
        referer="/h5/",
    )
    data = extract(status, payload, text, "微信授权")
    token = data.get("token")
    if not token:
        raise AuthError("微信授权未返回 token，WX_CODE 可能已过期")
    TOKEN = token
    REFRESH_TOKEN = data.get("refreshToken") or REFRESH_TOKEN
    log("  微信授权成功，openId=%s" % data.get("openId"))
    sso_login(TOKEN)
    save_state()
    show_tokens()


def call(method, path, body=None, label=""):
    global ACCESS_TOKEN
    headers = {"Authorization": "Bearer %s" % ACCESS_TOKEN} if ACCESS_TOKEN else {}
    status, payload, text = http(method, path, body, headers)
    if status in (401, 403):
        log("%s 鉴权失败，重新登录 ..." % label)
        ACCESS_TOKEN = ""
        login()
        headers = {"Authorization": "Bearer %s" % ACCESS_TOKEN}
        status, payload, text = http(method, path, body, headers)
    return extract(status, payload, text, label)


# ------------------------------------------------------------------ 时间工具
def month_index(year, month):
    return year * 12 + (month - 1)


def split_month(index):
    return divmod(index, 12)


def month_text(index):
    year, month = split_month(index)
    return "%04d-%02d" % (year, month + 1)


# ------------------------------------------------------------------ 数据
def fetch_monthly(customer_code, badge, end_index):
    """月用气：接口单次最多 6 个月，这里按 6 个月分段合并。"""
    first_index = end_index - MONTHS + 1
    merged = {}
    chunk_start = first_index
    while chunk_start <= end_index:
        chunk_end = min(chunk_start + 5, end_index)
        rows = call(
            "POST",
            "/retail/hall/close/smartMeterGasRecords/smartMeterGasMonthsRecords",
            {
                "mdmCode": MDM_CODE,
                "pageNumber": 1,
                "pageSize": 99999,
                "badgeNumber": badge,
                "customerCode": customer_code,
                "startMonth": month_text(chunk_start),
                "endMonth": month_text(chunk_end),
            },
            label="月用气 %s~%s" % (month_text(chunk_start), month_text(chunk_end)),
        ) or []
        for row in rows:
            if isinstance(row, dict):
                merged[row.get("gasYearMonth")] = row
        chunk_start = chunk_end + 1

    return [merged[key] for key in sorted(merged)]


def fetch_tiers(account_id):
    return call(
        "GET",
        "/retail/hall/close/smartMeterGasRecords/getCalculateBillLine?accountId=%s" % account_id,
        label="阶梯信息",
    ) or {}


def fetch_payments(account_id):
    data = call(
        "GET",
        "/retail/hall/close/recharge/getRechargeList?accountId=%s&mdmCode=%s&pageNum=1&pageSize=%s"
        % (account_id, MDM_OU_ID, PAY_SIZE),
        label="缴费记录",
    ) or {}
    return data


def fetch_all():
    login()
    bind = {}
    try:
        bind = call(
            "GET",
            "/retail/hall/close/userCodeBind/getDefaultUserCode?mdmOuId=%s" % MDM_OU_ID,
            label="默认户号",
        ) or {}
    except AuthError:
        raise
    except GasError as exc:
        log("  获取绑定户号失败: %s" % exc)

    customer_code = USER_CODE or bind.get("customerCode") or ""
    badge = BADGE_NUMBER or bind.get("badgeMnb") or ""
    account_id = ACCOUNT_ID or str(bind.get("accountId") or "")
    if not customer_code:
        raise GasError("未获取到户号，请在文件顶部填写 USER_CODE")

    debt = call(
        "GET",
        "/retail/preservice/gasFeePay/getDebt4Wsyyt?userCode=%s&mdmCode=%s"
        % (customer_code, MDM_CODE),
        label="余额信息",
    ) or {}
    account_id = account_id or str(debt.get("accountId") or "")

    today = datetime.now(BJ_TZ).date()
    daily, monthly, tiers, payments = [], [], {}, {}

    if badge:
        daily = call(
            "POST",
            "/retail/hall/close/smartMeterGasRecords/smartMeterGasDaysRecords",
            {
                "mdmCode": MDM_CODE,
                "pageNumber": 1,
                "pageSize": 99999,
                "badgeNumber": badge,
                "customerCode": customer_code,
                "beginDate": (today - timedelta(days=DAYS)).strftime("%Y-%m-%d"),
                "endDate": today.strftime("%Y-%m-%d"),
            },
            label="日用气",
        ) or []
        monthly = fetch_monthly(customer_code, badge, month_index(today.year, today.month))
    else:
        log("  未获取到表号，跳过用气记录")

    if account_id:
        try:
            tiers = fetch_tiers(account_id)
        except AuthError:
            raise
        except GasError as exc:
            log("  阶梯信息获取失败: %s" % exc)
        try:
            payments = fetch_payments(account_id)
        except AuthError:
            raise
        except GasError as exc:
            log("  缴费记录获取失败: %s" % exc)
    else:
        log("  未获取到账户ID，跳过阶梯与缴费记录")

    return {
        "bind": bind,
        "debt": debt,
        "user_code": customer_code,
        "badge": badge,
        "account_id": account_id,
        "daily": [r for r in daily if isinstance(r, dict)],
        "monthly": [r for r in monthly if isinstance(r, dict)],
        "tiers": tiers,
        "payments": payments,
        "begin": today - timedelta(days=DAYS),
        "end": today,
        "month_begin": month_text(month_index(today.year, today.month) - MONTHS + 1),
    }


# ------------------------------------------------------------------ 输出
def width(text):
    return sum(2 if ord(ch) > 127 else 1 for ch in str(text))


def print_table(title, columns, rows):
    print("")
    print("---- %s ----" % title)
    if not rows:
        print("无记录")
        return
    widths = []
    for key, name in columns:
        w = width(name)
        for row in rows:
            w = max(w, width(row.get(key, "")))
        widths.append(w)

    def pad(text, w):
        text = str(text)
        return text + " " * (w - width(text))

    print(" | ".join(pad(name, w) for (_, name), w in zip(columns, widths)))
    print("-+-".join("-" * w for w in widths))
    for row in rows:
        print(" | ".join(pad(row.get(key, ""), w) for (key, _), w in zip(columns, widths)))


def to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def fmt_money(value):
    try:
        return "%.2f" % float(value)
    except (TypeError, ValueError):
        return "-"


def normalize(items):
    rows = []
    for item in items:
        rows.append({
            "date": item.get("gasYearMonth") or "-",
            "volume": item.get("gasVolume") if item.get("gasVolume") not in (None, "") else "-",
            "reading": item.get("gasFeeOrReading") if item.get("gasFeeOrReading") not in (None, "") else "-",
            "charge": item.get("dayLastChargeTime") or "-",
        })
    return rows


def normalize_payments(rows):
    result = []
    for item in rows or []:
        amount = item.get("amount")
        if amount in (None, ""):
            amount = item.get("billAmount")
        result.append({
            "time": item.get("createTime") or "-",
            "amount": fmt_money(amount) if amount not in (None, "") else "-",
            "status": item.get("payStatus_dictText") or "-",
            "method": item.get("paymentType_dictText") or item.get("paySource_dictText") or "-",
            "type": item.get("payType_dictText") or "-",
        })
    return result


def fmt_ts(ts):
    if not ts:
        return "-"
    return datetime.fromtimestamp(int(ts), BJ_TZ).strftime("%Y-%m-%d %H:%M:%S")


def show_tiers(tiers):
    lines = tiers.get("billCalculationLineDtoList") or []
    if not lines:
        print("")
        print("---- 阶梯气价 ----")
        print("无数据")
        return

    acc = to_float(tiers.get("accVolume"))
    lines = sorted(lines, key=lambda x: x.get("billBillingSort") or 0)

    current = lines[-1]
    for item in lines:
        if acc < to_float(item.get("endVolume")):
            current = item
            break

    cycle_start = (lines[0].get("currentCycleStartTime") or "")[:10]
    cycle_end = (lines[0].get("currentCycleEndTime") or "")[:10]

    rows = []
    for item in lines:
        begin = to_float(item.get("beginVolume"))
        end = to_float(item.get("endVolume"))
        unlimited = end >= 9999999
        remain = max(0.0, end - max(begin, acc)) if not unlimited else None
        rows.append({
            "name": item.get("rateItemName") or "-",
            "price": fmt_money(item.get("price")),
            "range": ("%g 以上" % begin) if unlimited else ("%g - %g" % (begin, end)),
            "remain": "不限" if unlimited else "%.2f" % remain,
        })

    # 按阶梯累进估算年度气费
    cost = 0.0
    for item in lines:
        begin = to_float(item.get("beginVolume"))
        end = to_float(item.get("endVolume"))
        price = to_float(item.get("price"))
        used = min(acc, end) - begin
        if used > 0:
            cost += used * price

    current_end = to_float(current.get("endVolume"))
    print("")
    print("---- 阶梯气价（%s ~ %s） ----" % (cycle_start or "-", cycle_end or "-"))
    print("年度累计用量: %.2f 方    当前阶梯: %s" % (acc, current.get("rateItemName") or "-"))
    if current_end < 9999999:
        print("本阶梯单价: %s 元/方    进入下一阶梯还需: %.2f 方"
              % (fmt_money(current.get("price")), max(0.0, current_end - acc)))
    print("按阶梯累进估算年度气费: %.2f 元" % cost)
    print_table("阶梯明细", [
        ("name", "阶梯"),
        ("price", "单价(元/方)"),
        ("range", "年度用量区间"),
        ("remain", "本阶梯剩余(方)"),
    ], rows)


def show(result):
    debt = result["debt"]
    bind = result["bind"]
    daily_rows = normalize([r for r in result["daily"] if r.get("gasVolume") not in (None, "")])
    monthly_rows = normalize([r for r in result["monthly"] if r.get("gasVolume") not in (None, "")])

    payments = result["payments"] or {}
    pay_rows = normalize_payments(payments.get("rows"))

    print("")
    print("================ 昆仑燃气 · 账户信息 ================")
    print("户号        : %s" % (debt.get("userCode") or result["user_code"]))
    print("户名        : %s" % (debt.get("customerName") or bind.get("name") or "-"))
    print("地址        : %s" % (debt.get("address") or bind.get("address") or "-"))
    print("表号        : %s    表类型: %s" % (
        result["badge"] or "-", debt.get("meterTypeDesc") or bind.get("meterType_dictText") or "-"))
    print("账户ID      : %s" % (result["account_id"] or "-"))
    print("应收气费    : %s 元    欠费: %s 元    远传表余额: %s" % (
        debt.get("gasFee", "-"), debt.get("oweAmount", "-"), debt.get("remoteMeterBalance", "-")))
    print("上次读数    : %s    表具通讯: %s" % (
        debt.get("readingLastTime", "-"), debt.get("remoteMeterLastCommunicationTime", "-")))
    print("===================================================")

    show_tiers(result["tiers"])

    if pay_rows:
        print_table("缴费记录（共 %s 条，展示 %d 条）" % (payments.get("total", len(pay_rows)), len(pay_rows)), [
            ("time", "缴费时间"),
            ("amount", "金额(元)"),
            ("status", "状态"),
            ("method", "支付方式"),
            ("type", "类型"),
        ], pay_rows)
    else:
        print("")
        print("---- 缴费记录 ----")
        print("无记录")

    print_table("日用气记录（最近 %d 天）" % DAYS, [
        ("date", "日期"),
        ("volume", "用气量(方)"),
        ("reading", "累计读数"),
        ("charge", "最近缴费时间"),
    ], daily_rows)

    print_table("月用气记录（最近 %d 个月，%s 起）" % (MONTHS, result["month_begin"]), [
        ("date", "月份"),
        ("volume", "用气量(方)"),
        ("reading", "累计读数"),
        ("charge", "最近缴费时间"),
    ], monthly_rows)

    valid_daily = [r for r in result["daily"] if r.get("gasVolume") not in (None, "")]
    valid_monthly = [r for r in result["monthly"] if r.get("gasVolume") not in (None, "")]
    print("")
    print("日用气合计: %.2f 方（有效 %d 天）    月用气合计: %.2f 方（有效 %d 个月）" % (
        sum(to_float(r.get("gasVolume")) for r in valid_daily), len(valid_daily),
        sum(to_float(r.get("gasVolume")) for r in valid_monthly), len(valid_monthly)))


def test_refresh():
    """测试 refreshToken 续期，并用新 token 发一次业务请求。"""
    global TOKEN, REFRESH_TOKEN
    if not REFRESH_TOKEN:
        raise AuthError(
            "没有可用的 refreshToken：请先运行一次 python kunlun_gas_local.py <code> 完成授权"
        )

    print("")
    print("=== refreshToken 续期测试 ===")
    log("续期前的登录态：")
    show_tokens()

    log("调用 /api/v1/open/user/refreshToken ...")
    new_token, new_refresh = refresh_user_token(REFRESH_TOKEN)
    TOKEN, REFRESH_TOKEN = new_token, new_refresh
    save_state()
    log("续期成功，新的登录态：")
    show_tokens()

    log("用新 token 换 access_token ...")
    sso_login(TOKEN)
    save_state()
    log("用新 access_token 发验证请求 ...")
    data = call(
        "GET",
        "/retail/hall/close/userCodeBind/getDefaultUserCode?mdmOuId=%s" % MDM_OU_ID,
        label="验证请求",
    ) or {}
    print("")
    print("验证请求成功：户号=%s  户名=%s" % (data.get("customerCode"), data.get("name")))
    print("refreshToken 续期功能正常")


def main():
    load_state()
    if TEST_REFRESH:
        test_refresh()
        return
    result = fetch_all()
    show(result)
    if state_path():
        print("")
        print("登录态已缓存到 %s，12 小时内再运行无需重新授权。" % state_path())


if __name__ == "__main__":
    try:
        main()
    except AuthError as exc:
        print("授权失败:", exc)
        if not TEST_REFRESH:
            print("请重新复制 H5 链接里的 ?code= 值，更新文件顶部的 WX_CODE")
        sys.exit(1)
    except GasError as exc:
        print("执行失败:", exc)
        sys.exit(1)
