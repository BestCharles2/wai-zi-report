"""外資盤前／盤後報告 — 外部資料來源抓取與解析器。

嚴格遵守規格第四節：
- 期交所夜盤／日盤：使用查詢頁 POST 表單解析表格（不改走 OpenAPI）。
- 證交所現貨：BFI82U JSON API（核對回傳 date 等於查詢日）。
- 台積電 ADR：Yahoo Finance TSM 美股正常盤收盤漲跌幅（不用盤後價）。
- 新台幣匯率：中央銀行「新臺幣/美元 銀行間收盤匯率」。
- TUMD 收盤價：證交所 MI_INDEX、期交所 futDailyMarketReport 近月一般時段、mis.twse.com.tw otc_o00 昨收。
- 遇到 429／限流／封鎖立即拋出 RateLimitError，不繞過。
"""

from __future__ import annotations

import datetime as dt
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any

from config import (
    CBC_FX_PAGE_URL,
    CBC_FX_URL,
    TAIFEX_AH_URL,
    TAIFEX_DAILY_REPORT_URL,
    TAIFEX_DAY_URL,
    TWSE_BFI82U_URL,
    TWSE_MI_INDEX_URL,
    TWSE_MIS_OTC_URL,
    USER_AGENT,
    YAHOO_TSM_URL,
)


class RateLimitError(RuntimeError):
    """來源回覆 429、限流或封鎖時拋出。"""


class SourceParseError(RuntimeError):
    """來源回應異常或尚未更新。"""


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_tr = False
        self.in_cell = False
        self.rows: list[list[str]] = []
        self._row: list[str] = []
        self._cell: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self.in_tr = True
            self._row = []
        elif tag in ("td", "th") and self.in_tr:
            self.in_cell = True
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self.in_cell:
            self.in_cell = False
            self._row.append(" ".join("".join(self._cell).split()))
        elif tag == "tr" and self.in_tr:
            self.in_tr = False
            if self._row:
                self.rows.append(self._row)

    def handle_data(self, data: str) -> None:
        if self.in_cell:
            self._cell.append(data)


def _http_get(url: str, timeout: int = 15, extra_headers: dict[str, str] | None = None) -> bytes:
    headers = {"User-Agent": USER_AGENT, "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8"}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        if e.code in (429, 403):
            raise RateLimitError(f"來源限流或封鎖 (HTTP {e.code}): {url}") from e
        raise SourceParseError(f"HTTP {e.code}: {url}") from e


def _http_post(url: str, data: dict[str, str], timeout: int = 15) -> bytes:
    body = urllib.parse.urlencode(data).encode("utf-8")
    headers = {
        "User-Agent": USER_AGENT,
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
    }
    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        if e.code in (429, 403):
            raise RateLimitError(f"來源限流或封鎖 (HTTP {e.code}): {url}") from e
        raise SourceParseError(f"HTTP {e.code}: {url}") from e


def _to_int(s: str) -> int:
    return int(s.replace(",", "").replace(" ", "").strip())


def _to_float(s: str) -> float:
    return float(s.replace(",", "").replace(" ", "").strip())


def _parse_taifex_contracts(html: str, expected_date: str, is_night: bool) -> dict[str, Any] | None:
    """解析期交所三大法人各期貨契約表格，回傳 TX/MTX/TMF 外資口數。
    若頁面日期不符或查無資料，回傳 None。
    """
    exp_slash = expected_date.replace("-", "/")
    # 檢查頁面查詢日期
    m = re.search(r"日期\s*[：:]?\s*(\d{4}/\d{2}/\d{2})", html)
    if not m or m.group(1) != exp_slash:
        return None
    if "查無資料" in html:
        return None

    parser = _TableParser()
    parser.feed(html)

    name_map = {
        "臺股期貨": "TX",
        "小型臺指期貨": "MTX",
        "微型臺指期貨": "TMF",
    }

    trade_net: dict[str, int] = {}
    open_net: dict[str, int] = {}
    cur_key: str | None = None

    for row in parser.rows:
        if not row:
            continue
        # 契約起始列：['1', '臺股期貨', '自營商', ...] 或 ['臺股期貨', '自營商', ...]
        for idx in (0, 1):
            if idx < len(row) and row[idx] in name_map:
                cur_key = name_map[row[idx]]
                break
        if cur_key and "外資" in row[0]:
            # 夜盤欄位：['外資', 多方口數, 多方金額, 空方口數, 空方金額, 多空淨額口數, 多空淨額金額] (共7欄)
            # 日盤欄位：再加上 未平倉多方(口數,金額), 未平倉空方(口數,金額), 未平倉淨額(口數,金額) (共13欄)
            if len(row) >= 7:
                trade_net[cur_key] = _to_int(row[5])
            if not is_night and len(row) >= 13:
                open_net[cur_key] = _to_int(row[11])
            cur_key = None

    if len(trade_net) < 3:
        return None
    if not is_night and len(open_net) < 3:
        return None

    result: dict[str, Any] = {
        "date": expected_date,
        "trade_net": trade_net,
    }
    if not is_night:
        result["open_net"] = open_net
    return result


def fetch_taifex_night(report_date: str) -> dict[str, Any] | None:
    """抓取期交所夜盤 TX/MTX/TMF 外資交易淨額（以歸屬日期查詢）。"""
    qdate = report_date.replace("-", "/")
    html = _http_post(
        TAIFEX_AH_URL,
        {"queryType": "1", "doQuery": "1", "queryDate": qdate},
    ).decode("utf-8", errors="replace")
    return _parse_taifex_contracts(html, report_date, is_night=True)


def fetch_taifex_day(report_date: str) -> dict[str, Any] | None:
    """抓取期交所日盤表（夜盤+日盤合計交易淨額與未平倉餘額淨額）。"""
    qdate = report_date.replace("-", "/")
    html = _http_post(
        TAIFEX_DAY_URL,
        {"queryType": "1", "doQuery": "1", "queryDate": qdate},
    ).decode("utf-8", errors="replace")
    return _parse_taifex_contracts(html, report_date, is_night=False)


def fetch_twse_spot(report_date: str) -> dict[str, Any] | None:
    """抓取證交所 BFI82U 外資及陸資（不含外資自營商）買賣差額。
    核對回傳 date == YYYYMMDD。
    """
    ymd = report_date.replace("-", "")
    url = f"{TWSE_BFI82U_URL}?dayDate={ymd}&type=day&response=json"
    raw = _http_get(url).decode("utf-8", errors="replace")
    data = json.loads(raw)
    if data.get("stat") != "OK" or data.get("date") != ymd:
        return None
    for row in data.get("data", []):
        name = str(row[0]).replace(" ", "")
        if "外資及陸資(不含外資自營商)" in name or "外資及陸資（不含外資自營商）" in name:
            diff_yuan = _to_int(str(row[3]))
            amount_yi = round(diff_yuan / 100_000_000.0, 2)
            return {
                "date": report_date,
                "diff_yuan": diff_yuan,
                "amount_yi": amount_yi,
            }
    return None


def fetch_tsm_adr(before_or_on: str | None = None) -> dict[str, Any] | None:
    """抓取 Yahoo Finance TSM 最新美股正常盤收盤漲跌幅（不用盤後價）。
    若指定 before_or_on (YYYY-MM-DD)，取該日期（美股收盤日）以前最近兩個交易日計算。
    """
    url = f"{YAHOO_TSM_URL}?interval=1d&range=1mo"
    raw = _http_get(url).decode("utf-8", errors="replace")
    payload = json.loads(raw)
    results = payload.get("chart", {}).get("result") or []
    if not results:
        return None
    res = results[0]
    timestamps = res.get("timestamp") or []
    closes = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
    bars: list[tuple[str, float]] = []
    # Yahoo daily bars are stamped at US market open (e.g. 14:30 UTC), so UTC date == US trading date
    for ts, c in zip(timestamps, closes):
        if c is None:
            continue
        d_str = dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d")
        if before_or_on and d_str > before_or_on:
            continue
        if bars and bars[-1][0] == d_str:
            bars[-1] = (d_str, float(c))
        else:
            bars.append((d_str, float(c)))
    if len(bars) < 2:
        return None
    prev_date, prev_close = bars[-2]
    last_date, last_close = bars[-1]
    pct = round((last_close - prev_close) / prev_close * 100.0, 2)
    return {
        "date": last_date,
        "prev_date": prev_date,
        "close": round(last_close, 2),
        "prev_close": round(prev_close, 2),
        "pct": pct,
    }


def _parse_cbc_html(html: str) -> list[tuple[str, float]]:
    parser = _TableParser()
    parser.feed(html)
    out: list[tuple[str, float]] = []
    for row in parser.rows:
        if len(row) >= 2 and re.fullmatch(r"\d{4}/\d{2}/\d{2}", row[0]):
            try:
                rate = _to_float(row[1])
                out.append((row[0].replace("/", "-"), round(rate, 3)))
            except ValueError:
                continue
    return out


def fetch_cbc_fx_latest() -> list[tuple[str, float]]:
    """抓取中央銀行首頁最新新台幣對美元銀行間收盤匯率（近約 20 營業日）。"""
    html = _http_get(CBC_FX_URL).decode("utf-8", errors="replace")
    return _parse_cbc_html(html)


def fetch_cbc_fx_history(pages: int = 3) -> list[tuple[str, float]]:
    """抓取中央銀行銀行間收盤匯率歷史資料（每頁 60 筆，3 頁約 9 個月，足以涵蓋半年走勢）。"""
    all_rows: dict[str, float] = {}
    for p in range(1, pages + 1):
        url = CBC_FX_PAGE_URL.format(page=p)
        html = _http_get(url).decode("utf-8", errors="replace")
        rows = _parse_cbc_html(html)
        if not rows:
            break
        for d_str, rate in rows:
            all_rows[d_str] = rate
    return sorted(all_rows.items(), key=lambda x: x[0])


def fetch_taiex_close(data_date: str) -> float | None:
    """證交所官方 MI_INDEX「發行量加權股價指數」收盤指數。"""
    ymd = data_date.replace("-", "")
    url = f"{TWSE_MI_INDEX_URL}?date={ymd}&type=IND&response=json"
    data = json.loads(_http_get(url).decode("utf-8", errors="replace"))
    if data.get("stat") != "OK":
        return None
    for tbl in data.get("tables", []):
        for row in tbl.get("data", []):
            if row and "發行量加權股價指數" in str(row[0]):
                return _to_float(str(row[1]))
    return None


def fetch_txf_day_close(data_date: str) -> float | None:
    """期交所官方 futDailyMarketReport 近月合約一般交易時段 Last（非結算價）。"""
    qdate = data_date.replace("-", "/")
    html = _http_post(
        TAIFEX_DAILY_REPORT_URL,
        {"queryType": "2", "marketCode": "0", "dateaddcnt": "", "commodity_id": "TX", "queryDate": qdate},
    ).decode("utf-8", errors="replace")
    parser = _TableParser()
    parser.feed(html)
    for row in parser.rows:
        if len(row) >= 6 and row[0] == "TX" and re.fullmatch(r"\d{6}", row[1]):
            try:
                return _to_float(row[5])
            except ValueError:
                continue
    return None


def fetch_otc_prev_close() -> tuple[str | None, float | None]:
    """證交所基本市況報導 mis.twse.com.tw otc_o00 昨收。回傳 (資料日, 昨收)。"""
    raw = _http_get(TWSE_MIS_OTC_URL).decode("utf-8", errors="replace")
    data = json.loads(raw)
    arr = data.get("msgArray") or []
    if not arr:
        return (None, None)
    item = arr[0]
    y = item.get("y")
    d = item.get("d")
    if not y or y == "-":
        return (None, None)
    d_iso = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if d and len(d) == 8 else None
    return (d_iso, _to_float(str(y)))
