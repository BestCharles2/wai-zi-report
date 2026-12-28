"""外資盤前／盤後報告 — CLI 工具。

用法：
  python3 cli.py verify       # 依規格第八節驗證 2026/12/11 與 2026/12/14 範例數字
  python3 cli.py backfill     # 抓取近半年央行匯率與 2026/12/10 至今完整交易日資料
  python3 cli.py premarket    # 執行一次盤前更新
  python3 cli.py postmarket   # 執行一次盤後檢查（遵守 14:55–21:30 退避節流）
  python3 cli.py fx           # 執行一次匯率檢查（遵守 17:30–23:30 節流）
  python3 cli.py tick         # 每分鐘排程入口（依台北時間自動分派，不亂爬）
  python3 cli.py fetch-tumd-closes YYYY-MM-DD  # 取得三大官方收盤價
  python3 cli.py export-json [out_path]        # 匯出顯示用完整 JSON
"""

from __future__ import annotations

import datetime as dt
import json
import sys
import time
from pathlib import Path
from typing import Any

import calculator as calc
import db
import scheduler
import sources
from config import FX_EFFECTIVE_DATE, TUMD_EFFECTIVE_DATE, TZ


def build_display_payload() -> dict[str, Any]:
    """產生完整報告空間顯示資料（最新在最上面）。"""
    today_tpe = scheduler.now_tpe().date().isoformat()
    raw_reports = db.get_all_reports()

    # 找出最新一筆有匯率資料的盤後報告，唯有它顯示近半年新台幣匯率走勢圖
    latest_fx_report_date: str | None = None
    for r in raw_reports:
        if r.get("phase") == "postmarket" and r.get("fx_rate") is not None:
            latest_fx_report_date = r["report_date"]
            break

    decorated = [
        calc.decorate_report_for_display(
            r,
            today_tpe=today_tpe,
            is_latest_postmarket_with_fx=(r["report_date"] == latest_fx_report_date),
        )
        for r in raw_reports
    ]

    fx_series = db.get_fx_history(months=6, end_date=latest_fx_report_date) if latest_fx_report_date else []

    return {
        "today_tpe": today_tpe,
        "data_version": db.get_data_version(),
        "footer_status": db.get_meta("footer_status", ""),
        "latest_fx_report_date": latest_fx_report_date,
        "fx_history_6m": fx_series,
        "reports": decorated,
        "generated_at": scheduler.now_tpe().isoformat(timespec="seconds"),
    }


def cmd_verify() -> int:
    """驗證 2026/12/11 盤後與 2026/12/14 盤前／盤後範例數字是否與規格完全一致。"""
    db.init_db()
    print("=== 開始驗證規格範例數字 ===")

    # 1. 2026/12/11
    n11 = sources.fetch_taifex_night("2026-12-11")
    d11 = sources.fetch_taifex_day("2026-12-11")
    s11 = sources.fetch_twse_spot("2026-12-11")
    assert n11 and d11 and s11, "2026/12/11 抓取失敗"
    night11 = calc.big_tx_equivalent(n11["trade_net"]["TX"], n11["trade_net"]["MTX"], n11["trade_net"]["TMF"])
    total11 = calc.big_tx_equivalent(d11["trade_net"]["TX"], d11["trade_net"]["MTX"], d11["trade_net"]["TMF"])
    day11 = round(total11 - night11, 1)
    oi11 = calc.big_tx_equivalent(d11["open_net"]["TX"], d11["open_net"]["MTX"], d11["open_net"]["TMF"])
    spot11 = s11["amount_yi"]

    print(f"2026/12/11 夜盤: {night11:+.1f} (預期 +1349.3)")
    print(f"2026/12/11 合計: {total11:+.1f} (預期 +2188.3)")
    print(f"2026/12/11 日盤: {day11:+.1f} (預期 +839.0)")
    print(f"2026/12/11 未平倉: {oi11:+.1f} (預期 -96258.1)")
    print(f"2026/12/11 現貨: {spot11:+.2f} 億元 (預期 -501.88)")

    assert night11 == 1349.3, f"night11 mismatch: {night11}"
    assert total11 == 2188.3, f"total11 mismatch: {total11}"
    assert day11 == 839.0, f"day11 mismatch: {day11}"
    assert oi11 == -96258.1, f"oi11 mismatch: {oi11}"
    assert spot11 == -501.88, f"spot11 mismatch: {spot11}"

    time.sleep(0.4)

    # 2. 2026/12/14
    n14 = sources.fetch_taifex_night("2026-12-14")
    d14 = sources.fetch_taifex_day("2026-12-14")
    s14 = sources.fetch_twse_spot("2026-12-14")
    assert n14 and d14 and s14, "2026/12/14 抓取失敗"
    night14 = calc.big_tx_equivalent(n14["trade_net"]["TX"], n14["trade_net"]["MTX"], n14["trade_net"]["TMF"])
    total14 = calc.big_tx_equivalent(d14["trade_net"]["TX"], d14["trade_net"]["MTX"], d14["trade_net"]["TMF"])
    day14 = round(total14 - night14, 1)
    oi14 = calc.big_tx_equivalent(d14["open_net"]["TX"], d14["open_net"]["MTX"], d14["open_net"]["TMF"])
    oi_diff14 = round(oi14 - oi11, 1)
    spot14 = s14["amount_yi"]

    print(f"2026/12/14 夜盤: {night14:+.1f} (預期 +2990.1)")
    print(f"2026/12/14 合計: {total14:+.1f} (預期 +5614.7)")
    print(f"2026/12/14 日盤: {day14:+.1f} (預期 +2624.6)")
    print(f"2026/12/14 未平倉: {oi14:+.1f}（{oi_diff14:+.1f}）(預期 -90643.4（+5614.7）)")
    print(f"2026/12/14 現貨: {spot14:+.2f} 億元 (預期 +249.07)")

    assert night14 == 2990.1, f"night14 mismatch: {night14}"
    assert total14 == 5614.7, f"total14 mismatch: {total14}"
    assert day14 == 2624.6, f"day14 mismatch: {day14}"
    assert oi14 == -90643.4, f"oi14 mismatch: {oi14}"
    assert oi_diff14 == 5614.7, f"oi_diff14 mismatch: {oi_diff14}"
    assert spot14 == 249.07, f"spot14 mismatch: {spot14}"

    print("✅ 全部數字與規格文件完全一致！")
    return 0


def cmd_backfill(start_str: str = "2026-12-10", end_str: str | None = None) -> int:
    """補齊央行近半年匯率與指定區間台股交易日外資報告。"""
    db.init_db()
    today = scheduler.now_tpe().date()
    end_d = dt.date.fromisoformat(end_str) if end_str else today
    start_d = dt.date.fromisoformat(start_str)

    print("=== 抓取中央銀行近半年銀行間收盤匯率 ===")
    fx_rows = sources.fetch_cbc_fx_history(pages=3)
    inserted_fx = db.upsert_fx_rates(fx_rows)
    print(f"取得 {len(fx_rows)} 筆匯率 ({fx_rows[0][0]} ~ {fx_rows[-1][0]})，異動 {inserted_fx} 筆")

    # 確保有 start_d 前一個交易日的未平倉作為差額基準
    seed_prev = calc.prev_trading_day(start_d)
    days: list[dt.date] = [seed_prev]
    cur = start_d
    while cur <= end_d:
        if calc.is_trading_day(cur):
            days.append(cur)
        cur += dt.timedelta(days=1)

    for d in days:
        ds = d.isoformat()
        print(f"--- 抓取 {ds} ---")
        time.sleep(0.35)
        n_res = sources.fetch_taifex_night(ds)
        d_res = sources.fetch_taifex_day(ds)
        s_res = sources.fetch_twse_spot(ds)

        if not d_res and not s_res and not n_res:
            print(f"  {ds} 無資料（可能非交易日或尚未公布）")
            continue

        night_oi = calc.big_tx_equivalent(n_res["trade_net"]["TX"], n_res["trade_net"]["MTX"], n_res["trade_net"]["TMF"]) if n_res else None
        total_oi = calc.big_tx_equivalent(d_res["trade_net"]["TX"], d_res["trade_net"]["MTX"], d_res["trade_net"]["TMF"]) if d_res else None
        open_oi = calc.big_tx_equivalent(d_res["open_net"]["TX"], d_res["open_net"]["MTX"], d_res["open_net"]["TMF"]) if d_res else None
        day_oi = round(total_oi - night_oi, 1) if (total_oi is not None and night_oi is not None) else None
        spot_yi = s_res["amount_yi"] if s_res else None

        prev = db.get_prev_report(ds)
        oi_diff = round(open_oi - float(prev["open_interest"]), 1) if (open_oi is not None and prev and prev.get("open_interest") is not None) else None

        phase = "postmarket" if (total_oi is not None or spot_yi is not None) else "premarket"
        missing = []
        if night_oi is None:
            missing.append("期交所夜盤口數")
        if total_oi is None or open_oi is None:
            missing.append("期交所日盤口數／未平倉")
        if spot_yi is None:
            missing.append("證交所外資現貨金額")

        payload: dict[str, Any] = {
            "report_date": ds,
            "phase": phase,
            "night_oi": night_oi,
            "total_oi": total_oi,
            "day_oi": day_oi,
            "open_interest": open_oi,
            "oi_diff": oi_diff,
            "spot_amount_yi": spot_yi,
            "prev_spot_yi": prev["spot_amount_yi"] if prev else None,
            "raw_night": n_res["trade_net"] if n_res else None,
            "raw_day": d_res["trade_net"] if d_res else None,
            "raw_open": d_res["open_net"] if d_res else None,
            "raw_spot_yuan": s_res["diff_yuan"] if s_res else None,
            "is_complete": len(missing) == 0,
            "missing": missing,
        }

        if ds >= FX_EFFECTIVE_DATE:
            cur_fx, prv_fx = db.get_fx_pair(ds)
            if cur_fx is not None:
                payload["fx_date"] = ds
                payload["fx_rate"] = cur_fx
                payload["fx_prev_rate"] = prv_fx

        if phase == "premarket":
            cutoff = (d - dt.timedelta(days=1)).isoformat()
            try:
                adr = sources.fetch_tsm_adr(before_or_on=cutoff)
                if adr:
                    payload["tsm_adr_pct"] = adr["pct"]
                    payload["tsm_adr_date"] = adr["date"]
            except Exception as e:
                print(f"  TSM 抓取失敗: {e}")

        # 記錄已抓到狀態，避免後續重複爬取
        if n_res:
            db.set_fetch_state("taifex_night", ds, "ok", "backfill", fetched_ok=True)
        if d_res:
            db.set_fetch_state("taifex_day", ds, "ok", "backfill", fetched_ok=True)
        if s_res:
            db.set_fetch_state("twse_spot", ds, "ok", "backfill", fetched_ok=True)
        if ds >= FX_EFFECTIVE_DATE and payload.get("fx_rate") is not None:
            db.set_fetch_state("cbc_fx", ds, "ok", "backfill", fetched_ok=True)

        # 不保存單純用來計算差額的 seed_prev，除非它 >= start_d
        changed, _ = db.upsert_report(payload)
        print(f"  {'已寫入' if changed else '無異動'}: phase={phase} night={night_oi} total={total_oi} day={day_oi} oi={open_oi} diff={oi_diff} spot={spot_yi} fx={payload.get('fx_rate')}")

    # 依規格文件已驗證數據（2026-12-24 盤前 TUMD 三項，資料日期 12/23），先寫入 tumd_pending 供備查與展示
    taiex_1223 = sources.fetch_taiex_close("2026-12-23")
    txf_1223 = sources.fetch_txf_day_close("2026-12-23")
    _, otc_1223 = sources.fetch_otc_prev_close()
    if taiex_1223 and txf_1223 and otc_1223:
        db.save_tumd_pending(
            "2026-12-24",
            "2026-12-23",
            {
                "taiex": {"close": taiex_1223, "tm": 38939.49},
                "txf": {"close": txf_1223, "tm": 39200.81},
                "otc": {"close": otc_1223, "tm": 294.75},
            },
        )
        print(f"已依規格寫入 2026-12-24 TUMD 參考紀錄 (dataDate=2026-12-23): taiex={taiex_1223}, txf={txf_1223}, otc={otc_1223}")

    # 設定底部狀態
    latest_rep = db.get_report(end_d.isoformat())
    if latest_rep and latest_rep.get("is_complete"):
        db.set_meta("footer_status", "盤後資料已齊全")
    elif latest_rep and latest_rep.get("missing"):
        db.set_meta("footer_status", f"待補齊：{'、'.join(latest_rep['missing'])}")
    return 0


def cmd_tick() -> int:
    """每分鐘排程入口：依據台北時間自動決定是否需要執行盤前／盤後／匯率檢查。"""
    db.init_db()
    t = scheduler.now_tpe()
    hm = (t.hour, t.minute)
    result: dict[str, Any] = {"time_tpe": t.isoformat(timespec="seconds")}

    # 週一至週六 08:30 盤前更新
    if t.weekday() < 6 and hm == (8, 30):
        result["premarket"] = scheduler.run_premarket_check()

    # 交易日 14:55–21:30 盤後檢查（內部依退避間隔節流）
    if calc.is_trading_day(t.date()) and (14, 55) <= hm < (21, 30):
        result["postmarket"] = scheduler.run_postmarket_check()

    # 交易日 17:30–23:30 匯率檢查（內部每 30 分鐘節流）
    if calc.is_trading_day(t.date()) and (17, 30) <= hm <= (23, 30):
        result["fx"] = scheduler.run_fx_check()

    print(json.dumps(result, ensure_ascii=False))
    return 0


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    cmd = sys.argv[1]
    if cmd == "verify":
        return cmd_verify()
    if cmd == "backfill":
        start = sys.argv[2] if len(sys.argv) > 2 else "2026-12-10"
        end = sys.argv[3] if len(sys.argv) > 3 else None
        return cmd_backfill(start, end)
    if cmd == "premarket":
        db.init_db()
        res = scheduler.run_premarket_check(force="--force" in sys.argv)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if cmd == "postmarket":
        db.init_db()
        res = scheduler.run_postmarket_check(force="--force" in sys.argv)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if cmd == "fx":
        db.init_db()
        res = scheduler.run_fx_check(force="--force" in sys.argv)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if cmd == "tick":
        return cmd_tick()
    if cmd == "fetch-tumd-closes":
        d = sys.argv[2] if len(sys.argv) > 2 else calc.prev_trading_day(scheduler.now_tpe().date()).isoformat()
        _, otc = sources.fetch_otc_prev_close()
        out = {
            "data_date": d,
            "taiex_close": sources.fetch_taiex_close(d),
            "txf_day_close": sources.fetch_txf_day_close(d),
            "otc_prev_close": otc,
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if cmd == "export-json":
        db.init_db()
        payload = build_display_payload()
        if len(sys.argv) > 2:
            Path(sys.argv[2]).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"Exported to {sys.argv[2]}")
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(f"未知指令: {cmd}")
    print(__doc__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
