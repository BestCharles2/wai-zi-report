"""外資盤前／盤後報告 — SQLite 資料庫層。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any

from config import DATA_DIR, DB_PATH, TZ


def _now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def get_conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS reports (
                report_date      TEXT PRIMARY KEY,
                phase            TEXT NOT NULL DEFAULT 'premarket', -- 'premarket' | 'postmarket'
                -- 大台等值換算結果
                night_oi         REAL,
                total_oi         REAL,
                day_oi           REAL,
                open_interest    REAL,
                oi_diff          REAL,
                spot_amount_yi   REAL,
                prev_spot_yi     REAL,
                tsm_adr_pct      REAL,
                tsm_adr_date     TEXT,
                -- 原始 TX / MTX / TMF 口數
                raw_night_json   TEXT,
                raw_day_json     TEXT,
                raw_open_json    TEXT,
                raw_spot_yuan    INTEGER,
                -- 盤後匯率
                fx_date          TEXT,
                fx_rate          REAL,
                fx_prev_rate     REAL,
                -- 盤前 TUMD（2026-12-24 起，只存盤前顯示）
                tumd_data_date   TEXT,
                tumd_json        TEXT,
                -- 狀態與雜湊（資料未變不更新 updated_at）
                is_complete      INTEGER NOT NULL DEFAULT 0,
                missing_json     TEXT,
                content_hash     TEXT,
                updated_at       TEXT NOT NULL,
                created_at       TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tumd_pending (
                report_date   TEXT PRIMARY KEY,
                data_date     TEXT NOT NULL,
                tumd_json     TEXT NOT NULL,
                updated_at    TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS fx_rates (
                rate_date   TEXT PRIMARY KEY,
                rate        REAL NOT NULL,
                updated_at  TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS fetch_state (
                source_key      TEXT NOT NULL,
                target_date     TEXT NOT NULL,
                last_attempt_at TEXT,
                last_status     TEXT,   -- 'ok' | 'pending' | 'rate_limited' | 'error'
                last_message    TEXT,
                fetched_ok      INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (source_key, target_date)
            );

            CREATE TABLE IF NOT EXISTS system_meta (
                key         TEXT PRIMARY KEY,
                value       TEXT,
                updated_at  TEXT NOT NULL
            );
            """
        )


def _row_to_report(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    for k, out in [
        ("raw_night_json", "raw_night"),
        ("raw_day_json", "raw_day"),
        ("raw_open_json", "raw_open"),
        ("tumd_json", "tumd"),
        ("missing_json", "missing"),
    ]:
        val = d.pop(k, None)
        d[out] = json.loads(val) if val else None
    d["is_complete"] = bool(d.get("is_complete"))
    return d


def get_report(report_date: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM reports WHERE report_date = ?", (report_date,)).fetchone()
    return _row_to_report(row) if row else None


def get_all_reports() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM reports ORDER BY report_date DESC").fetchall()
    return [_row_to_report(r) for r in rows]


def get_prev_report(report_date: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM reports WHERE report_date < ? AND open_interest IS NOT NULL ORDER BY report_date DESC LIMIT 1",
            (report_date,),
        ).fetchone()
    return _row_to_report(row) if row else None


def _compute_hash(payload: dict[str, Any]) -> str:
    import hashlib
    keys = [
        "phase", "night_oi", "total_oi", "day_oi", "open_interest", "oi_diff",
        "spot_amount_yi", "prev_spot_yi", "tsm_adr_pct", "fx_date", "fx_rate",
        "fx_prev_rate", "tumd_data_date", "tumd", "is_complete", "missing",
    ]
    norm = {k: payload.get(k) for k in keys}
    norm["missing"] = norm["missing"] or []
    canon = json.dumps(norm, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


def upsert_report(data: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    """寫入或更新一筆報告。只有資料真的變動時才寫入並更新 updated_at。
    回傳 (changed, report)。
    """
    rdate = data["report_date"]
    existing = get_report(rdate)

    merged: dict[str, Any] = {
        "report_date": rdate,
        "phase": "premarket",
        "night_oi": None,
        "total_oi": None,
        "day_oi": None,
        "open_interest": None,
        "oi_diff": None,
        "spot_amount_yi": None,
        "prev_spot_yi": None,
        "tsm_adr_pct": None,
        "tsm_adr_date": None,
        "raw_night": None,
        "raw_day": None,
        "raw_open": None,
        "raw_spot_yuan": None,
        "fx_date": None,
        "fx_rate": None,
        "fx_prev_rate": None,
        "tumd_data_date": None,
        "tumd": None,
        "is_complete": False,
        "missing": [],
    }
    if existing:
        for k in merged:
            if k in existing:
                merged[k] = existing[k]
    for k, v in data.items():
        if k in merged and v is not None:
            merged[k] = v

    new_hash = _compute_hash(merged)
    if existing and existing.get("content_hash") == new_hash:
        return (False, existing)

    now = _now_iso()
    created_at = existing["created_at"] if existing else now

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO reports (
                report_date, phase, night_oi, total_oi, day_oi, open_interest, oi_diff,
                spot_amount_yi, prev_spot_yi, tsm_adr_pct, tsm_adr_date,
                raw_night_json, raw_day_json, raw_open_json, raw_spot_yuan,
                fx_date, fx_rate, fx_prev_rate,
                tumd_data_date, tumd_json,
                is_complete, missing_json, content_hash, updated_at, created_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?,
                ?, ?, ?, ?, ?
            )
            ON CONFLICT(report_date) DO UPDATE SET
                phase = excluded.phase,
                night_oi = excluded.night_oi,
                total_oi = excluded.total_oi,
                day_oi = excluded.day_oi,
                open_interest = excluded.open_interest,
                oi_diff = excluded.oi_diff,
                spot_amount_yi = excluded.spot_amount_yi,
                prev_spot_yi = excluded.prev_spot_yi,
                tsm_adr_pct = excluded.tsm_adr_pct,
                tsm_adr_date = excluded.tsm_adr_date,
                raw_night_json = excluded.raw_night_json,
                raw_day_json = excluded.raw_day_json,
                raw_open_json = excluded.raw_open_json,
                raw_spot_yuan = excluded.raw_spot_yuan,
                fx_date = excluded.fx_date,
                fx_rate = excluded.fx_rate,
                fx_prev_rate = excluded.fx_prev_rate,
                tumd_data_date = excluded.tumd_data_date,
                tumd_json = excluded.tumd_json,
                is_complete = excluded.is_complete,
                missing_json = excluded.missing_json,
                content_hash = excluded.content_hash,
                updated_at = excluded.updated_at
            """,
            (
                merged["report_date"], merged["phase"],
                merged["night_oi"], merged["total_oi"], merged["day_oi"],
                merged["open_interest"], merged["oi_diff"],
                merged["spot_amount_yi"], merged["prev_spot_yi"],
                merged["tsm_adr_pct"], merged["tsm_adr_date"],
                json.dumps(merged["raw_night"], ensure_ascii=False) if merged["raw_night"] else None,
                json.dumps(merged["raw_day"], ensure_ascii=False) if merged["raw_day"] else None,
                json.dumps(merged["raw_open"], ensure_ascii=False) if merged["raw_open"] else None,
                merged["raw_spot_yuan"],
                merged["fx_date"], merged["fx_rate"], merged["fx_prev_rate"],
                merged["tumd_data_date"],
                json.dumps(merged["tumd"], ensure_ascii=False) if merged["tumd"] else None,
                1 if merged["is_complete"] else 0,
                json.dumps(merged["missing"], ensure_ascii=False) if merged["missing"] else None,
                new_hash, now, created_at,
            ),
        )
        # 遞增全域版本號，供前端判斷是否重新渲染
        cur = conn.execute("SELECT value FROM system_meta WHERE key = 'data_version'").fetchone()
        next_ver = str(int(cur["value"]) + 1) if cur else "1"
        conn.execute(
            "INSERT INTO system_meta(key, value, updated_at) VALUES ('data_version', ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (next_ver, now),
        )

    return (True, get_report(rdate) or merged)


def save_tumd_pending(report_date: str, data_date: str, tumd_data: dict[str, Any]) -> None:
    """同一天重複寫入覆寫同日判讀、不可重複新增。"""
    now = _now_iso()
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT tumd_json FROM tumd_pending WHERE report_date = ?", (report_date,)
        ).fetchone()
        merged = json.loads(existing["tumd_json"]) if existing else {}
        for k, v in tumd_data.items():
            if v is not None:
                merged[k] = v
        conn.execute(
            """
            INSERT INTO tumd_pending(report_date, data_date, tumd_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(report_date) DO UPDATE SET
                data_date = excluded.data_date,
                tumd_json = excluded.tumd_json,
                updated_at = excluded.updated_at
            """,
            (report_date, data_date, json.dumps(merged, ensure_ascii=False), now),
        )


def get_tumd_pending(report_date: str) -> tuple[str, dict[str, Any]] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT data_date, tumd_json FROM tumd_pending WHERE report_date = ?", (report_date,)
        ).fetchone()
    if not row:
        return None
    return (row["data_date"], json.loads(row["tumd_json"]))


def upsert_fx_rates(rates: list[tuple[str, float]]) -> int:
    now = _now_iso()
    count = 0
    with get_conn() as conn:
        for d_str, rate in rates:
            cur = conn.execute("SELECT rate FROM fx_rates WHERE rate_date = ?", (d_str,)).fetchone()
            if cur is None or abs(cur["rate"] - rate) > 1e-6:
                conn.execute(
                    """
                    INSERT INTO fx_rates(rate_date, rate, updated_at) VALUES (?, ?, ?)
                    ON CONFLICT(rate_date) DO UPDATE SET rate=excluded.rate, updated_at=excluded.updated_at
                    """,
                    (d_str, rate, now),
                )
                count += 1
    return count


def get_fx_history(months: int = 6, end_date: str | None = None) -> list[dict[str, Any]]:
    from datetime import date, timedelta
    end = date.fromisoformat(end_date) if end_date else date.today()
    start = (end - timedelta(days=int(months * 30.5))).isoformat()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT rate_date, rate FROM fx_rates WHERE rate_date >= ? AND rate_date <= ? ORDER BY rate_date ASC",
            (start, end.isoformat()),
        ).fetchall()
    return [{"date": r["rate_date"], "rate": r["rate"]} for r in rows]


def get_fx_pair(target_date: str) -> tuple[float | None, float | None]:
    """回傳 (target_date_rate, prev_business_day_rate)。若目標日期不存在回傳 (None, None)。"""
    with get_conn() as conn:
        cur = conn.execute("SELECT rate FROM fx_rates WHERE rate_date = ?", (target_date,)).fetchone()
        if not cur:
            return (None, None)
        prv = conn.execute(
            "SELECT rate FROM fx_rates WHERE rate_date < ? ORDER BY rate_date DESC LIMIT 1",
            (target_date,),
        ).fetchone()
    return (float(cur["rate"]), float(prv["rate"]) if prv else None)


def get_fetch_state(source_key: str, target_date: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM fetch_state WHERE source_key = ? AND target_date = ?",
            (source_key, target_date),
        ).fetchone()
    return dict(row) if row else None


def set_fetch_state(
    source_key: str,
    target_date: str,
    status: str,
    message: str = "",
    fetched_ok: bool = False,
) -> None:
    now = _now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO fetch_state(source_key, target_date, last_attempt_at, last_status, last_message, fetched_ok)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_key, target_date) DO UPDATE SET
                last_attempt_at = excluded.last_attempt_at,
                last_status = excluded.last_status,
                last_message = excluded.last_message,
                fetched_ok = excluded.fetched_ok
            """,
            (source_key, target_date, now, status, message, 1 if fetched_ok else 0),
        )


def set_meta(key: str, value: str) -> None:
    now = _now_iso()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO system_meta(key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, value, now),
        )


def get_meta(key: str, default: str = "") -> str:
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM system_meta WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row else default


def get_data_version() -> int:
    v = get_meta("data_version", "0")
    return int(v) if v.isdigit() else 0
