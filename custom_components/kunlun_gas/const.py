"""昆仑燃气集成常量。"""

DOMAIN = "kunlun_gas"

BASE_URL = "https://bol.grs.petrochina.com.cn"
USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 13; M2105K81C Build/TKQ1.221114.001; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/156.0.8078.79 "
    "Safari/537.36 XWEB/1560039 MMWEBSDK/20260902 MicroMessenger/8.0.80 "
    "WeChat/arm64 Weixin Android Tablet NetType/WIFI Language/zh_CN ABI/arm64"
)

DEFAULT_MDM_CODE = "9AK2"
DEFAULT_MDM_OU_ID = "131800"
DEFAULT_COOKIE = "X-Mdm-Code=9AK2"  # 请求 Cookie，可在配置里改成自己的
DEFAULT_SCAN_INTERVAL = 6  # 小时
DEFAULT_MONTHS = 24  # 月用气统计月数，接口每次最多 6 个月、总上限 24
DEFAULT_PAY_SIZE = 10  # 缴费记录条数
DAYS = 31  # 日用气只支持 10 或 31 天

CONF_MDM_CODE = "mdm_code"
CONF_MDM_OU_ID = "mdm_ou_id"
CONF_COOKIE = "cookie"
CONF_WX_CODE = "wx_code"
CONF_USER_CODE = "user_code"
CONF_BADGE_NUMBER = "badge_number"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_MONTHS = "months"
CONF_PAY_SIZE = "pay_size"
CONF_TOKEN = "token"
CONF_ACCESS_TOKEN = "access_token"
CONF_REFRESH_TOKEN = "refresh_token"
CONF_REFRESH_INTERVAL = "refresh_interval"
CONF_SKIP_HOURS = "skip_hours"

# 登录态相关
DEFAULT_REFRESH_INTERVAL = 1  # token 刷新间隔（小时），1~24
DEFAULT_SKIP_HOURS = "1,2,3,4,5,6"  # 这些小时内不刷新 token、不拉数据
CACHE_DIR = "kunlun_gas"  # 本地 JSON 缓存目录（相对 HA 配置目录）
DAILY_HISTORY_LIMIT = 120  # 本地保留的日用气历史天数（避免属性过大）
STATUS_OK = "成功"
STATUS_FAIL = "失败"


def parse_hours(value: object) -> set[int]:
    """把 '1,2,3' 解析成 {1,2,3}，忽略非法项。"""
    if value in (None, ""):
        return set()
    if isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        items = str(value).replace("，", ",").split(",")
    hours: set[int] = set()
    for item in items:
        text = str(item).strip()
        if not text:
            continue
        try:
            hour = int(text)
        except ValueError:
            continue
        if 0 <= hour <= 23:
            hours.add(hour)
    return hours
