"""外資盤前／盤後報告 — 換算公式、結算日判定與報告組裝。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from config import FX_EFFECTIVE_DATE, TUMD_EFFECTIVE_DATE, TW_MARKET_HOLIDAYS, WEEKDAY_ZH


def round_half_up(val: float | Decimal, decimals: int = 1) -> float:
    q = Decimal("1") if decimals == 0 else Decimal("1." + "0" * decimals)
    return float(Decimal(str(val)).quantize(q, rounding=ROUND_HALF_UP))


def big_tx_equivalent(tx: float | int | None, mtx: float | int | None, tmf: float | int | None) -> float | None:
    """大台等值 = 大台 TX + 小台 MTX ÷ 4 + 微台 TMF ÷ 20，四捨五入（ROUND_HALF_UP）保留 1 位小數。"""
    if tx is None or mtx is None or tmf is None:
        return None
    val = Decimal(str(tx)) + Decimal(str(mtx)) / Decimal(4) + Decimal(str(tmf)) / Decimal(20)
    return float(val.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def is_settlement_day(d: date | str) -> bool:
    """每月第三個週三為臺股期貨月合約結算日。"""
    if isinstance(d, str):
        d = date.fromisoformat(d)
    if d.weekday() != 2:  # Wednesday = 2
        return False
    # 第三個週三一定落在 15~21 日
    return 15 <= d.day <= 21


def is_trading_day(d: date | str) -> bool:
    if isinstance(d, str):
        d = date.fromisoformat(d)
    if d.weekday() >= 5:
        return False
    return d.isoformat() not in TW_MARKET_HOLIDAYS


def next_trading_day(d: date) -> date:
    nxt = d + timedelta(days=1)
    while not is_trading_day(nxt):
        nxt += timedelta(days=1)
    return nxt


def prev_trading_day(d: date) -> date:
    prv = d - timedelta(days=1)
    while not is_trading_day(prv):
        prv -= timedelta(days=1)
    return prv


def format_date_short(d_str: str) -> str:
    """格式：M/D（週X），例如 12/14（一）。"""
    d = date.fromisoformat(d_str)
    return f"{d.month}/{d.day}（{WEEKDAY_ZH[d.weekday()]}）"


def format_date_slash(d_str: str) -> str:
    """格式：YYYY/M/D，例如 2026/12/11。"""
    d = date.fromisoformat(d_str)
    return f"{d.year}/{d.month}/{d.day}"


def fmt_signed(val: float | None, decimals: int = 1, unit: str = "") -> str:
    if val is None:
        return ""
    if round(val, decimals) == 0:
        num = f"{0.0:,.{decimals}f}"
        return f"{num}{unit}"
    sign = "+" if val > 0 else "-"
    num = f"{abs(val):,.{decimals}f}"
    return f"{sign}{num}{unit}"


def fmt_signed_int(val: float | None) -> str:
    if val is None:
        return ""
    r = int(round(val))
    if r == 0:
        return "0"
    return f"{r:+,d}"


def build_tumd_signal(label: str, close: float | None, tm: float | None) -> tuple[str, str] | None:
    """回傳 (side, text)，side ∈ {'bull', 'bear', 'neutral'}。
    寫法精簡：只寫「加權空頭佔優（TM 38,939.49）」，括號內只放 TM 點數。
    """
    if close is None or tm is None:
        return None
    tm_str = f"{tm:,.2f}"
    if close > tm:
        return ("bull", f"{label}多頭佔優（TM {tm_str}）")
    if close < tm:
        return ("bear", f"{label}空頭佔優（TM {tm_str}）")
    return ("neutral", f"{label}持平（TM {tm_str}）")


def build_signals(
    report: dict[str, Any],
    prev_spot_yi: float | None = None,
    fx_prev_rate: float | None = None,
) -> dict[str, list[str]]:
    """依據第二節規則組裝多方／空方／持平清單。"""
    bull: list[str] = []
    bear: list[str] = []
    neutral: list[str] = []

    phase = report.get("phase", "postmarket")
    rdate = report["report_date"]

    def add(side: str, text: str):
        if side == "bull":
            bull.append(text)
        elif side == "bear":
            bear.append(text)
        else:
            neutral.append(text)

    if phase == "premarket":
        # 1. 外資夜盤期貨
        night = report.get("night_oi")
        if night is not None:
            r = int(round(night))
            if r > 0:
                add("bull", f"外資夜盤期貨偏多操作 {r:+,d}口。")
            elif r < 0:
                add("bear", f"外資夜盤期貨偏空操作 {r:+,d}口。")
            else:
                add("neutral", "外資夜盤期貨持平 0口。")

        # 2. 外資前日現貨
        pspot = prev_spot_yi if prev_spot_yi is not None else report.get("prev_spot_yi")
        if pspot is not None:
            if round(pspot, 2) > 0:
                add("bull", f"外資前日現貨買超 {pspot:+.2f}億元。")
            elif round(pspot, 2) < 0:
                add("bear", f"外資前日現貨賣超 {pspot:+.2f}億元。")
            else:
                add("neutral", "外資前日現貨持平 0.00億元。")

        # 3. 台積電 ADR（美股正常盤漲跌幅）
        adr = report.get("tsm_adr_pct")
        if adr is not None:
            if round(adr, 2) > 0:
                add("bull", f"台積電ADR上漲 {abs(adr):.2f}%。")
            elif round(adr, 2) < 0:
                add("bear", f"台積電ADR下跌 {abs(adr):.2f}%。")
            else:
                add("neutral", "台積電ADR持平 0.00%。")

        # 4–6. 優分析 TUMD（2026-12-24 起，只加盤前、不回補）
        if rdate >= TUMD_EFFECTIVE_DATE:
            tumd = report.get("tumd") or {}
            for key, label in [("taiex", "加權"), ("txf", "台指期日盤"), ("otc", "櫃買")]:
                item = tumd.get(key)
                if item and item.get("close") is not None and item.get("tm") is not None:
                    sig = build_tumd_signal(label, float(item["close"]), float(item["tm"]))
                    if sig:
                        add(sig[0], sig[1])
    else:
        # 盤後三項
        # 1. 外資日盤期貨
        day_f = report.get("day_oi")
        if day_f is not None:
            r = int(round(day_f))
            if r > 0:
                add("bull", f"外資日盤期貨偏多操作 {r:+,d}口。")
            elif r < 0:
                add("bear", f"外資日盤期貨偏空操作 {r:+,d}口。")
            else:
                add("neutral", "外資日盤期貨持平 0口。")

        # 2. 外資日盤現貨
        spot = report.get("spot_amount_yi")
        if spot is not None:
            if round(spot, 2) > 0:
                add("bull", f"外資日盤現貨買超 {spot:+.2f}億元。")
            elif round(spot, 2) < 0:
                add("bear", f"外資日盤現貨賣超 {spot:+.2f}億元。")
            else:
                add("neutral", "外資日盤現貨持平 0.00億元。")

        # 3. 新台幣匯率（2026-12-15 起，12/14 以前不回補）
        if rdate >= FX_EFFECTIVE_DATE:
            fx_rate = report.get("fx_rate")
            prev_r = fx_prev_rate if fx_prev_rate is not None else report.get("fx_prev_rate")
            if fx_rate is not None and prev_r is not None:
                diff_fen = round((fx_rate - prev_r) * 100.0, 1)
                if diff_fen < 0:
                    add("bull", f"新台幣匯率升值 {abs(diff_fen):.1f} 分，收 {fx_rate:.3f} 元。")
                elif diff_fen > 0:
                    add("bear", f"新台幣匯率貶值 {abs(diff_fen):.1f} 分，收 {fx_rate:.3f} 元。")
                else:
                    add("neutral", f"新台幣匯率持平，收 {fx_rate:.3f} 元。")

    return {"bull": bull, "bear": bear, "neutral": neutral}


def decorate_report_for_display(
    report: dict[str, Any],
    today_tpe: str,
    is_latest_postmarket_with_fx: bool = False,
) -> dict[str, Any]:
    """依第一節顯示規則決定標題、是否顯示日期列、是否顯示結算日與匯率走勢圖。"""
    rdate = report["report_date"]
    phase = report["phase"]
    is_today = (rdate == today_tpe)
    settlement = is_settlement_day(rdate)

    if is_today:
        if phase == "premarket":
            title_base = "今日盤前資訊"
        else:
            title_base = "今日盤後資訊"
        show_date_row = True
    else:
        if phase == "premarket":
            title_base = "盤前資訊"
            show_date_row = True
        else:
            title_base = f"{format_date_slash(rdate)} 盤後資料"
            show_date_row = False

    show_settlement_tag = (phase == "postmarket" and settlement)

    sources_list = ["期交所", "證交所"]
    if phase == "premarket":
        if report.get("tsm_adr_pct") is not None:
            sources_list.append("Yahoo Finance")
        if rdate >= TUMD_EFFECTIVE_DATE and report.get("tumd"):
            sources_list.append("優分析")
    elif rdate >= FX_EFFECTIVE_DATE and report.get("fx_rate") is not None:
        sources_list.append("中央銀行")

    return {
        **report,
        "display": {
            "is_today": is_today,
            "title_base": title_base,
            "show_settlement_tag": show_settlement_tag,
            "settlement_tag_text": "（結算日）" if show_settlement_tag else "",
            "show_date_row": show_date_row,
            "date_short": format_date_short(rdate),
            "date_slash": format_date_slash(rdate),
            "show_fx_chart": is_latest_postmarket_with_fx,
            "sources_text": "、".join(sources_list),
            "signals": build_signals(report),
        },
    }
