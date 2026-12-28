"""外資盤前／盤後報告 — 排程與退避節流引擎。

嚴格遵守規格第五、六節：
- 盤前排程：台北時間週一至週六 08:30，僅昨晚有夜盤才更新，自動併入 tumd_pending。
- 盤後排程：台北時間交易日 14:55–21:30，依退避間隔對外爬取，已取得不重查、齊全即停止。
- 匯率排程：台北時間交易日 17:30–23:30，每 30 分鐘查央行，取得當天不再重查。
- 14:55 前、非盤後時段與非交易日，不對期交所／證交所爬取，也不覆寫底部狀態訊息。
- 來源出現 429／限流／封鎖立即停止該來源並標記 rate_limited。
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import calculator as calc
import db
import sources
from config import (
    BACKOFF_WINDOWS,
    FX_EFFECTIVE_DATE,
    FX_POLL_INTERVAL_SECONDS,
    FX_WINDOW_END,
    FX_WINDOW_START,
    TUMD_EFFECTIVE_DATE,
    TZ,
)


def now_tpe() -> dt.datetime:
    return dt.datetime.now(TZ)


def _hm(t: dt.datetime) -> tuple[int, int]:
    return (t.hour, t.minute)


def get_postmarket_backoff_seconds(t: dt.datetime) -> int | None:
    """回傳當前台北時間允許的盤後外部爬取退避間隔（秒），若不在 14:55–21:30 則回傳 None。"""
    cur = _hm(t)
    for start, end, interval in BACKOFF_WINDOWS:
        if start <= cur < end:
            return interval
    return None


def _can_attempt(source_key: str, target_date: str, min_interval_sec: int, force: bool = False) -> tuple[bool, str]:
    st = db.get_fetch_state(source_key, target_date)
    if st:
        if st.get("fetched_ok") and not force:
            return (False, "already_ok")
        if st.get("last_status") == "rate_limited" and not force:
            return (False, "rate_limited")
        if st.get("last_attempt_at") and not force:
            last = dt.datetime.fromisoformat(st["last_attempt_at"])
            elapsed = (now_tpe() - last).total_seconds()
            if elapsed < min_interval_sec:
                return (False, f"throttled ({int(min_interval_sec - elapsed)}s left)")
    return (True, "ok")


def resolve_premarket_report_date(today: dt.date) -> dt.date:
    """盤前歸屬日期：週一至週五早上的昨晚夜盤歸屬當日（若今日為交易日）；
    週六早上歸屬下一個交易日（下週一）。
    """
    if calc.is_trading_day(today):
        return today
    return calc.next_trading_day(today)


def _ensure_prev_oi_diff(report_date: str, open_interest: float | None) -> float | None:
    if open_interest is None:
        return None
    prev = db.get_prev_report(report_date)
    if prev and prev.get("open_interest") is not None:
        return round(open_interest - float(prev["open_interest"]), 1)
    return None


def run_premarket_check(target_date: str | None = None, force: bool = False) -> dict[str, Any]:
    """執行盤前更新（夜盤 + 台積電 ADR + 前日現貨 + 併入已寫入的 TUMD pending）。"""
    t = now_tpe()
    today = t.date()
    rdate = target_date or resolve_premarket_report_date(today).isoformat()
    existing = db.get_report(rdate)

    # 若已經轉為盤後或盤前資料已齊全且未強制更新，不得重複新增或覆寫
    if existing and existing.get("phase") == "postmarket" and not force:
        return {"status": "skipped", "reason": "already_postmarket", "report_date": rdate}

    actions: list[str] = []
    updates: dict[str, Any] = {"report_date": rdate}
    if not existing:
        updates["phase"] = "premarket"

    # 1. 夜盤（只有昨晚有夜盤才更新）
    if existing is None or existing.get("night_oi") is None or force:
        ok, reason = _can_attempt("taifex_night", rdate, 300, force=force)
        if ok:
            try:
                res = sources.fetch_taifex_night(rdate)
                if res:
                    tn = res["trade_net"]
                    night_oi = calc.big_tx_equivalent(tn["TX"], tn["MTX"], tn["TMF"])
                    updates["night_oi"] = night_oi
                    updates["raw_night"] = tn
                    db.set_fetch_state("taifex_night", rdate, "ok", f"夜盤 {night_oi:+.1f}", fetched_ok=True)
                    actions.append(f"night={night_oi}")
                else:
                    db.set_fetch_state("taifex_night", rdate, "pending", "無夜盤資料或尚未公布", fetched_ok=False)
                    if not existing:
                        return {"status": "skipped", "reason": "no_night_session", "report_date": rdate}
            except sources.RateLimitError as e:
                db.set_fetch_state("taifex_night", rdate, "rate_limited", str(e), fetched_ok=False)
                return {"status": "rate_limited", "source": "taifex_night", "error": str(e)}
            except Exception as e:
                db.set_fetch_state("taifex_night", rdate, "error", str(e), fetched_ok=False)
                actions.append(f"night_err={e}")

    # 2. 前一交易日現貨
    prev_rep = db.get_prev_report(rdate)
    if prev_rep and prev_rep.get("spot_amount_yi") is not None:
        updates["prev_spot_yi"] = prev_rep["spot_amount_yi"]
    else:
        prv_d = calc.prev_trading_day(dt.date.fromisoformat(rdate)).isoformat()
        try:
            sp = sources.fetch_twse_spot(prv_d)
            if sp:
                updates["prev_spot_yi"] = sp["amount_yi"]
        except Exception:
            pass

    # 3. 台積電 ADR（美股正常盤收盤）
    if existing is None or existing.get("tsm_adr_pct") is None or force:
        ok, reason = _can_attempt("yahoo_tsm", rdate, 300, force=force)
        if ok:
            try:
                # 歸屬日期為下週一的盤前（週六抓）要取該週五以前的收盤
                cutoff = (dt.date.fromisoformat(rdate) - dt.timedelta(days=1)).isoformat()
                adr = sources.fetch_tsm_adr(before_or_on=cutoff)
                if adr:
                    updates["tsm_adr_pct"] = adr["pct"]
                    updates["tsm_adr_date"] = adr["date"]
                    db.set_fetch_state("yahoo_tsm", rdate, "ok", f"TSM {adr['pct']:+.2f}%", fetched_ok=True)
                    actions.append(f"adr={adr['pct']}")
            except sources.RateLimitError as e:
                db.set_fetch_state("yahoo_tsm", rdate, "rate_limited", str(e), fetched_ok=False)
                actions.append(f"adr_rate_limited={e}")
            except Exception as e:
                db.set_fetch_state("yahoo_tsm", rdate, "error", str(e), fetched_ok=False)
                actions.append(f"adr_err={e}")

    # 4. 自動併入 tumd_pending（2026-12-24 起）
    if rdate >= TUMD_EFFECTIVE_DATE:
        pend = db.get_tumd_pending(rdate)
        if pend:
            updates["tumd_data_date"] = pend[0]
            updates["tumd"] = pend[1]
            actions.append("tumd_merged")

    changed, rep = db.upsert_report(updates)
    if changed:
        db.set_meta("footer_status", f"盤前資料已更新（{rdate}）")
    return {"status": "updated" if changed else "unchanged", "report_date": rdate, "actions": actions, "report": rep}


def run_postmarket_check(target_date: str | None = None, force: bool = False) -> dict[str, Any]:
    """執行盤後檢查與退避節流抓取（日盤期貨 + 證交所現貨）。
    非盤後時段且非 force 時：不爬取、不覆寫底部狀態訊息。
    """
    t = now_tpe()
    rdate = target_date or t.date().isoformat()

    if not force:
        if not calc.is_trading_day(rdate):
            return {"status": "outside_window", "reason": "non_trading_day"}
        interval = get_postmarket_backoff_seconds(t)
        if interval is None:
            return {"status": "outside_window", "reason": "outside_1455_2130"}
    else:
        interval = 0

    existing = db.get_report(rdate)
    actions: list[str] = []
    updates: dict[str, Any] = {"report_date": rdate}

    need_night = existing is None or existing.get("night_oi") is None
    need_day = existing is None or existing.get("total_oi") is None or existing.get("open_interest") is None
    need_spot = existing is None or existing.get("spot_amount_yi") is None

    # 若盤後主要欄位已齊全，停止對期交所／證交所爬取
    if not need_day and not need_spot and not need_night and not force:
        return {"status": "complete", "report_date": rdate}

    # 夜盤：盤前若已取得則沿用不重查
    if need_night:
        ok, _ = _can_attempt("taifex_night", rdate, interval, force=force)
        if ok:
            try:
                res = sources.fetch_taifex_night(rdate)
                if res:
                    tn = res["trade_net"]
                    updates["night_oi"] = calc.big_tx_equivalent(tn["TX"], tn["MTX"], tn["TMF"])
                    updates["raw_night"] = tn
                    db.set_fetch_state("taifex_night", rdate, "ok", "夜盤已取得", fetched_ok=True)
                    actions.append("night_ok")
                else:
                    db.set_fetch_state("taifex_night", rdate, "pending", "夜盤尚未更新", fetched_ok=False)
            except sources.RateLimitError as e:
                db.set_fetch_state("taifex_night", rdate, "rate_limited", str(e), fetched_ok=False)
                db.set_meta("footer_status", f"期交所夜盤限流停止：{e}")
                actions.append("night_rate_limited")
            except Exception as e:
                db.set_fetch_state("taifex_night", rdate, "error", str(e), fetched_ok=False)

    # 日盤表（含合計買賣超 + 未平倉）
    if need_day or force:
        ok, _ = _can_attempt("taifex_day", rdate, interval, force=force)
        if ok:
            try:
                res = sources.fetch_taifex_day(rdate)
                if res:
                    tn = res["trade_net"]
                    on = res["open_net"]
                    updates["total_oi"] = calc.big_tx_equivalent(tn["TX"], tn["MTX"], tn["TMF"])
                    updates["open_interest"] = calc.big_tx_equivalent(on["TX"], on["MTX"], on["TMF"])
                    updates["raw_day"] = tn
                    updates["raw_open"] = on
                    updates["phase"] = "postmarket"
                    db.set_fetch_state("taifex_day", rdate, "ok", "期交所日盤已取得", fetched_ok=True)
                    actions.append("day_ok")
                else:
                    db.set_fetch_state("taifex_day", rdate, "pending", "期交所日盤尚未更新", fetched_ok=False)
            except sources.RateLimitError as e:
                db.set_fetch_state("taifex_day", rdate, "rate_limited", str(e), fetched_ok=False)
                db.set_meta("footer_status", f"期交所日盤限流停止：{e}")
                actions.append("day_rate_limited")
            except Exception as e:
                db.set_fetch_state("taifex_day", rdate, "error", str(e), fetched_ok=False)

    # 證交所現貨 BFI82U
    if need_spot or force:
        ok, _ = _can_attempt("twse_spot", rdate, interval, force=force)
        if ok:
            try:
                sp = sources.fetch_twse_spot(rdate)
                if sp:
                    updates["spot_amount_yi"] = sp["amount_yi"]
                    updates["raw_spot_yuan"] = sp["diff_yuan"]
                    updates["phase"] = "postmarket"
                    db.set_fetch_state("twse_spot", rdate, "ok", "證交所現貨已取得", fetched_ok=True)
                    actions.append("spot_ok")
                else:
                    db.set_fetch_state("twse_spot", rdate, "pending", "證交所現貨尚未更新", fetched_ok=False)
            except sources.RateLimitError as e:
                db.set_fetch_state("twse_spot", rdate, "rate_limited", str(e), fetched_ok=False)
                db.set_meta("footer_status", f"證交所限流停止：{e}")
                actions.append("spot_rate_limited")
            except Exception as e:
                db.set_fetch_state("twse_spot", rdate, "error", str(e), fetched_ok=False)

    # 若沒有抓取到任何新欄位且原本無變化，不重寫報告、不更新狀態
    if not any(k in updates for k in ("night_oi", "total_oi", "open_interest", "spot_amount_yi")):
        return {"status": "unchanged", "report_date": rdate, "actions": actions}

    # 計算衍生欄位
    night_val = updates.get("night_oi") if "night_oi" in updates else (existing.get("night_oi") if existing else None)
    total_val = updates.get("total_oi") if "total_oi" in updates else (existing.get("total_oi") if existing else None)
    open_val = updates.get("open_interest") if "open_interest" in updates else (existing.get("open_interest") if existing else None)
    spot_val = updates.get("spot_amount_yi") if "spot_amount_yi" in updates else (existing.get("spot_amount_yi") if existing else None)

    if total_val is not None and night_val is not None:
        updates["day_oi"] = round(total_val - night_val, 1)
    if open_val is not None:
        updates["oi_diff"] = _ensure_prev_oi_diff(rdate, open_val)

    missing = []
    if night_val is None:
        missing.append("期交所夜盤口數")
    if total_val is None or open_val is None:
        missing.append("期交所日盤口數／未平倉")
    if spot_val is None:
        missing.append("證交所外資現貨金額")
    updates["missing"] = missing
    updates["is_complete"] = (len(missing) == 0)

    # 同時帶入資料庫中若已有的當日匯率
    if rdate >= FX_EFFECTIVE_DATE:
        cur_fx, prv_fx = db.get_fx_pair(rdate)
        if cur_fx is not None:
            updates["fx_date"] = rdate
            updates["fx_rate"] = cur_fx
            updates["fx_prev_rate"] = prv_fx

    changed, rep = db.upsert_report(updates)
    if changed:
        if len(missing) == 0:
            db.set_meta("footer_status", "盤後資料已齊全")
        else:
            db.set_meta("footer_status", f"待補齊：{'、'.join(missing)}")

    return {"status": "updated" if changed else "unchanged", "report_date": rdate, "actions": actions, "missing": missing, "report": rep}


def run_fx_check(target_date: str | None = None, force: bool = False) -> dict[str, Any]:
    """執行新台幣匯率檢查（交易日 17:30–23:30 每 30 分鐘查央行，取得當天不再重查）。"""
    t = now_tpe()
    rdate = target_date or t.date().isoformat()
    if rdate < FX_EFFECTIVE_DATE and not force:
        return {"status": "skipped", "reason": "before_effective_date"}

    if not force:
        if not calc.is_trading_day(rdate):
            return {"status": "outside_window", "reason": "non_trading_day"}
        hm = _hm(t)
        if not (FX_WINDOW_START <= hm <= FX_WINDOW_END):
            return {"status": "outside_window", "reason": "outside_1730_2330"}

    existing = db.get_report(rdate)
    if existing and existing.get("fx_date") == rdate and existing.get("fx_rate") is not None and not force:
        return {"status": "already_ok", "report_date": rdate}

    ok, reason = _can_attempt("cbc_fx", rdate, FX_POLL_INTERVAL_SECONDS, force=force)
    if not ok:
        return {"status": reason, "report_date": rdate}

    try:
        rows = sources.fetch_cbc_fx_latest()
        if rows:
            db.upsert_fx_rates(rows)
        cur_fx, prv_fx = db.get_fx_pair(rdate)
        if cur_fx is not None:
            db.set_fetch_state("cbc_fx", rdate, "ok", f"收盤匯率 {cur_fx:.3f}", fetched_ok=True)
            if existing:
                changed, rep = db.upsert_report({
                    "report_date": rdate,
                    "fx_date": rdate,
                    "fx_rate": cur_fx,
                    "fx_prev_rate": prv_fx,
                })
                return {"status": "updated" if changed else "unchanged", "fx_rate": cur_fx, "prev_rate": prv_fx}
            return {"status": "saved_fx_only", "fx_rate": cur_fx, "prev_rate": prv_fx}
        else:
            db.set_fetch_state("cbc_fx", rdate, "pending", "央行尚未公布當日匯率", fetched_ok=False)
            return {"status": "pending", "report_date": rdate}
    except sources.RateLimitError as e:
        db.set_fetch_state("cbc_fx", rdate, "rate_limited", str(e), fetched_ok=False)
        return {"status": "rate_limited", "error": str(e)}
    except Exception as e:
        db.set_fetch_state("cbc_fx", rdate, "error", str(e), fetched_ok=False)
        return {"status": "error", "error": str(e)}


def record_tumd(
    report_date: str,
    data_date: str,
    taiex: dict[str, float] | None = None,
    txf: dict[str, float] | None = None,
    otc: dict[str, float] | None = None,
) -> dict[str, Any]:
    """對應規格 action `recordTumd`：
    由空間外 agent 排程讀取優分析 TM 與官方收盤價後呼叫。
    盤前列尚未產生時先存 tumd_pending，08:30 建立時自動併入；已存在且仍為盤前時即時反映。
    同一天重複寫入覆寫同日判讀、不可重複新增。
    """
    payload: dict[str, Any] = {}
    for key, val in [("taiex", taiex), ("txf", txf), ("otc", otc)]:
        if val and val.get("close") is not None and val.get("tm") is not None:
            payload[key] = {"close": float(val["close"]), "tm": float(val["tm"])}
    if not payload:
        return {"status": "noop", "reason": "empty_tumd_payload"}

    db.save_tumd_pending(report_date, data_date, payload)
    existing = db.get_report(report_date)
    if existing and existing.get("phase") == "premarket":
        merged_tumd = dict(existing.get("tumd") or {})
        merged_tumd.update(payload)
        changed, rep = db.upsert_report({
            "report_date": report_date,
            "tumd_data_date": data_date,
            "tumd": merged_tumd,
        })
        return {"status": "updated" if changed else "unchanged", "applied_to_report": True, "report": rep}
    return {"status": "pending_saved", "applied_to_report": False, "report_date": report_date, "data_date": data_date}
