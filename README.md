# 盤前／盤後報告

<!-- LATEST_REPORT_START -->
## 最新報告（自動更新）

> 基準日期：`2026-12-31`（台北時間）｜狀態：盤後資料已齊全｜[查看全部歷史報告 →](REPORT.md)

### 今日盤後資訊

| 項目 | 內容 |
| --- | ---: |
| 日期 | 12/31（四） |
| 外資夜盤買賣超口數 | -64.2 口 |
| 外資買賣超口數 | +1,615.3 口 |
| 外資日盤買賣超口數 | +1,679.5 口 |
| 未平倉淨額 | -102,579.2 口（+1,615.2） |
| 外資買賣超金額 | -214.71 億元 |

**多方／空方資訊　2026/12/31**

多方資訊
- 外資日盤期貨偏多操作 +1,680口。

空方資訊
- 外資日盤現貨賣超 -214.71億元。

資料來源：期交所、證交所

### 2026/12/30 盤後資料

| 項目 | 內容 |
| --- | ---: |
| 外資夜盤買賣超口數 | +47.5 口 |
| 外資買賣超口數 | -2,972.4 口 |
| 外資日盤買賣超口數 | -3,019.9 口 |
| 未平倉淨額 | -104,194.4 口（-2,946.9） |
| 外資買賣超金額 | -164.41 億元 |

**多方／空方資訊　2026/12/30**

多方資訊
- 無

空方資訊
- 外資日盤期貨偏空操作 -3,020口。
- 外資日盤現貨賣超 -164.41億元。
- 新台幣匯率貶值 2.5 分，收 33.050 元。

資料來源：期交所、證交所、中央銀行

![新台幣匯率近半年走勢](docs/fx_6m.svg)
<!-- LATEST_REPORT_END -->

自動彙整並呈現台股外資盤前／盤後報告系統，包含資料抓取、大台等值換算、退避節流排程、SQLite 歷史保存與報告網頁空間。

## 在你的電腦上執行

### 1. 下載專案

```bash
git clone https://github.com/BestCharles2/wai-zi-report.git
cd wai-zi-report
```

> 需先安裝 Python 3.10 以上版本。

### 2. 一鍵啟動網頁與背景排程

- **macOS / Linux**：
  ```bash
  ./start.sh
  ```
- **Windows**：直接雙擊 `start.bat`（或在 PowerShell / CMD 執行 `start.bat`）。

啟動後在瀏覽器開啟 `http://127.0.0.1:8787` 即可看到報告空間（服務啟動時內建每分鐘背景檢查迴圈，只要電腦開機且服務在跑，就會依台北時間自動更新盤前 08:30、盤後 14:55–21:30 退避節流、央行匯率 17:30–23:30 每 30 分鐘）。

### 3. 手動 CLI 指令

```bash
# 核對 2026/12/11 與 2026/12/14 規格範例數字
python3 cli.py verify

# 補齊近半年央行匯率與指定區間交易日資料
python3 cli.py backfill 2026-12-11 2026-12-24

# 手動執行一次盤前／盤後／匯率檢查
python3 cli.py premarket --force
python3 cli.py postmarket --force
python3 cli.py fx --force

# 匯出完整報告 JSON
python3 cli.py export-json data/display_payload.json
```

> 如果想改用系統 crontab 排程而不常駐 Web 服務，可參考 `cron.example`。

## 目錄結構

- `config.py`：時區（`Asia/Taipei`）、官方來源 URL、生效日、退避節流視窗與休市日設定
- `sources.py`：資料抓取與解析器
  - 期交所夜盤查詢頁 `futContractsDateAh`（表單 POST）
  - 期交所日盤查詢頁 `futContractsDate`（表單 POST，不改走 OpenAPI）
  - 證交所現貨 `BFI82U` JSON API（核對日期）
  - Yahoo Finance `TSM`（美股正常盤收盤漲跌幅）
  - 中央銀行新台幣／美元銀行間收盤匯率（近半年歷史）
  - 優分析 TUMD 官方收盤價：證交所 `MI_INDEX`、期交所 `futDailyMarketReport`、基本市況報導 `otc_o00` 昨收
  - 遇到 HTTP 429／限流／封鎖立即停止該來源，不繞過
- `calculator.py`：大台等值換算（`Decimal` `ROUND_HALF_UP`：`TX + MTX÷4 + TMF÷20`）、每月第三個週三結算日判斷、多空方與顯示格式組裝
- `db.py`：SQLite 資料庫（`data/reports.db`，已預載 `2026/12/10 ~ 2026/12/24` 與近半年央行匯率），以 `content_hash` 確保資料未變不重寫
- `scheduler.py`：盤前 08:30、盤後 14:55–21:30 退避節流（1/5/15/30 分鐘）、匯率 17:30–23:30 每 30 分鐘、`record_tumd` 動作
- `server.py`：FastAPI 網頁服務與背景每分鐘檢查迴圈
- `static/index.html`：報告空間前端網頁（嚴格遵守先表格再多空、無多餘小字、正紅負綠、結算日橘色、僅最新盤後顯示匯率半年走勢圖、資料未變不重新渲染）

## 優分析 TUMD 寫入方式（`POST /api/record-tumd`）

本服務遵循規格**不儲存優分析帳號密碼、不登入優分析**。具備已保存登入態的外部排程（如週一至週六 08:15 `tumd-pan-qian-0815`）取得 TM 後，可呼叫：

```bash
# 取得前一交易日三個官方收盤價
python3 cli.py fetch-tumd-closes 2026-12-23

# 寫入報告空間（同一天重複寫入會覆寫判讀、不重複新增）
curl -X POST http://127.0.0.1:8787/api/record-tumd \
  -H "Content-Type: application/json" \
  -d '{
    "reportDate": "2026-12-24",
    "dataDate": "2026-12-23",
    "taiex": {"close": 37271.13, "tm": 38939.49},
    "txf":   {"close": 37391.0,  "tm": 39200.81},
    "otc":   {"close": 289.94,   "tm": 294.75}
  }'
```

> 註：只列事實，不做投資建議、不預測漲跌。
