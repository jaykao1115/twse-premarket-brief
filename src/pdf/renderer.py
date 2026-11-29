"""將盤前結構化重點卡片渲染為單頁直式 9:16（450×800px）手機版 PDF 與目視檢查 PNG。"""

from __future__ import annotations

import html
import shutil
from pathlib import Path
from typing import Any

PDF_WIDTH_PX = 450
PDF_HEIGHT_PX = 800


def _esc(val: Any) -> str:
    return html.escape("" if val is None else str(val))


def _tone_color(tone: str) -> str:
    t = str(tone or "").lower()
    if t in {"bull", "up", "red"}:
        return "#f87171"  # 台股紅漲
    if t in {"bear", "down", "green"}:
        return "#4ade80"  # 台股綠跌
    return "#93c5fd"


def _tone_badge(tone: str) -> str:
    t = str(tone or "").lower()
    if t in {"bull", "up"}:
        return "background:rgba(239,68,68,0.16);color:#fca5a5;border:1px solid rgba(239,68,68,0.45);"
    if t in {"bear", "down"}:
        return "background:rgba(34,197,94,0.16);color:#86efac;border:1px solid rgba(34,197,94,0.45);"
    return "background:rgba(56,189,248,0.15);color:#7dd3fc;border:1px solid rgba(56,189,248,0.4);"


def build_mobile_html(card: dict[str, Any], compact_level: int = 0) -> str:
    date_str = _esc(card.get("date", ""))
    title = _esc(card.get("title", "台股盤前簡報"))
    bias_label = _esc(card.get("bias_label", "待確認"))
    bias_style = _tone_badge(card.get("bias_tone", "neutral"))
    regime = _esc(card.get("market_regime", "資料不足"))
    regime_note = _esc(card.get("regime_note", ""))
    strategy_summary = _esc(card.get("strategy_summary", ""))
    primary_risk = _esc(card.get("primary_risk", ""))
    sources_note = _esc(card.get("sources_note", "內容僅供研究參考，投資人應自行評估風險"))

    catalysts = (card.get("three_catalysts") or [])[:3]
    signals = (card.get("key_signals") or [])[:4]
    swing_5 = (card.get("swing_5") or [])[:5]
    daytrade_5 = (card.get("daytrade_5") or [])[:5]
    adoptions = (card.get("prev_review_adoption") or [])[:3]

    # 若內容偏長時僅微調間距，維持字體清晰可讀不硬塞縮字
    pad_y = max(7, 11 - compact_level * 2)
    gap_y = max(5, 8 - compact_level)
    body_fs = "10.5px" if compact_level == 0 else "10px"

    cat_html = "".join(
        f"""<div class="cat-item">
          <span class="cat-tag">{_esc(c.get('tag', '催化'))}</span>
          <span class="cat-text">{_esc(c.get('text', ''))}</span>
        </div>"""
        for c in catalysts
    )

    sig_html = "".join(
        f"""<div class="sig-box">
          <div class="sig-lbl">{_esc(s.get('label', ''))}</div>
          <div class="sig-val" style="color:{_tone_color(s.get('tone', 'flat'))}">{_esc(s.get('value', '--'))}</div>
        </div>"""
        for s in signals
    )

    swing_html = "".join(
        f"""<div class="stk-row">
          <span class="stk-code">{_esc(s.get('code', '----'))}</span>
          <span class="stk-name">{_esc(s.get('name', ''))}</span>
          <span class="stk-note">{_esc(s.get('note', ''))}</span>
        </div>"""
        for s in swing_5
    )

    dt_html = "".join(
        f"""<div class="stk-row">
          <span class="stk-code dt-code">{_esc(s.get('code', '----'))}</span>
          <span class="stk-name">{_esc(s.get('name', ''))}</span>
          <span class="stk-dir">{_esc(s.get('dir', ''))}</span>
          <span class="stk-note">{_esc(s.get('note', ''))}</span>
        </div>"""
        for s in daytrade_5
    )

    adopt_html = "".join(f"<li>{_esc(a)}</li>" for a in adoptions)

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="UTF-8" />
<style>
  @page {{
    size: {PDF_WIDTH_PX}px {PDF_HEIGHT_PX}px;
    margin: 0;
  }}
  * {{
    box-sizing: border-box;
    margin: 0;
    padding: 0;
  }}
  html, body {{
    width: {PDF_WIDTH_PX}px;
    height: {PDF_HEIGHT_PX}px;
    overflow: hidden;
    background: #0b101b;
    color: #e5e7eb;
    font-family: "Noto Sans CJK TC", "Noto Sans TC", "PingFang TC", "Microsoft JhengHei", sans-serif;
    font-size: {body_fs};
    line-height: 1.36;
    -webkit-print-color-adjust: exact;
    print-color-adjust: exact;
  }}
  .page {{
    width: {PDF_WIDTH_PX}px;
    height: {PDF_HEIGHT_PX}px;
    padding: {pad_y}px 14px {pad_y}px 14px;
    display: flex;
    flex-direction: column;
    gap: {gap_y}px;
    background: radial-gradient(circle at top right, rgba(56,189,248,0.12), transparent 42%), #0b101b;
  }}
  .header {{
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    border-bottom: 1px solid #1e293b;
    padding-bottom: 7px;
  }}
  .brand-kicker {{
    font-size: 9px;
    letter-spacing: 0.08em;
    color: #38bdf8;
    font-weight: 700;
    text-transform: uppercase;
  }}
  .main-title {{
    font-size: 17px;
    font-weight: 700;
    color: #ffffff;
    margin-top: 1px;
  }}
  .date-pill {{
    font-size: 10.5px;
    font-weight: 700;
    color: #f8fafc;
    background: #172033;
    border: 1px solid #334155;
    padding: 3px 8px;
    border-radius: 6px;
    text-align: right;
  }}
  .stance-bar {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    background: #111827;
    border: 1px solid #1f2937;
    border-radius: 8px;
    padding: 6px 9px;
  }}
  .bias-pill {{
    font-size: 11px;
    font-weight: 700;
    padding: 2px 8px;
    border-radius: 999px;
    white-space: nowrap;
  }}
  .regime-txt {{
    font-size: 10px;
    color: #cbd5e1;
    text-align: right;
  }}
  .card {{
    background: #111827;
    border: 1px solid #1f2937;
    border-radius: 8px;
    padding: 7px 9px;
  }}
  .sec-title {{
    font-size: 10.5px;
    font-weight: 700;
    color: #7dd3fc;
    margin-bottom: 4px;
    display: flex;
    align-items: center;
    justify-content: space-between;
  }}
  .cat-list {{
    display: flex;
    flex-direction: column;
    gap: 3px;
  }}
  .cat-item {{
    display: flex;
    align-items: baseline;
    gap: 5px;
  }}
  .cat-tag {{
    font-size: 9px;
    font-weight: 700;
    color: #fbbf24;
    background: rgba(245,158,11,0.14);
    border: 1px solid rgba(245,158,11,0.35);
    border-radius: 4px;
    padding: 0 4px;
    flex-shrink: 0;
  }}
  .cat-text {{
    color: #f1f5f9;
  }}
  .sig-grid {{
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 5px;
  }}
  .sig-box {{
    background: #0b101b;
    border: 1px solid #1e293b;
    border-radius: 6px;
    padding: 4px 5px;
    text-align: center;
  }}
  .sig-lbl {{
    font-size: 8.8px;
    color: #94a3b8;
  }}
  .sig-val {{
    font-size: 10px;
    font-weight: 700;
    margin-top: 1px;
  }}
  .strategy-box {{
    color: #e2e8f0;
    font-size: 10px;
  }}
  .stk-list {{
    display: flex;
    flex-direction: column;
    gap: 2.5px;
  }}
  .stk-row {{
    display: flex;
    align-items: baseline;
    gap: 5px;
    font-size: 9.8px;
    border-bottom: 1px dashed rgba(51,65,85,0.45);
    padding-bottom: 2px;
  }}
  .stk-row:last-child {{
    border-bottom: none;
    padding-bottom: 0;
  }}
  .stk-code {{
    font-weight: 700;
    color: #38bdf8;
    width: 34px;
    flex-shrink: 0;
  }}
  .dt-code {{
    color: #fbbf24;
  }}
  .stk-name {{
    font-weight: 600;
    color: #f8fafc;
    width: 68px;
    flex-shrink: 0;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}
  .stk-dir {{
    font-size: 8.8px;
    color: #fca5a5;
    background: rgba(239,68,68,0.12);
    border-radius: 3px;
    padding: 0 3px;
    flex-shrink: 0;
  }}
  .stk-note {{
    color: #cbd5e1;
    flex: 1;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}
  .risk-card {{
    background: rgba(127,29,29,0.22);
    border: 1px solid rgba(239,68,68,0.38);
    border-radius: 8px;
    padding: 6px 9px;
  }}
  .risk-title {{
    font-size: 10px;
    font-weight: 700;
    color: #fca5a5;
    margin-bottom: 2px;
  }}
  .adopt-list {{
    padding-left: 14px;
    font-size: 9.6px;
    color: #cbd5e1;
  }}
  .adopt-list li {{
    margin-bottom: 1.5px;
  }}
  .footer {{
    margin-top: auto;
    border-top: 1px solid #1e293b;
    padding-top: 4px;
    font-size: 8.4px;
    color: #94a3b8;
    text-align: center;
  }}
</style>
</head>
<body>
  <div class="page" id="pdfPageRoot">
    <header class="header">
      <div>
        <div class="brand-kicker">TWSE PRE-MARKET BRIEF • 9:16 MOBILE</div>
        <h1 class="main-title">{title}</h1>
      </div>
      <div class="date-pill">{date_str}</div>
    </header>

    <div class="stance-bar">
      <span class="bias-pill" style="{bias_style}">{bias_label}</span>
      <span class="regime-txt">市場狀態：<strong>{regime}</strong>｜{regime_note}</span>
    </div>

    <section class="card">
      <div class="sec-title"><span>三大催化劑</span><span style="font-size:8.5px;color:#94a3b8;">非五則新聞清單</span></div>
      <div class="cat-list">{cat_html}</div>
    </section>

    <section class="card">
      <div class="sec-title"><span>關鍵指數／夜盤／美股連動訊號</span></div>
      <div class="sig-grid">{sig_html}</div>
    </section>

    <section class="card">
      <div class="sec-title"><span>今日策略與 v6 風控摘要</span></div>
      <div class="strategy-box">{strategy_summary}</div>
    </section>

    <section class="card">
      <div class="sec-title"><span>波段關注 5 檔</span><span style="font-size:8.5px;color:#94a3b8;">1–3 個月觀察</span></div>
      <div class="stk-list">{swing_html}</div>
    </section>

    <section class="card">
      <div class="sec-title"><span>當沖觀察 5 檔</span><span style="font-size:8.5px;color:#94a3b8;">開盤 10–15 分條件式驗證</span></div>
      <div class="stk-list">{dt_html}</div>
    </section>

    <section class="risk-card">
      <div class="risk-title">首要風險提示</div>
      <div style="font-size:9.8px;color:#fee2e2;">{primary_risk}</div>
    </section>

    <section class="card">
      <div class="sec-title"><span>前一交易日檢討與策略採納重點</span></div>
      <ul class="adopt-list">{adopt_html}</ul>
    </section>

    <footer class="footer">{sources_note}</footer>
  </div>
</body>
</html>"""


def _resolve_chrome_executable() -> str | None:
    for candidate in ("google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(candidate)
        if found:
            return found
    return None


def render_mobile_pdf(
    card: dict[str, Any],
    output_pdf: Path,
    preview_png: Path,
) -> dict[str, Any]:
    """在暫存區渲染單頁 9:16 PDF 與目視檢查 PNG，並自動確認 DOM 無垂直溢出。"""
    output_pdf.parent.mkdir(parents=True, exist_ok=True)
    preview_png.parent.mkdir(parents=True, exist_ok=True)
    chrome_path = _resolve_chrome_executable()

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        launch_kwargs: dict[str, Any] = {"args": ["--no-sandbox", "--disable-gpu"]}
        if chrome_path:
            launch_kwargs["executable_path"] = chrome_path
        browser = p.chromium.launch(**launch_kwargs)
        try:
            page = browser.new_page(
                viewport={"width": PDF_WIDTH_PX, "height": PDF_HEIGHT_PX},
                device_scale_factor=2,
            )
            overflow_px = 0
            used_compact = 0
            for compact in (0, 1, 2):
                used_compact = compact
                page.set_content(build_mobile_html(card, compact_level=compact), wait_until="load")
                metrics = page.evaluate(
                    """() => {
                      const el = document.getElementById('pdfPageRoot');
                      return { scrollHeight: el.scrollHeight, clientHeight: el.clientHeight };
                    }"""
                )
                overflow_px = max(0, int(metrics["scrollHeight"]) - int(metrics["clientHeight"]))
                if overflow_px == 0:
                    break

            page.screenshot(path=str(preview_png), full_page=False)
            page.pdf(
                path=str(output_pdf),
                width=f"{PDF_WIDTH_PX}px",
                height=f"{PDF_HEIGHT_PX}px",
                print_background=True,
                margin={"top": "0px", "right": "0px", "bottom": "0px", "left": "0px"},
                page_ranges="1",
            )
        finally:
            browser.close()

    return {
        "pdf_path": str(output_pdf),
        "preview_png_path": str(preview_png),
        "compact_level": used_compact,
        "dom_overflow_px": overflow_px,
    }
