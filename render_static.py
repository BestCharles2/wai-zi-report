"""外資盤前／盤後報告 — 靜態報告產生器。

從 SQLite 資料庫讀取最新狀態並產生：
1. docs/fx_6m.svg      央行新台幣匯率近半年走勢向量圖（供 REPORT.md / README.md 內嵌）
2. REPORT.md           完整歷史與今日報告（GitHub 網頁／手機 App 直接閱讀）
3. README.md           於 <!-- LATEST_REPORT_START --> 與 <!-- LATEST_REPORT_END --> 區間同步最新報告
4. docs/index.html     完整互動式單檔 HTML 報告（正紅負綠、結算日橘色、匯率互動折線圖）

只有資料內容真的改變時才覆寫目標檔案，避免無意義 commit。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import cli
import db
from config import BASE_DIR, STATIC_DIR

DOCS_DIR = BASE_DIR / "docs"
SVG_PATH = DOCS_DIR / "fx_6m.svg"
REPORT_MD_PATH = BASE_DIR / "REPORT.md"
README_MD_PATH = BASE_DIR / "README.md"
INDEX_HTML_PATH = DOCS_DIR / "index.html"


def _write_if_changed(path: Path, content: str) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text(encoding="utf-8") == content:
        return False
    path.write_text(content, encoding="utf-8")
    return True


def _fmt_signed(val: float | None, decimals: int = 1, unit: str = "") -> str:
    if val is None:
        return ""
    r = round(val, decimals)
    if r == 0:
        return f"{0.0:,.{decimals}f}{unit}"
    sign = "+" if r > 0 else "-"
    return f"{sign}{abs(val):,.{decimals}f}{unit}"


def build_fx_svg(series: list[dict[str, Any]]) -> str:
    if len(series) < 2:
        return ""
    W, H = 720, 240
    pad_l, pad_r, pad_t, pad_b = 58, 20, 34, 34
    plot_w = W - pad_l - pad_r
    plot_h = H - pad_t - pad_b

    rates = [float(p["rate"]) for p in series]
    min_r = min(rates)
    max_r = max(rates)
    span = max(max_r - min_r, 0.05)
    y_min = min_r - span * 0.12
    y_max = max_r + span * 0.12

    def x_at(i: int) -> float:
        return pad_l + (i / (len(series) - 1)) * plot_w

    def y_at(r: float) -> float:
        return pad_t + ((y_max - r) / (y_max - y_min)) * plot_h

    pts = " ".join(f"{x_at(i):.1f},{y_at(rates[i]):.1f}" for i in range(len(series)))
    area_pts = (
        f"{x_at(0):.1f},{pad_t + plot_h:.1f} {pts} "
        f"{x_at(len(series) - 1):.1f},{pad_t + plot_h:.1f}"
    )

    grid_lines: list[str] = []
    for i in range(4):
        val = y_min + ((y_max - y_min) * i) / 3.0
        y = y_at(val)
        grid_lines.append(
            f'<line x1="{pad_l}" y1="{y:.1f}" x2="{W - pad_r}" y2="{y:.1f}" '
            f'stroke="#94a3b8" stroke-opacity="0.3" stroke-width="1" />'
        )
        grid_lines.append(
            f'<text x="{pad_l - 8}" y="{y + 4:.1f}" text-anchor="end" '
            f'fill="#64748b" font-size="11" font-family="ui-monospace, SFMono-Regular, monospace">{val:.3f}</text>'
        )

    x_idxs = sorted({
        0,
        len(series) // 4,
        len(series) // 2,
        (len(series) * 3) // 4,
        len(series) - 1,
    })
    x_labels = [
        f'<text x="{x_at(i):.1f}" y="{H - 12}" text-anchor="middle" '
        f'fill="#64748b" font-size="11" font-family="ui-monospace, SFMono-Regular, monospace">{series[i]["date"][5:].replace("-", "/")}</text>'
        for i in x_idxs
    ]

    last = series[-1]
    lx = x_at(len(series) - 1)
    ly = y_at(float(last["rate"]))
    subtitle = f"{series[0]['date']} – {last['date']} ｜ 區間 {min_r:.3f} ~ {max_r:.3f} ｜ 最新 {float(last['rate']):.3f}"

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="新台幣匯率近半年走勢">\n'
        f'  <rect x="0" y="0" width="{W}" height="{H}" rx="10" fill="#ffffff" stroke="#e2e8f0" />\n'
        f'  <text x="{pad_l}" y="22" fill="#0f172a" font-size="13" font-weight="600" font-family="-apple-system, BlinkMacSystemFont, Noto Sans TC, sans-serif">新台幣匯率近半年走勢</text>\n'
        f'  <text x="{W - pad_r}" y="22" text-anchor="end" fill="#64748b" font-size="11" font-family="ui-monospace, SFMono-Regular, monospace">{subtitle}</text>\n'
        f'  {"".join(grid_lines)}\n'
        f'  <polygon points="{area_pts}" fill="#0f766e" fill-opacity="0.10" />\n'
        f'  <polyline points="{pts}" fill="none" stroke="#0f766e" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" />\n'
        f'  <circle cx="{lx:.1f}" cy="{ly:.1f}" r="4" fill="#0f766e" />\n'
        f'  {"".join(x_labels)}\n'
        f'</svg>\n'
    )


def _render_report_md(rep: dict[str, Any], include_fx_image: bool = True) -> str:
    d = rep["display"]
    title = d["title_base"] + d["settlement_tag_text"]
    lines: list[str] = [f"### {title}", ""]
    lines.append("| 項目 | 內容 |")
    lines.append("| --- | ---: |")
    if d["show_date_row"]:
        lines.append(f"| 日期 | {d['date_short']} |")
    lines.append(f"| 外資夜盤買賣超口數 | {_fmt_signed(rep.get('night_oi'), 1, ' 口')} |")
    lines.append(f"| 外資買賣超口數 | {_fmt_signed(rep.get('total_oi'), 1, ' 口')} |")
    lines.append(f"| 外資日盤買賣超口數 | {_fmt_signed(rep.get('day_oi'), 1, ' 口')} |")

    oi_cell = ""
    if rep.get("open_interest") is not None:
        oi_cell = _fmt_signed(rep["open_interest"], 1, " 口")
        if rep.get("oi_diff") is not None:
            oi_cell += f"（{_fmt_signed(rep['oi_diff'], 1)}）"
    lines.append(f"| 未平倉淨額 | {oi_cell} |")
    lines.append(f"| 外資買賣超金額 | {_fmt_signed(rep.get('spot_amount_yi'), 2, ' 億元')} |")
    lines.append("")

    sig = d["signals"]
    lines.append(f"**多方／空方資訊　{d['date_slash']}**")
    lines.append("")
    lines.append("多方資訊")
    if sig["bull"]:
        for item in sig["bull"]:
            lines.append(f"- {item}")
    else:
        lines.append("- 無")
    lines.append("")
    lines.append("空方資訊")
    if sig["bear"]:
        for item in sig["bear"]:
            lines.append(f"- {item}")
    else:
        lines.append("- 無")
    if sig.get("neutral"):
        lines.append("")
        lines.append("持平")
        for item in sig["neutral"]:
            lines.append(f"- {item}")
    lines.append("")
    lines.append(f"資料來源：{d['sources_text']}")

    if include_fx_image and d["show_fx_chart"]:
        lines.append("")
        lines.append("![新台幣匯率近半年走勢](docs/fx_6m.svg)")

    return "\n".join(lines)


def build_report_markdown(payload: dict[str, Any]) -> str:
    reports = payload["reports"]
    parts = [
        "# 外資盤前／盤後報告",
        "",
        f"更新基準日期：`{payload['today_tpe']}`（台北時間）｜狀態：{payload.get('footer_status') or '—'}",
        "",
        "---",
        "",
    ]
    for idx, rep in enumerate(reports):
        parts.append(_render_report_md(rep, include_fx_image=True))
        if idx < len(reports) - 1:
            parts.extend(["", "---", ""])
    parts.extend(["", "---", "", "只列事實，不做投資建議、不預測漲跌。", ""])
    return "\n".join(parts)


def build_standalone_html(payload: dict[str, Any]) -> str:
    """基於 static/index.html 注入內嵌 JSON 資料，產生免伺服器的單檔互動式報告網頁。"""
    template = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    embedded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    # 防止 JSON 字串內出現 </script> 破壞標籤
    embedded = embedded.replace("</script>", "<\\/script>")

    inject = (
        f"<script>window.__STATIC_PAYLOAD__ = {embedded};</script>\n"
        "<script>\n"
        "  const _origFetch = window.fetch.bind(window);\n"
        "  window.fetch = async (url, opts) => {\n"
        "    if (url === '/api/reports') return new Response(JSON.stringify(window.__STATIC_PAYLOAD__), {status:200, headers:{'Content-Type':'application/json'}});\n"
        "    if (url === '/api/version') return new Response(JSON.stringify({data_version: window.__STATIC_PAYLOAD__.data_version, today_tpe: window.__STATIC_PAYLOAD__.today_tpe}), {status:200, headers:{'Content-Type':'application/json'}});\n"
        "    if (url === '/api/status') return new Response(JSON.stringify({fetch_states: []}), {status:200, headers:{'Content-Type':'application/json'}});\n"
        "    return _origFetch(url, opts);\n"
        "  };\n"
        "</script>\n"
    )
    # 隱藏靜態頁面上的「排程狀態」按鈕（因無後端 server）
    static_css = "<style>#toggle-drawer-btn,#status-drawer{display:none!important;}</style>\n"
    html = template.replace("</head>", static_css + inject + "</head>", 1)
    return html


def update_readme_snippet(payload: dict[str, Any]) -> bool:
    if not README_MD_PATH.exists():
        return False
    readme = README_MD_PATH.read_text(encoding="utf-8")
    reports = payload["reports"]
    if not reports:
        return False

    # 在首頁顯示最新一筆報告（若是盤前且後面有帶匯率圖的最新盤後，一併呈現以便手機首頁直接看完整）
    snippet_items = [_render_report_md(reports[0], include_fx_image=True)]
    if not reports[0]["display"]["show_fx_chart"]:
        for r in reports[1:]:
            if r["display"]["show_fx_chart"]:
                snippet_items.append("")
                snippet_items.append(_render_report_md(r, include_fx_image=True))
                break

    block = (
        "<!-- LATEST_REPORT_START -->\n"
        "## 最新報告（自動更新）\n\n"
        f"> 基準日期：`{payload['today_tpe']}`（台北時間）｜狀態：{payload.get('footer_status') or '—'}｜[查看全部歷史報告 →](REPORT.md)\n\n"
        + "\n".join(snippet_items)
        + "\n<!-- LATEST_REPORT_END -->"
    )

    pattern = re.compile(r"<!-- LATEST_REPORT_START -->.*?<!-- LATEST_REPORT_END -->", re.S)
    if pattern.search(readme):
        new_readme = pattern.sub(lambda _: block, readme, count=1)
    else:
        # 插入在主標題後
        lines = readme.splitlines()
        if lines and lines[0].startswith("# "):
            new_readme = lines[0] + "\n\n" + block + "\n\n" + "\n".join(lines[1:]).lstrip("\n") + "\n"
        else:
            new_readme = block + "\n\n" + readme
    return _write_if_changed(README_MD_PATH, new_readme)


def main() -> int:
    db.init_db()
    payload = cli.build_display_payload()
    changed_files: list[str] = []

    if payload.get("fx_history_6m"):
        if _write_if_changed(SVG_PATH, build_fx_svg(payload["fx_history_6m"])):
            changed_files.append("docs/fx_6m.svg")

    if _write_if_changed(REPORT_MD_PATH, build_report_markdown(payload)):
        changed_files.append("REPORT.md")

    if _write_if_changed(INDEX_HTML_PATH, build_standalone_html(payload)):
        changed_files.append("docs/index.html")

    if update_readme_snippet(payload):
        changed_files.append("README.md")

    json_path = BASE_DIR / "data" / "display_payload.json"
    if _write_if_changed(json_path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n"):
        changed_files.append("data/display_payload.json")

    print(f"render_static 完成，異動檔案：{changed_files if changed_files else '無'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
