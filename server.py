"""外資盤前／盤後報告 — FastAPI Web Server 與背景排程。

端點：
- GET  /                        外資盤前／盤後報告空間 UI
- GET  /api/reports             取得完整報告清單與近半年央行匯率走勢
- GET  /api/version             輕量版本號查詢（前端僅在版本變動時重新渲染）
- GET  /api/status              各來源抓取狀態與節流資訊
- POST /api/record-tumd         對應規格 `recordTumd` action
- POST /api/trigger/premarket   手動觸發盤前檢查
- POST /api/trigger/postmarket  手動觸發盤後檢查
- POST /api/trigger/fx          手動觸發匯率檢查
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import calculator as calc
import cli
import db
import scheduler
from config import STATIC_DIR


class TumdItem(BaseModel):
    close: float
    tm: float


class RecordTumdPayload(BaseModel):
    reportDate: str = Field(..., description="盤前歸屬日期 YYYY-MM-DD")
    dataDate: str = Field(..., description="優分析資料日期（前一交易日） YYYY-MM-DD")
    taiex: TumdItem | None = None
    txf: TumdItem | None = None
    otc: TumdItem | None = None


async def _background_tick_loop() -> None:
    """每 60 秒本地檢查一次（本身不對外爬蟲，僅在符合台北時窗與退避間隔時才請求）。"""
    while True:
        try:
            t = scheduler.now_tpe()
            hm = (t.hour, t.minute)
            if t.weekday() < 6 and hm == (8, 30):
                await asyncio.to_thread(scheduler.run_premarket_check)
            if calc.is_trading_day(t.date()) and (14, 55) <= hm < (21, 30):
                await asyncio.to_thread(scheduler.run_postmarket_check)
            if calc.is_trading_day(t.date()) and (17, 30) <= hm <= (23, 30):
                await asyncio.to_thread(scheduler.run_fx_check)
        except Exception:
            pass
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    task = asyncio.create_task(_background_tick_loop())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="外資盤前／盤後報告", lifespan=lifespan)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def index():
    idx = STATIC_DIR / "index.html"
    if not idx.exists():
        raise HTTPException(status_code=404, detail="index.html 尚未建立")
    return FileResponse(idx)


@app.get("/api/version")
def api_version() -> dict[str, Any]:
    return {
        "data_version": db.get_data_version(),
        "footer_status": db.get_meta("footer_status", ""),
        "today_tpe": scheduler.now_tpe().date().isoformat(),
    }


@app.get("/api/reports")
def api_reports() -> dict[str, Any]:
    return cli.build_display_payload()


@app.get("/api/status")
def api_status() -> dict[str, Any]:
    today = scheduler.now_tpe().date().isoformat()
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM fetch_state WHERE target_date >= ? ORDER BY target_date DESC, source_key ASC",
            ((scheduler.now_tpe().date().replace(day=1)).isoformat(),),
        ).fetchall()
    return {
        "today_tpe": today,
        "now_tpe": scheduler.now_tpe().isoformat(timespec="seconds"),
        "is_trading_day": calc.is_trading_day(today),
        "postmarket_backoff_seconds": scheduler.get_postmarket_backoff_seconds(scheduler.now_tpe()),
        "footer_status": db.get_meta("footer_status", ""),
        "fetch_states": [dict(r) for r in rows],
    }


@app.post("/api/record-tumd")
def api_record_tumd(body: RecordTumdPayload) -> dict[str, Any]:
    return scheduler.record_tumd(
        report_date=body.reportDate,
        data_date=body.dataDate,
        taiex=body.taiex.model_dump() if body.taiex else None,
        txf=body.txf.model_dump() if body.txf else None,
        otc=body.otc.model_dump() if body.otc else None,
    )


@app.post("/api/trigger/premarket")
def api_trigger_premarket(target_date: str | None = None, force: bool = False) -> dict[str, Any]:
    return scheduler.run_premarket_check(target_date=target_date, force=force)


@app.post("/api/trigger/postmarket")
def api_trigger_postmarket(target_date: str | None = None, force: bool = False) -> dict[str, Any]:
    return scheduler.run_postmarket_check(target_date=target_date, force=force)


@app.post("/api/trigger/fx")
def api_trigger_fx(target_date: str | None = None, force: bool = False) -> dict[str, Any]:
    return scheduler.run_fx_check(target_date=target_date, force=force)
