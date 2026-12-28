"""外資盤前／盤後報告 — 系統設定與常數。"""

from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Taipei")

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "reports.db"
STATIC_DIR = BASE_DIR / "static"

# 規格啟用日
FX_EFFECTIVE_DATE = "2026-12-15"    # 盤後新台幣匯率多空起始日（不回補 12/14 以前）
TUMD_EFFECTIVE_DATE = "2026-12-24"  # 盤前優分析 TUMD 三項起始日（不回補 12/24 以前）

# 資料來源 URL（依規格第四節，不改走期交所 OpenAPI）
TAIFEX_DAY_URL = "https://www.taifex.com.tw/cht/3/futContractsDate"
TAIFEX_AH_URL = "https://www.taifex.com.tw/cht/3/futContractsDateAh"
TAIFEX_DAILY_REPORT_URL = "https://www.taifex.com.tw/cht/3/futDailyMarketReport"
TWSE_BFI82U_URL = "https://www.twse.com.tw/rwd/zh/fund/BFI82U"
TWSE_MI_INDEX_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
TWSE_MIS_OTC_URL = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch=otc_o00.tw&json=1&delay=0"
YAHOO_TSM_URL = "https://query1.finance.yahoo.com/v8/finance/chart/TSM"
CBC_FX_URL = "https://www.cbc.gov.tw/tw/lp-645-1.html"
CBC_FX_PAGE_URL = "https://www.cbc.gov.tw/tw/lp-645-1-{page}-60.html"

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# 盤後退避爬取間隔（台北時間，秒數）
# 14:55–15:10 每 1 分鐘、15:10–16:00 每 5 分鐘、16:00–18:00 每 15 分鐘、18:00–21:30 每 30 分鐘
BACKOFF_WINDOWS = [
    ((14, 55), (15, 10), 60),
    ((15, 10), (16, 0), 300),
    ((16, 0), (18, 0), 900),
    ((18, 0), (21, 30), 1800),
]

# 新台幣匯率爬取時窗（台北時間）：17:30–23:30 每 30 分鐘
FX_WINDOW_START = (17, 30)
FX_WINDOW_END = (23, 30)
FX_POLL_INTERVAL_SECONDS = 1800

WEEKDAY_ZH = ["一", "二", "三", "四", "五", "六", "日"]

# 台股休市日（可視需要擴充；週六週日自動視為非交易日）
TW_MARKET_HOLIDAYS: set[str] = {
    "2026-01-01",
    "2026-02-12", "2026-02-13", "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19", "2026-02-20",
    "2026-02-27",
    "2026-04-03", "2026-04-06",
    "2026-05-01",
    "2026-06-19",
    "2026-09-25",
    "2026-10-09",
    "2026-12-25",  # 行憲紀念日
}
