"""集中管理台股盤前分析簡報設定、檔名規則與 v6 不可覆寫風控參數。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TAIPEI_TZ = ZoneInfo("Asia/Taipei")
US_EASTERN_TZ = ZoneInfo("America/New_York")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROMPT_PATH = PROJECT_ROOT / "prompts" / "premarket_prompt.txt"
REPORTS_DIR = PROJECT_ROOT / "reports"
SCRATCH_DIR = PROJECT_ROOT / ".tmp"

DISCLAIMER_TEXT = "內容僅供研究參考，投資人應自行評估風險"

# 現行 v6 交易與風控基準（嚴守，不得因試算表提議自行放寬）
V6_RISK_GUARDRAILS = {
    "ledger_initial_capital_twd": 100_000,
    "reset_capital_allowed": False,
    "general_daily_two_way_limit_twd": 300_000,
    "settlement_rule": "T+2",
    "intraday_odd_lot_sell_allowed": False,
    "ai_whole_lot_daytrade": {
        "buy_limit_twd": 300_000,
        "two_way_limit_twd": 600_000,
        "max_trades_per_day": 1,
        "max_lots_per_trade": 1,
        "entry_before_taipei": "10:30",
        "max_price_twd": 300,
        "min_volume_ratio": 3.0,
        "stop_loss_pct": 3.0,
        "min_net_rr": 1.5,
        "stress_risk_pct": 12.0,
        "force_exit_from_taipei": "13:20",
        "requires_valid_unexpired_model_target": True,
        "fallback_notice": "整張AI當沖等待有效模型預測目標",
    },
    "odd_lot_v6": {
        "entry_window_taipei": "12:00-13:00",
        "stop_loss_pct": 3.0,
        "take_profit_pct": 6.0,
        "risk_per_trade_pct": 0.7,
        "max_positions": 3,
        "max_holding_trading_days": 3,
    },
    "circuit_breakers": {
        "intraday_equity_drawdown_stop_buy_pct": 1.5,
        "consecutive_stop_loss_stop_buy_count": 2,
    },
}

# Google Sheet 保護規則（嚴格禁止寫入的頁籤）
PROTECTED_SHEETS = {
    "交易紀錄",
    "決策紀錄",
    "策略參數",
    "分析報告",
    "PL_成交紀錄",
    "PL_交易決策",
    "PL_每日日結",
    "PL_目前持股",
    "PL_策略設定",
}


# 量化選股與語意驗證硬性護欄（對齊 twse_quant 凍結規格）
QUANT_GUARDRAILS = {
    "max_price_twd": 300.0,
    "swing_min_adv20_twd": 30_000_000.0,
    "daytrade_min_adv20_twd": 100_000_000.0,
    "price_mismatch_tolerance_pct": 0.02,
}

NON_COMMON_CATEGORIES: frozenset[str] = frozenset(
    {
        "ETF",
        "ETN",
        "上櫃ETF",
        "上櫃指數股票型基金(ETF)",
        "存託憑證",
        "受益證券",
        "特別股",
        "Index",
        "大盤",
    }
)

FINANCIAL_CATEGORIES: frozenset[str] = frozenset(
    {
        "金融保險",
        "金融保險業",
        "金融業",
    }
)

KNOWN_FINANCIAL_CODES: frozenset[str] = frozenset(
    {
        "2801", "2807", "2809", "2812", "2816", "2820", "2823", "2827",
        "2831", "2832", "2833", "2834", "2836", "2837", "2838", "2845",
        "2847", "2849", "2850", "2851", "2852", "2854", "2855", "2856",
        "2867", "2880", "2881", "2882", "2883", "2884", "2885", "2886",
        "2887", "2888", "2889", "2890", "2891", "2892", "2897",
        "5854", "5876", "5880", "6004", "6005", "6012", "6024",
    }
)

NON_FINANCIAL_28_58_EXCEPTIONS: frozenset[str] = frozenset({"2841", "5871"})


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str
    gemini_model: str
    gemini_models: tuple[str, ...]
    gemini_use_search_grounding: bool
    telegram_bot_token: str
    telegram_chat_id: str
    google_sheet_id: str
    google_service_account_json: str
    gdrive_folder_id: str
    postmarket_archive_base_url: str
    enable_ai_discussion_append: bool
    finmind_token: str = ""
    strategy_spec_path: str = ""


def _parse_model_list(primary_raw: str, fallback_raw: str) -> tuple[str, ...]:
    combined = f"{primary_raw},{fallback_raw}"
    seen: list[str] = []
    for item in combined.split(","):
        m = item.strip()
        if m and m not in seen:
            seen.append(m)
    if not seen:
        seen = ["gemini-2.5-flash", "gemini-2.5-flash-lite"]
    return tuple(seen)


def load_settings() -> Settings:
    primary_raw = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    fallback_raw = os.getenv("GEMINI_FALLBACK_MODELS", "gemini-2.5-flash-lite").strip()
    models = _parse_model_list(primary_raw, fallback_raw)
    return Settings(
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=models[0],
        gemini_models=models,
        gemini_use_search_grounding=os.getenv("GEMINI_USE_SEARCH_GROUNDING", "true").lower() == "true",
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
        google_sheet_id=os.getenv(
            "GOOGLE_SHEET_ID",
            "11Pi44HdIPnsGUYsditSR6vJKDHpK2adDD95bH-zvpQY",
        ).strip(),
        google_service_account_json=os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip(),
        gdrive_folder_id=os.getenv("GDRIVE_FOLDER_ID", "").strip(),
        postmarket_archive_base_url=os.getenv("POSTMARKET_ARCHIVE_BASE_URL", "").strip().rstrip("/"),
        enable_ai_discussion_append=os.getenv("ENABLE_AI_DISCUSSION_APPEND", "false").lower() == "true",
        finmind_token=os.getenv("FINMIND_TOKEN", "").strip(),
        strategy_spec_path=os.getenv("WINNING_STRATEGY_PATH", "").strip(),
    )


def taipei_now() -> datetime:
    return datetime.now(TAIPEI_TZ)


def output_filenames(target_date: str) -> dict[str, str]:
    """依指定日期 YYYY-MM-DD 回傳唯一標準交付檔名。"""
    return {
        "markdown": f"台股盤前簡報_{target_date}.md",
        "pdf": f"台股盤前簡報_{target_date}_手機版.pdf",
        "watchlist_json": f"watchlist_{target_date}.json",
        "facts_json": f"market_facts_{target_date}.json",
    }
