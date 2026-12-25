"""台股盤前分析簡報主控流程（twse-premarket-brief）。

執行步驟：
1. 載入前一交易日盤後檢討與共用策略試算表（嚴守保護規則）。
2. 蒐集跨市場行情、TWSE 前日收盤與 5/20 日均量、TAIFEX 與新聞候選。
3. 呼叫 Gemini API 產出完整 Markdown、9:16 卡片 JSON 與觀察股 JSON（或 --sample 驗證）。
4. 於暫存區渲染單頁直式 9:16 手機版 PDF 並執行嚴格機械／文字層／目視檢查。
5. 驗證全數通過後寫入最終唯一交付檔，必要時追加 AI討論、備份 Drive 與推播 Telegram。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import traceback
from pathlib import Path
from typing import Any

from src.ai.analyzer import build_verification_sample, generate_premarket_analysis
from src.collectors.chip_panel import build_chip_history_panel
from src.collectors.history_loader import load_previous_postmarket_review
from src.collectors.market_data import check_taiwan_trading_day, collect_all_premarket_facts
from src.collectors.sheets_client import append_ai_discussion_row, read_shared_strategy_sheets
from src.config import REPORTS_DIR, SCRATCH_DIR, Settings, load_settings, output_filenames, taipei_now
from src.notifiers.gdrive import upload_to_gdrive
from src.notifiers.telegram import send_telegram_brief, send_telegram_error_alert
from src.pdf.renderer import render_mobile_pdf
from src.pdf.verifier import verify_mobile_pdf, verify_watchlist_semantics
from src.quant.screener import load_strategy_spec, screen_from_market_facts

MAX_ANALYSIS_ATTEMPTS = 3


def _github_run_url() -> str:
    server = os.getenv("GITHUB_SERVER_URL", "").strip().rstrip("/")
    repo = os.getenv("GITHUB_REPOSITORY", "").strip().strip("/")
    run_id = os.getenv("GITHUB_RUN_ID", "").strip()
    if server and repo and run_id:
        return f"{server}/{repo}/actions/runs/{run_id}"
    return ""


def _notify_failure(
    settings: Settings,
    target_date: str,
    stage: str,
    reason: str,
    dry_run: bool,
) -> None:
    if dry_run:
        print("DRY-RUN 模式：已略過失敗告警 Telegram 推播。")
        return
    alert_res = send_telegram_error_alert(
        settings=settings,
        target_date=target_date,
        stage=stage,
        reason=reason,
        run_url=_github_run_url(),
    )
    print("Telegram 失敗告警狀態:", json.dumps(alert_res, ensure_ascii=False))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="台股盤前分析簡報自動化產製與推播")
    parser.add_argument(
        "--date",
        default=taipei_now().strftime("%Y-%m-%d"),
        help="目標交易日（YYYY-MM-DD，預設為台北今日）",
    )
    parser.add_argument(
        "--sample",
        action="store_true",
        help="使用本地驗證範本測試渲染、PDF 機械與視覺檢查（不呼叫 Gemini API）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="僅產出與驗證檔案，不推播 Telegram、不寫入 Google 試算表與 Drive",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="強制執行（略過台股開盤日檢核）",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    target_date: str = args.date

    if not args.force and not args.sample:
        trading_day = check_taiwan_trading_day(target_date)
        if not trading_day.get("is_trading_day", True):
            print(
                f"[SKIP] {target_date} 台股未開盤（{trading_day.get('reason', '休市')}，"
                f"來源：{trading_day.get('source', 'unknown')}），略過本日盤前簡報排程。"
            )
            return 0

    settings = load_settings()
    names = output_filenames(target_date)

    scratch_dir = SCRATCH_DIR / target_date
    if scratch_dir.exists():
        shutil.rmtree(scratch_dir)
    scratch_dir.mkdir(parents=True, exist_ok=True)

    try:
        print(f"[1/6] 回溯前一交易日盤後檢討 & 讀取共用試算表 ({target_date})...")
        prev_review = load_previous_postmarket_review(settings, target_date)
        sheets = read_shared_strategy_sheets(settings)

        print("[2/6] 蒐集盤前跨市場、TWSE 與新聞資料，並執行確定性量化初篩...")
        if args.sample:
            facts = {
                "target_date": target_date,
                "collected_at_taipei": taipei_now().strftime("%Y-%m-%d %H:%M:%S Asia/Taipei"),
                "mode": "sample_offline",
            }
        else:
            facts = collect_all_premarket_facts(target_date, finmind_token=settings.finmind_token)
            spec = load_strategy_spec(settings.strategy_spec_path or None)
            chip_panel = build_chip_history_panel(
                as_of_date=target_date,
                mode="premarket",
                reports_dir=REPORTS_DIR,
                current_snapshot=facts,
            )
            facts["quant_screening"] = screen_from_market_facts(
                facts,
                strategy_spec=spec,
                chip_panel=chip_panel if chip_panel.get("stocks") else None,
            )

        max_attempts = 1 if args.sample else MAX_ANALYSIS_ATTEMPTS
        validation_feedback: list[str] | None = None
        analysis: dict[str, Any] = {}
        verify_info: dict[str, Any] = {}
        semantic_info: dict[str, Any] = {}
        scratch_pdf = scratch_dir / names["pdf"]
        scratch_png = scratch_dir / f"preview_{target_date}.png"

        for attempt in range(1, max_attempts + 1):
            attempt_suffix = f"（第 {attempt}/{max_attempts} 次）" if max_attempts > 1 else ""
            print(f"[3/6] 執行盤前分析與紅隊檢核{attempt_suffix}...")
            if args.sample:
                analysis = build_verification_sample(target_date, facts, prev_review, sheets)
            elif validation_feedback:
                analysis = generate_premarket_analysis(
                    settings,
                    target_date,
                    facts,
                    prev_review,
                    sheets,
                    validation_feedback=validation_feedback,
                )
            else:
                analysis = generate_premarket_analysis(settings, target_date, facts, prev_review, sheets)

            print(f"[4/6] 於暫存區渲染單頁直式 9:16 手機版 PDF 並執行機械與語意驗證{attempt_suffix}...")
            mobile_card = analysis["mobile_card"]
            mobile_card["date"] = target_date
            render_info = render_mobile_pdf(mobile_card, scratch_pdf, scratch_png)
            verify_info = verify_mobile_pdf(
                pdf_path=scratch_pdf,
                preview_png=scratch_png,
                target_date=target_date,
                expected_title=mobile_card.get("title", "台股盤前簡報"),
                dom_overflow_px=render_info["dom_overflow_px"],
            )
            print("PDF 驗證結果:", json.dumps(verify_info, ensure_ascii=False))

            semantic_info = verify_watchlist_semantics(
                watchlist=analysis.get("watchlist", {}),
                market_facts=facts,
                markdown_report=analysis.get("markdown_report", ""),
                max_price=300.0,
            )
            print("觀察股語意驗證結果:", json.dumps(semantic_info, ensure_ascii=False))

            if verify_info["passed"] and semantic_info["passed"]:
                break

            combined_errors: list[str] = []
            if not verify_info["passed"]:
                combined_errors.extend(f"[PDF驗證] {err}" for err in verify_info.get("errors", []))
            if not semantic_info["passed"]:
                combined_errors.extend(f"[語意驗證] {err}" for err in semantic_info.get("errors", []))

            if attempt < max_attempts:
                validation_feedback = combined_errors
                print(
                    f"⚠️ 第 {attempt}/{max_attempts} 次驗證未通過，將附帶錯誤回饋重新呼叫 Gemini：{combined_errors}",
                    file=sys.stderr,
                )
                continue

            if not verify_info["passed"]:
                print("❌ PDF 驗證未通過，中止交付：", verify_info["errors"], file=sys.stderr)
                _notify_failure(
                    settings=settings,
                    target_date=target_date,
                    stage="PDF 機械與版面驗證",
                    reason="; ".join(verify_info.get("errors", [])) or "PDF 驗證未通過",
                    dry_run=args.dry_run,
                )
                return 1

            print("❌ 觀察股語意驗證未通過，中止交付：", semantic_info["errors"], file=sys.stderr)
            _notify_failure(
                settings=settings,
                target_date=target_date,
                stage="觀察股語意驗證",
                reason="; ".join(semantic_info.get("errors", [])) or "語意驗證未通過",
                dry_run=args.dry_run,
            )
            return 1

        print("[5/6] 寫入最終唯一交付檔...")
        out_dir = REPORTS_DIR / target_date
        out_dir.mkdir(parents=True, exist_ok=True)
        final_md = out_dir / names["markdown"]
        final_pdf = out_dir / names["pdf"]
        final_watchlist = out_dir / names["watchlist_json"]
        final_facts = out_dir / names["facts_json"]

        final_md.write_text(analysis["markdown_report"], encoding="utf-8")
        shutil.copy2(scratch_pdf, final_pdf)
        final_watchlist.write_text(
            json.dumps(analysis.get("watchlist", {}), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        final_facts.write_text(
            json.dumps(facts, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        # 同步保存一份 latest 指標檔，方便盤後檢討或外部腳本查閱
        latest_meta = REPORTS_DIR / "latest.json"
        latest_meta.write_text(
            json.dumps(
                {
                    "date": target_date,
                    "markdown": f"{target_date}/{names['markdown']}",
                    "pdf": f"{target_date}/{names['pdf']}",
                    "watchlist": f"{target_date}/{names['watchlist_json']}",
                    "verified": verify_info,
                    "semantic_verified": semantic_info,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        print("[6/6] 通知推播與雲端備份...")
        if args.dry_run:
            print("DRY-RUN 模式：已略過 Telegram 推播、Google Drive 備份與 AI討論寫入。")
        else:
            disc_res = append_ai_discussion_row(settings, analysis.get("ai_discussion_reply"))
            print("AI討論寫入狀態:", json.dumps(disc_res, ensure_ascii=False))

            gdrive_res = upload_to_gdrive(settings, [final_md, final_pdf])
            print("Google Drive 備份狀態:", json.dumps(gdrive_res, ensure_ascii=False))

            tg_res = send_telegram_brief(
                settings=settings,
                summary_text=analysis.get("telegram_summary", f"台股盤前簡報 {target_date}"),
                pdf_path=final_pdf,
                caption=f"📱 台股盤前簡報（{target_date}）單頁直式 9:16 手機版 PDF",
            )
            print("Telegram 推播狀態:", json.dumps(tg_res, ensure_ascii=False))

        print(f"✅ 盤前簡報交付完成：\n  - {final_md}\n  - {final_pdf}")
        return 0
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        _notify_failure(
            settings=settings,
            target_date=target_date,
            stage="排程執行例外",
            reason=f"{type(exc).__name__}: {exc}",
            dry_run=args.dry_run,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
