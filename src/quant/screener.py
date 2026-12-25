"""純 Python 標準函式庫實作之確定性台股盤前選股篩選器。

嚴格實作凍結規格 `winning_strategy.json`：
- Swing 主策略：`sw_sector_flow_20d_k5`（20日持有、Top-5、不追高、deploy_with_caution）
- Swing 擇時備選：`sw_rg_comp_lowvol_20d_k5`（regime_not_risk_off 門檻）
- Daytrade 觀察名單：`dt_selective_regime_k3`（regime_risk_on 門檻、min_score >= 0.85、Top-3；
  實證 Locked OOS 淨年化報酬為 -81.17%，僅作高流動性觀察名單，禁止自動當沖）
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
from pathlib import Path
from statistics import NormalDist
from typing import Any

from src.collectors.chip_panel import (
    compute_main_force_accum_5d_adv20,
    compute_whale_accum_tdcc,
)
from src.config import (
    FINANCIAL_CATEGORIES,
    KNOWN_FINANCIAL_CODES,
    NON_COMMON_CATEGORIES,
    NON_FINANCIAL_28_58_EXCEPTIONS,
)

_NORMAL_DIST = NormalDist(mu=0.0, sigma=1.0)
_COMMON_CODE_RE = re.compile(r"^[1-9]\d{3}$")

DEFAULT_WINNING_STRATEGY: dict[str, Any] = {
    "schema_version": "1.0",
    "frozen_at": "2026-11-29T11:26:27Z",
    "universe_guardrails": {
        "max_price": 300.0,
        "adv20_min_twd": 30_000_000.0,
        "daytrade_adv20_min_twd": 100_000_000.0,
        "common_stock_only": True,
        "exclude_financials": True,
        "exclude_punish": True,
        "exclude_notice": False,
        "exclude_etf_and_tdr": True,
        "daytrade_require_not_suspended": True,
        "skip_limit_up_open": True,
    },
    "swing_strategy": {
        "strategy_id": "sw_sector_flow_20d_k5",
        "name": "Swing Sector-RS + Flow Rotation 20d (Top-5)",
        "mode": "swing",
        "deploy_recommendation": "deploy_with_caution",
        "normalization": "cross_sectional_rank_gaussian",
        "factors": {
            "industry_rs_20d": 0.22,
            "main_force_accum_5d_adv20": 0.23,
            "whale_accum_tdcc": 0.18,
            "inst_flow_5d_adv20": 0.10,
            "risk_adj_rs_20d": 0.15,
            "low_vol_20d": 0.12,
        },
        "anti_chase_filters": {
            "max_ret_1d": 0.06,
            "max_ret_5d": 0.15,
            "min_ret_1d": None,
            "require_above_ma20": False,
            "require_positive_inst_flow": False,
            "exclude_prior_limit_up_lock": True,
            "min_score_threshold": None,
        },
        "guardrails": {
            "max_price": 300.0,
            "min_adv20_twd": 30_000_000.0,
            "common_stock_only": True,
            "exclude_financials": True,
            "exclude_punish": True,
            "exclude_daytrade_suspended": False,
        },
        "top_k": 5,
        "holding_days": 20,
        "regime_gate": {
            "enabled": False,
            "gate_column": None,
            "mode": "none",
            "risk_off_exposure": 0.0,
        },
    },
    "swing_regime_gated_strategy": {
        "strategy_id": "sw_rg_comp_lowvol_20d_k5",
        "name": "Swing Regime-Gated (Composite) Low-Vol RS+Value 20d",
        "mode": "swing",
        "deploy_recommendation": "deploy_with_caution",
        "normalization": "cross_sectional_rank_gaussian",
        "factors": {
            "risk_adj_rs_20d": 0.25,
            "risk_adj_rs_60d": 0.20,
            "low_vol_20d": 0.25,
            "dividend_yield_fac": 0.15,
            "book_to_price": 0.15,
        },
        "anti_chase_filters": {
            "max_ret_1d": 0.05,
            "max_ret_5d": 0.12,
            "min_ret_1d": None,
            "require_above_ma20": False,
            "require_positive_inst_flow": False,
            "exclude_prior_limit_up_lock": True,
            "min_score_threshold": None,
        },
        "guardrails": {
            "max_price": 300.0,
            "min_adv20_twd": 30_000_000.0,
            "common_stock_only": True,
            "exclude_financials": True,
            "exclude_punish": True,
            "exclude_daytrade_suspended": False,
        },
        "top_k": 5,
        "holding_days": 20,
        "regime_gate": {
            "enabled": True,
            "gate_column": "regime_not_risk_off",
            "mode": "binary_signal_suppression",
            "risk_off_exposure": 0.0,
        },
    },
    "daytrade_strategy": {
        "strategy_id": "dt_selective_regime_k3",
        "name": "Daytrade Selective High-Conviction Regime-Gated (Top-3)",
        "mode": "daytrade",
        "deploy_recommendation": "watchlist_only_no_auto_trade",
        "empirical_viability": "negative_net_ev",
        "honest_assessment": (
            "Locked OOS net CAGR is -81.17% (Sharpe -6.74) after TWSE 0.15% daytrade STT, "
            "0.28x commission, tick spread, and 10bps/side slippage. Daily-bar T-1 signals "
            "do not overcome intraday round-trip friction; use only as a liquidity-screened "
            "watchlist / paper-trade observation, NOT automated daytrading."
        ),
        "normalization": "cross_sectional_rank_gaussian",
        "factors": {
            "anti_chase_5d": 0.25,
            "main_force_accum_5d_adv20": 0.20,
            "inst_net_val_adv20": 0.20,
            "ft_consensus_strength": 0.15,
            "whale_accum_tdcc": 0.05,
            "vol_surge_20d": 0.15,
        },
        "anti_chase_filters": {
            "max_ret_1d": 0.05,
            "max_ret_5d": None,
            "min_ret_1d": None,
            "require_above_ma20": False,
            "require_positive_inst_flow": False,
            "exclude_prior_limit_up_lock": True,
            "min_score_threshold": 0.85,
        },
        "guardrails": {
            "max_price": 300.0,
            "min_adv20_twd": 100_000_000.0,
            "common_stock_only": True,
            "exclude_financials": True,
            "exclude_punish": True,
            "exclude_daytrade_suspended": True,
        },
        "top_k": 3,
        "holding_days": 1,
        "exit_rules": {
            "name": "dt_atr_sl1p5",
            "type": "atr_scaled",
            "holding_days": 1,
            "sl_mode": "atr",
            "atr_window": 14,
            "sl_atr_mult": 1.5,
            "sl_clip": [0.02, 0.06],
        },
        "regime_gate": {
            "enabled": True,
            "gate_column": "regime_risk_on",
            "mode": "binary_signal_suppression",
            "risk_off_exposure": 0.0,
        },
    },
}


def load_strategy_spec(path: Path | str | None = None) -> dict[str, Any]:
    """載入凍結策略規格（優先讀取指定路徑或 WINNING_STRATEGY_PATH，否則回傳內嵌凍結版本）。"""
    candidate = path or os.getenv("WINNING_STRATEGY_PATH", "").strip()
    if candidate:
        p = Path(candidate)
        if p.is_file():
            with p.open("r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict) and "swing_strategy" in loaded and "daytrade_strategy" in loaded:
                return loaded
    return copy.deepcopy(DEFAULT_WINNING_STRATEGY)


def _is_finite(val: Any) -> bool:
    if val is None or isinstance(val, bool):
        return False
    try:
        return math.isfinite(float(val))
    except (TypeError, ValueError):
        return False


def is_common_stock(code: str, industry_category: str = "") -> bool:
    """檢查是否為台股 4 碼普通股（排除 ETF 00xx、TDR 91xx 與非普通股類別）。"""
    c = str(code or "").strip()
    if not _COMMON_CODE_RE.match(c):
        return False
    if c.startswith("91"):
        return False
    cat = str(industry_category or "").strip()
    if cat and cat in NON_COMMON_CATEGORIES:
        return False
    return True


def is_financial_stock(code: str, industry_category: str = "") -> bool:
    """檢查是否為金融股（對齊 twse_quant.config，保留 2841/5871 非金融例外）。"""
    c = str(code or "").strip()
    cat = str(industry_category or "").strip()
    if cat and cat in FINANCIAL_CATEGORIES:
        return True
    if c in NON_FINANCIAL_28_58_EXCEPTIONS:
        return False
    if c in KNOWN_FINANCIAL_CODES:
        return True
    return c[:2] in {"28", "58"}


def rank_gaussian(values: dict[str, float], min_valid: int = 5) -> dict[str, float]:
    """橫斷面 Rank-Gaussian 標準化（與 scipy.stats.norm.ppf((r - 0.5) / n) 完全一致，支援並列平均排名）。"""
    finite_items: list[tuple[str, float]] = [
        (k, float(v)) for k, v in values.items() if _is_finite(v)
    ]
    n = len(finite_items)
    if n < min_valid:
        return {}

    # 依值由小到大排序，並以 code 作為確定性 tie-breaker
    finite_items.sort(key=lambda kv: (kv[1], kv[0]))

    # 計算 average ranks (1-indexed)
    ranks: dict[str, float] = {}
    i = 0
    while i < n:
        j = i + 1
        while j < n and finite_items[j][1] == finite_items[i][1]:
            j += 1
        avg_rank = (i + 1 + j) / 2.0
        for idx in range(i, j):
            ranks[finite_items[idx][0]] = avg_rank
        i = j

    out: dict[str, float] = {}
    for code, r in ranks.items():
        u = min(max((r - 0.5) / n, 1e-6), 1.0 - 1e-6)
        out[code] = _NORMAL_DIST.inv_cdf(u)
    return out


def compute_regime_state(market_facts: dict[str, Any]) -> dict[str, Any]:
    """依 twse_quant 5-pillar 規則計算盤前市場狀態（risk_on / neutral / risk_off）。"""
    fmtqik = market_facts.get("twse_prev_close") or {}
    latest_mkt = fmtqik.get("latest") or {}
    taiex_flat = market_facts.get("taiex") if isinstance(market_facts.get("taiex"), dict) else {}
    mi_index = market_facts.get("mi_index") or {}
    breadth = mi_index.get("breadth") or {}
    t86 = market_facts.get("twse_t86_latest") or {}
    cross = market_facts.get("cross_market") or []

    # P1: TAIEX > MA20
    taiex_close = latest_mkt.get("taiex") if _is_finite(latest_mkt.get("taiex")) else taiex_flat.get("close")
    taiex_ma20 = fmtqik.get("taiex_ma20") if _is_finite(fmtqik.get("taiex_ma20")) else taiex_flat.get("ma20")
    if _is_finite(taiex_close) and _is_finite(taiex_ma20):
        p1 = 1.0 if float(taiex_close) > float(taiex_ma20) else 0.0
    else:
        p1 = 0.5

    # P2: breadth_up_ratio >= 0.45
    b_up = breadth.get("up") if _is_finite(breadth.get("up")) else taiex_flat.get("breadth_up")
    b_down = breadth.get("down") if _is_finite(breadth.get("down")) else taiex_flat.get("breadth_down")
    if _is_finite(b_up) and _is_finite(b_down) and (float(b_up) + float(b_down)) > 0:
        b_ratio = float(b_up) / (float(b_up) + float(b_down))
        p2 = 1.0 if b_ratio >= 0.45 else 0.0
    else:
        b_ratio = None
        p2 = 0.5

    # P3: turnover_ratio_20d >= 0.80
    latest_val_bn = latest_mkt.get("trade_value_billion_twd")
    avg_20d_bn = fmtqik.get("avg_20d_value_twd_billion")
    if _is_finite(latest_val_bn) and _is_finite(avg_20d_bn) and float(avg_20d_bn) > 0:
        to_ratio = float(latest_val_bn) / float(avg_20d_bn)
        p3 = 1.0 if to_ratio >= 0.80 else 0.0
    else:
        to_ratio = None
        p3 = 0.5

    # P4: foreign_net > 0 (支援 market_facts["foreign_net_5d"]、taiex.bfi82u_foreign_net_twd 或 T86 單日總外資淨買超備援)
    foreign_5d = market_facts.get("foreign_net_5d")
    if _is_finite(foreign_5d):
        p4 = 1.0 if float(foreign_5d) > 0 else 0.0
    elif _is_finite(taiex_flat.get("bfi82u_foreign_net_twd")):
        p4 = 1.0 if float(taiex_flat["bfi82u_foreign_net_twd"]) > 0 else 0.0
    else:
        by_code = t86.get("by_code") or {}
        if by_code:
            total_f = sum(float(v.get("foreign_net_shares") or 0.0) for v in by_code.values())
            p4 = 1.0 if total_f > 0 else 0.0
        else:
            p4 = 0.5

    # P5: US overnight composite (SOXX, TSM, ^GSPC/SPY) > -1.5%
    us_rets: list[float] = []
    for item in cross:
        if not isinstance(item, dict):
            continue
        sym = str(item.get("symbol", "")).strip()
        if sym in {"SOXX", "TSM", "^GSPC", "SPY"} and _is_finite(item.get("change_pct")):
            us_rets.append(float(item["change_pct"]) / 100.0)
    if not us_rets and isinstance(market_facts.get("us_overnight"), dict):
        for sym, val in market_facts["us_overnight"].items():
            if str(sym).strip() in {"SOXX", "TSM", "^GSPC", "SPY"} and _is_finite(val):
                us_rets.append(float(val))
    if us_rets:
        us_comp = sum(us_rets) / len(us_rets)
        p5 = 1.0 if us_comp > -0.015 else 0.0
    else:
        us_comp = None
        p5 = 1.0  # 美股休市時維持中性通過

    score = round((p1 + p2 + p3 + p4 + p5) / 5.0, 4)
    if score >= 0.6:
        state = "risk_on"
    elif score >= 0.4:
        state = "neutral"
    else:
        state = "risk_off"

    return {
        "regime_score": score,
        "regime_state": state,
        "regime_risk_on": state == "risk_on",
        "regime_not_risk_off": state != "risk_off",
        "pillars": {
            "p1_taiex_above_ma20": p1,
            "p2_breadth_ratio_ge_045": p2,
            "p3_turnover_ratio_ge_080": p3,
            "p4_foreign_flow_pos": p4,
            "p5_us_overnight_gt_neg1p5pct": p5,
        },
        "diagnostics": {
            "breadth_up_ratio": round(b_ratio, 4) if b_ratio is not None else None,
            "turnover_ratio_20d": round(to_ratio, 4) if to_ratio is not None else None,
            "us_composite_ret": round(us_comp, 4) if us_comp is not None else None,
        },
    }


def _enrich_record_factors(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """補齊可由基礎欄位推導之因子（不修改原物件），並回傳降級因子清單。"""
    enriched: list[dict[str, Any]] = []
    degraded: set[str] = set()

    # 若未提供 industry_rs_20d 但有 industry_category 與 ret_20d，計算同產業平均 20 日報酬（依正規化代號去重避免重複列加權）
    ind_rets: dict[str, list[float]] = {}
    seen_ind_codes: set[str] = set()
    for rec in records:
        norm_code = str(rec.get("code", "")).strip()
        if norm_code:
            if norm_code in seen_ind_codes:
                continue
            seen_ind_codes.add(norm_code)
        ind = str(rec.get("industry_category", "")).strip()
        if ind and _is_finite(rec.get("ret_20d")):
            ind_rets.setdefault(ind, []).append(float(rec["ret_20d"]))
    ind_mean = {k: sum(v) / len(v) for k, v in ind_rets.items() if v}

    for raw in records:
        rec = dict(raw)
        close = float(rec["close"]) if _is_finite(rec.get("close")) else None
        adv20 = float(rec["adv20_twd"]) if _is_finite(rec.get("adv20_twd")) else None
        turnover = float(rec["turnover_twd"]) if _is_finite(rec.get("turnover_twd")) else None

        if adv20 is None and turnover is not None:
            adv20 = turnover
            rec["adv20_twd"] = adv20
            rec["adv20_proxy"] = True
            degraded.add("adv20_twd(1d_turnover_proxy)")

        # Valuation factors
        if not _is_finite(rec.get("book_to_price")) and _is_finite(rec.get("pb_ratio")):
            pb = float(rec["pb_ratio"])
            if pb > 0:
                rec["book_to_price"] = 1.0 / pb
        if not _is_finite(rec.get("dividend_yield_fac")) and _is_finite(rec.get("dividend_yield")):
            rec["dividend_yield_fac"] = float(rec["dividend_yield"])

        # Institutional dollar flow normalized by ADV20
        if not _is_finite(rec.get("inst_net_val_adv20")):
            if _is_finite(rec.get("inst_total_net_shares")) and close and adv20 and adv20 > 0:
                rec["inst_net_val_adv20"] = (float(rec["inst_total_net_shares"]) * close) / adv20

        if not _is_finite(rec.get("inst_flow_5d_adv20")) and _is_finite(rec.get("inst_net_val_adv20")):
            rec["inst_flow_5d_adv20"] = float(rec["inst_net_val_adv20"])
            degraded.add("inst_flow_5d_adv20(1d_proxy)")

        # Foreign + Trust consensus strength
        if not _is_finite(rec.get("ft_consensus_strength")):
            if _is_finite(rec.get("foreign_net_shares")) and _is_finite(rec.get("trust_net_shares")) and close and adv20 and adv20 > 0:
                f_val = float(rec["foreign_net_shares"]) * close
                t_val = float(rec["trust_net_shares"]) * close
                if f_val > 0 and t_val > 0:
                    rec["ft_consensus_strength"] = (min(f_val, t_val) / adv20)
                elif f_val < 0 and t_val < 0:
                    rec["ft_consensus_strength"] = -(min(abs(f_val), abs(t_val)) / adv20)
                else:
                    rec["ft_consensus_strength"] = 0.0

        # Anti-chase 5d (fallback to -ret_1d in snapshot-only mode)
        if not _is_finite(rec.get("anti_chase_5d")):
            if _is_finite(rec.get("ret_5d")):
                rec["anti_chase_5d"] = -float(rec["ret_5d"])
            elif _is_finite(rec.get("ret_1d")):
                rec["anti_chase_5d"] = -float(rec["ret_1d"])
                degraded.add("anti_chase_5d(1d_proxy)")

        # Vol surge 20d
        if not _is_finite(rec.get("vol_surge_20d")) and turnover is not None and adv20 and adv20 > 0:
            rec["vol_surge_20d"] = turnover / adv20

        # Low vol 20d
        if not _is_finite(rec.get("low_vol_20d")) and _is_finite(rec.get("vol_20d")):
            rec["low_vol_20d"] = -float(rec["vol_20d"])

        # Industry RS 20d
        if not _is_finite(rec.get("industry_rs_20d")):
            ind = str(rec.get("industry_category", "")).strip()
            if ind in ind_mean:
                rec["industry_rs_20d"] = ind_mean[ind]

        # Active Main-Force 5D Accumulation normalized by ADV20
        if not _is_finite(rec.get("main_force_accum_5d_adv20")):
            if _is_finite(rec.get("mf_5d_net_val")) and adv20 and adv20 > 0:
                rec["main_force_accum_5d_adv20"] = compute_main_force_accum_5d_adv20(
                    float(rec["mf_5d_net_val"]),
                    adv20,
                    mf_streak_days=int(rec.get("mf_streak_days") or 0),
                    mf_buy_days_5d=int(rec.get("mf_buy_days_5d") or 0),
                    mg_5d_diff_lots=(
                        float(rec["mg_5d_diff_lots"]) if _is_finite(rec.get("mg_5d_diff_lots")) else None
                    ),
                    mf_5d_lots=float(rec.get("mf_5d_lots") or 0.0),
                )
            elif close and adv20 and adv20 > 0:
                if _is_finite(rec.get("dealer_self_net_shares")):
                    mf_1d_sh = (
                        (float(rec["foreign_net_shares"]) if _is_finite(rec.get("foreign_net_shares")) else 0.0)
                        + (float(rec["trust_net_shares"]) if _is_finite(rec.get("trust_net_shares")) else 0.0)
                        + float(rec["dealer_self_net_shares"])
                    )
                    rec["main_force_accum_5d_adv20"] = (mf_1d_sh * close) / adv20
                    degraded.add("main_force_accum_5d_adv20(1d_proxy)")
                elif _is_finite(rec.get("dealer_net_shares")) and _is_finite(rec.get("dealer_hedge_net_shares")):
                    mf_1d_sh = (
                        (float(rec["foreign_net_shares"]) if _is_finite(rec.get("foreign_net_shares")) else 0.0)
                        + (float(rec["trust_net_shares"]) if _is_finite(rec.get("trust_net_shares")) else 0.0)
                        + (float(rec["dealer_net_shares"]) - float(rec["dealer_hedge_net_shares"]))
                    )
                    rec["main_force_accum_5d_adv20"] = (mf_1d_sh * close) / adv20
                    degraded.add("main_force_accum_5d_adv20(1d_proxy)")
                elif _is_finite(rec.get("inst_total_net_shares")):
                    rec["main_force_accum_5d_adv20"] = (float(rec["inst_total_net_shares"]) * close) / adv20
                    degraded.add("main_force_accum_5d_adv20(1d_proxy)")

        # PIT TDCC Major-Holder Whale Accumulation (strictly skip corporate-action anomalies)
        if bool(rec.get("tdcc_is_anomaly", False)):
            rec["whale_accum_tdcc"] = None
        elif not _is_finite(rec.get("whale_accum_tdcc")) and _is_finite(rec.get("whale_400_cum_diff_pp")):
            rec["whale_accum_tdcc"] = compute_whale_accum_tdcc(
                float(rec["whale_400_cum_diff_pp"]),
                float(rec["whale_1000_cum_diff_pp"]) if _is_finite(rec.get("whale_1000_cum_diff_pp")) else 0.0,
                float(rec["retail_lt50_cum_diff_pp"]) if _is_finite(rec.get("retail_lt50_cum_diff_pp")) else 0.0,
                is_anomaly=False,
            )

        enriched.append(rec)

    return enriched, sorted(degraded)


def _passes_guardrails(
    rec: dict[str, Any],
    strategy_cfg: dict[str, Any],
    exclude_codes: set[str] | None = None,
) -> tuple[bool, str | None]:
    code = str(rec.get("code", "")).strip()
    ind = str(rec.get("industry_category", "")).strip()
    guard = strategy_cfg.get("guardrails") or {}
    anti = strategy_cfg.get("anti_chase_filters") or {}

    if exclude_codes and code in exclude_codes:
        return False, "excluded_overlap"

    if guard.get("common_stock_only", True) and (
        rec.get("is_common_stock") is False or not is_common_stock(code, ind)
    ):
        return False, "non_common_stock"

    if guard.get("exclude_financials", True) and (
        rec.get("is_financial") is True or is_financial_stock(code, ind)
    ):
        return False, "financial_stock"

    if guard.get("exclude_punish", True) and bool(rec.get("is_punish", False)):
        return False, "punish_disposition"

    if guard.get("exclude_daytrade_suspended", False) and bool(rec.get("daytrade_suspended", False)):
        return False, "daytrade_suspended"

    close = rec.get("close")
    max_price = float(guard.get("max_price", 300.0))
    if not _is_finite(close) or float(close) <= 0 or float(close) > max_price:
        return False, "price_cap_violation"

    adv20 = rec.get("adv20_twd")
    min_adv20 = float(guard.get("min_adv20_twd", 30_000_000.0))
    if not _is_finite(adv20) or float(adv20) < min_adv20:
        return False, "liquidity_below_adv20_floor"

    if anti.get("exclude_prior_limit_up_lock", True) and bool(rec.get("is_limit_up_lock", False)):
        return False, "prior_limit_up_lock"

    max_ret_1d = anti.get("max_ret_1d")
    if max_ret_1d is not None and _is_finite(rec.get("ret_1d")):
        if float(rec["ret_1d"]) > float(max_ret_1d):
            return False, "anti_chase_ret_1d"

    max_ret_5d = anti.get("max_ret_5d")
    if max_ret_5d is not None and _is_finite(rec.get("ret_5d")):
        if float(rec["ret_5d"]) > float(max_ret_5d):
            return False, "anti_chase_ret_5d"

    return True, None


def _score_and_select(
    records: list[dict[str, Any]],
    strategy_cfg: dict[str, Any],
    regime: dict[str, Any],
    exclude_codes: set[str] | None = None,
    min_valid_cross_section: int = 3,
) -> tuple[list[dict[str, Any]], dict[str, int], bool]:
    """對單一策略執行門檻檢核、硬性護欄過濾、橫斷面 Rank-Gaussian 評分與 Top-K 選股。"""
    gate = strategy_cfg.get("regime_gate") or {}
    if gate.get("enabled", False):
        gate_col = str(gate.get("gate_column") or "")
        if gate_col and not bool(regime.get(gate_col, False)):
            return [], {"regime_suppressed": len(records)}, True

    eligible: list[dict[str, Any]] = []
    rejected: dict[str, int] = {}
    seen_codes: set[str] = set()
    for rec in records:
        norm_code = str(rec.get("code", "")).strip()
        if norm_code:
            if norm_code in seen_codes:
                rejected["duplicate_code"] = rejected.get("duplicate_code", 0) + 1
                continue
            seen_codes.add(norm_code)
        ok, reason = _passes_guardrails(rec, strategy_cfg, exclude_codes=exclude_codes)
        if ok:
            eligible.append(rec)
        else:
            key = reason or "unknown"
            rejected[key] = rejected.get(key, 0) + 1

    if not eligible:
        return [], rejected, False

    factors: dict[str, float] = strategy_cfg.get("factors") or {}
    total_abs_weight = sum(abs(float(w)) for w in factors.values()) or 1.0

    # 計算各因子橫斷面 rank-Gaussian z-score
    min_valid = min(min_valid_cross_section, len(eligible))
    z_by_factor: dict[str, dict[str, float]] = {}
    for fname in factors:
        raw_map = {
            str(r["code"]).strip(): float(r[fname])
            for r in eligible
            if _is_finite(r.get(fname))
        }
        z_by_factor[fname] = rank_gaussian(raw_map, min_valid=min_valid)

    min_score = (strategy_cfg.get("anti_chase_filters") or {}).get("min_score_threshold")
    scored: list[dict[str, Any]] = []
    for rec in eligible:
        code = str(rec["code"]).strip()
        weighted_sum = 0.0
        used_weight = 0.0
        factor_scores: dict[str, float] = {}
        for fname, weight in factors.items():
            w = float(weight)
            z_map = z_by_factor.get(fname) or {}
            if code in z_map:
                weighted_sum += w * z_map[code]
                used_weight += abs(w)
                factor_scores[fname] = round(z_map[code], 4)

        if used_weight <= 0.0 or (used_weight / total_abs_weight) < 0.25:
            rejected["insufficient_factor_coverage"] = rejected.get("insufficient_factor_coverage", 0) + 1
            continue

        composite = weighted_sum / used_weight
        if min_score is not None and composite < float(min_score):
            rejected["below_min_score_threshold"] = rejected.get("below_min_score_threshold", 0) + 1
            continue

        is_tdcc_anom = bool(rec.get("tdcc_is_anomaly", False))
        mf_5d_lots_val = (
            rec.get("mf_5d_lots")
            if _is_finite(rec.get("mf_5d_lots"))
            else rec.get("main_force_5d_lots")
        )
        mf_streak_val = (
            rec.get("mf_streak_days")
            if _is_finite(rec.get("mf_streak_days"))
            else rec.get("main_force_streak_days")
        )
        w400_pp_val = None if is_tdcc_anom else rec.get("whale_400_cum_diff_pp")
        w400_lots_val = None if is_tdcc_anom else rec.get("whale_400_cum_lots")

        scored.append(
            {
                "code": code,
                "name": str(rec.get("name", "")).strip(),
                "close": round(float(rec["close"]), 2),
                "adv20_twd": round(float(rec["adv20_twd"]), 0),
                "score": round(composite, 4),
                "factor_zscores": factor_scores,
                "industry_category": str(rec.get("industry_category", "")).strip(),
                "ret_1d": round(float(rec["ret_1d"]), 4) if _is_finite(rec.get("ret_1d")) else None,
                "is_notice": bool(rec.get("is_notice", False)),
                "strategy_id": strategy_cfg.get("strategy_id"),
                "holding_days": strategy_cfg.get("holding_days"),
                "main_force_5d_lots": round(float(mf_5d_lots_val), 2) if _is_finite(mf_5d_lots_val) else None,
                "main_force_streak_days": int(float(mf_streak_val)) if _is_finite(mf_streak_val) else None,
                "whale_400_cum_diff_pp": round(float(w400_pp_val), 4) if _is_finite(w400_pp_val) else None,
                "whale_400_cum_lots": int(round(float(w400_lots_val))) if _is_finite(w400_lots_val) else None,
            }
        )

    # 確定性排序：score 由高到低、code 由小到大
    scored.sort(key=lambda x: (-x["score"], x["code"]))
    top_k = int(strategy_cfg.get("top_k", 5))
    return scored[:top_k], rejected, False


def screen_from_records(
    stock_records: list[dict[str, Any]],
    market_regime: dict[str, Any] | None = None,
    strategy_spec: dict[str, Any] | None = None,
    include_regime_gated_swing: bool = False,
    enforce_swing_daytrade_disjoint: bool = True,
    as_of_date: str = "",
) -> dict[str, Any]:
    """對結構化 T-1 個股因子紀錄執行確定性 Swing 與 Daytrade 篩選。"""
    spec = strategy_spec or load_strategy_spec()
    regime = market_regime or {
        "regime_score": 0.5,
        "regime_state": "neutral",
        "regime_risk_on": False,
        "regime_not_risk_off": True,
    }

    enriched, degraded_factors = _enrich_record_factors(stock_records)

    swing_cfg = spec["swing_strategy"]
    swing_picks, swing_rej, swing_suppressed = _score_and_select(enriched, swing_cfg, regime)
    swing_codes = [p["code"] for p in swing_picks]

    swing_rg_picks: list[dict[str, Any]] = []
    swing_rg_suppressed = False
    if include_regime_gated_swing and "swing_regime_gated_strategy" in spec:
        swing_rg_picks, _, swing_rg_suppressed = _score_and_select(
            enriched, spec["swing_regime_gated_strategy"], regime
        )

    dt_cfg = spec["daytrade_strategy"]
    dt_exclude = set(swing_codes) if enforce_swing_daytrade_disjoint else set()
    dt_picks, dt_rej, dt_suppressed = _score_and_select(
        enriched, dt_cfg, regime, exclude_codes=dt_exclude
    )
    dt_codes = [p["code"] for p in dt_picks]

    return {
        "as_of_date": as_of_date,
        "schema_version": spec.get("schema_version", "1.0"),
        "regime": regime,
        "swing_strategy_id": swing_cfg.get("strategy_id"),
        "swing_deploy_recommendation": swing_cfg.get("deploy_recommendation", "deploy_with_caution"),
        "swing_holding_days": swing_cfg.get("holding_days", 20),
        "swing_suppressed_by_regime": swing_suppressed,
        "swing": swing_picks,
        "swing_codes": swing_codes,
        "swing_regime_gated": swing_rg_picks,
        "swing_regime_gated_suppressed": swing_rg_suppressed,
        "daytrade_strategy_id": dt_cfg.get("strategy_id"),
        "daytrade_deploy_recommendation": dt_cfg.get("deploy_recommendation", "watchlist_only_no_auto_trade"),
        "daytrade_empirical_viability": dt_cfg.get("empirical_viability", "negative_net_ev"),
        "daytrade_honest_assessment": dt_cfg.get("honest_assessment", ""),
        "daytrade_suppressed_by_regime": dt_suppressed,
        "daytrade": dt_picks,
        "daytrade_codes": dt_codes,
        "rejected_summary": {
            "swing": swing_rej,
            "daytrade": dt_rej,
        },
        "metadata": {
            "universe_input_count": len(stock_records),
            "degraded_factors": degraded_factors,
            "swing_daytrade_disjoint_enforced": enforce_swing_daytrade_disjoint,
        },
    }


def screen_from_market_facts(
    market_facts: dict[str, Any],
    history_records: list[dict[str, Any]] | None = None,
    strategy_spec: dict[str, Any] | None = None,
    include_regime_gated_swing: bool = False,
    chip_panel: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """從 collect_all_premarket_facts() 的市場事實（或額外歷史紀錄／籌碼面板）建構 T-1 個股表並執行篩選。"""
    regime = compute_regime_state(market_facts)
    as_of_date = str(
        market_facts.get("anchor_trade_date")
        or market_facts.get("as_of_date")
        or market_facts.get("target_date")
        or market_facts.get("date")
        or ""
    )

    if history_records is not None:
        return screen_from_records(
            stock_records=history_records,
            market_regime=regime,
            strategy_spec=strategy_spec,
            include_regime_gated_swing=include_regime_gated_swing,
            as_of_date=as_of_date,
        )

    raw_stocks = (
        (market_facts.get("mi_index") or {}).get("stocks")
        or market_facts.get("stocks")
        or market_facts.get("mi_index_stocks")
        or market_facts.get("official_ohlc")
        or {}
    )
    if isinstance(raw_stocks, list):
        mi_stocks: dict[str, dict[str, Any]] = {
            str(item["code"]).strip(): item
            for item in raw_stocks
            if isinstance(item, dict) and item.get("code")
        }
    elif isinstance(raw_stocks, dict):
        mi_stocks = raw_stocks
    else:
        mi_stocks = {}

    panel = chip_panel if isinstance(chip_panel, dict) else (
        market_facts.get("chip_panel") if isinstance(market_facts.get("chip_panel"), dict) else None
    )
    panel_stocks: dict[str, dict[str, Any]] = (
        panel.get("stocks") if (isinstance(panel, dict) and isinstance(panel.get("stocks"), dict)) else {}
    )

    t86_map = (market_facts.get("twse_t86_latest") or {}).get("by_code") or {}
    bwibbu_map = (market_facts.get("bwibbu") or {}).get("by_code") or {}
    raw_twtb4u = market_facts.get("twtb4u")
    twtb4u_by_code = raw_twtb4u.get("by_code") if isinstance(raw_twtb4u, dict) else None
    twtb4u_map = twtb4u_by_code if isinstance(twtb4u_by_code, dict) else {}
    suspended_codes: set[str] = set()
    if isinstance(raw_twtb4u, dict):
        suspended_codes.update(
            str(c).strip() for c in (raw_twtb4u.get("suspended_codes") or []) if str(c).strip()
        )
    elif isinstance(raw_twtb4u, (list, set, tuple)):
        suspended_codes.update(str(c).strip() for c in raw_twtb4u if str(c).strip())
    suspended_codes.update(
        str(c).strip() for c in (market_facts.get("daytrade_suspended_codes") or []) if str(c).strip()
    )

    punish_codes: set[str] = set()
    raw_punish = market_facts.get("punish")
    if isinstance(raw_punish, dict):
        punish_codes.update(str(c).strip() for c in (raw_punish.get("active_codes") or []) if str(c).strip())
    elif isinstance(raw_punish, (list, set, tuple)):
        punish_codes.update(str(c).strip() for c in raw_punish if str(c).strip())
    punish_codes.update(str(c).strip() for c in (market_facts.get("punish_codes") or []) if str(c).strip())

    notice_codes: set[str] = set()
    raw_notice = market_facts.get("notice")
    if isinstance(raw_notice, dict):
        notice_codes.update(str(c).strip() for c in (raw_notice.get("recent_codes") or []) if str(c).strip())
    elif isinstance(raw_notice, (list, set, tuple)):
        notice_codes.update(str(c).strip() for c in raw_notice if str(c).strip())
    notice_codes.update(str(c).strip() for c in (market_facts.get("notice_codes") or []) if str(c).strip())

    panel_merge_keys = (
        "adv20_twd",
        "ret_5d",
        "ret_20d",
        "anti_chase_5d",
        "vol_20d",
        "low_vol_20d",
        "risk_adj_rs_20d",
        "industry_rs_20d",
        "vol_surge_20d",
        "inst_flow_5d_adv20",
        "mf_5d_lots",
        "mf_5d_net_val",
        "mf_5d_conc_pct",
        "mf_buy_days_5d",
        "mf_streak_days",
        "mg_5d_diff_lots",
        "main_force_accum_5d_adv20",
        "whale_400_cum_diff_pp",
        "whale_400_cum_lots",
        "whale_1000_cum_diff_pp",
        "retail_lt50_cum_diff_pp",
        "whale_streak_weeks",
        "tdcc_is_anomaly",
        "whale_accum_tdcc",
    )

    records: list[dict[str, Any]] = []
    for code, px in mi_stocks.items():
        if not isinstance(px, dict):
            continue
        c = str(code).strip()
        t86_row = t86_map.get(c) or {}
        val_row = bwibbu_map.get(c) or {}
        dt_row = twtb4u_map.get(c) or {}
        p_row = panel_stocks.get(c) or {}

        rec = dict(px)
        rec.update(
            {
                "code": c,
                "name": px.get("name") or t86_row.get("name") or "",
                "close": px.get("close"),
                "turnover_twd": px.get("turnover_twd"),
                "adv20_twd": px.get("adv20_twd") if px.get("adv20_twd") is not None else p_row.get("adv20_twd"),
                "ret_1d": px.get("ret_1d") if px.get("ret_1d") is not None else p_row.get("ret_1d"),
                "ret_5d": px.get("ret_5d") if px.get("ret_5d") is not None else p_row.get("ret_5d"),
                "ret_20d": px.get("ret_20d") if px.get("ret_20d") is not None else p_row.get("ret_20d"),
                "is_limit_up_lock": bool(px.get("is_limit_up_lock", False)),
                "is_limit_down_lock": bool(px.get("is_limit_down_lock", False)),
                "foreign_net_shares": (
                    t86_row["foreign_net_shares"]
                    if t86_row.get("foreign_net_shares") is not None
                    else px.get("foreign_net_shares")
                ),
                "trust_net_shares": (
                    t86_row["trust_net_shares"]
                    if t86_row.get("trust_net_shares") is not None
                    else px.get("trust_net_shares")
                ),
                "dealer_net_shares": (
                    t86_row["dealer_net_shares"]
                    if t86_row.get("dealer_net_shares") is not None
                    else px.get("dealer_net_shares")
                ),
                "dealer_self_net_shares": (
                    t86_row["dealer_self_net_shares"]
                    if t86_row.get("dealer_self_net_shares") is not None
                    else px.get("dealer_self_net_shares")
                ),
                "dealer_hedge_net_shares": (
                    t86_row["dealer_hedge_net_shares"]
                    if t86_row.get("dealer_hedge_net_shares") is not None
                    else px.get("dealer_hedge_net_shares")
                ),
                "inst_total_net_shares": (
                    t86_row["inst_total_net_shares"]
                    if t86_row.get("inst_total_net_shares") is not None
                    else px.get("inst_total_net_shares")
                ),
                "pe_ratio": (
                    val_row["pe_ratio"] if val_row.get("pe_ratio") is not None else px.get("pe_ratio")
                ),
                "pb_ratio": (
                    val_row["pb_ratio"] if val_row.get("pb_ratio") is not None else px.get("pb_ratio")
                ),
                "dividend_yield": (
                    val_row["dividend_yield"]
                    if val_row.get("dividend_yield") is not None
                    else px.get("dividend_yield")
                ),
                "daytrade_suspended": (c in suspended_codes)
                or bool(dt_row.get("daytrade_suspended", False))
                or bool(px.get("daytrade_suspended", False)),
                "is_punish": (c in punish_codes) or bool(px.get("is_punish", False)),
                "is_notice": (c in notice_codes) or bool(px.get("is_notice", False)),
                "industry_category": px.get("industry_category") or p_row.get("industry_category") or "",
            }
        )
        for pk in panel_merge_keys:
            if rec.get(pk) is None and pk in p_row and p_row[pk] is not None:
                rec[pk] = p_row[pk]
        records.append(rec)

    return screen_from_records(
        stock_records=records,
        market_regime=regime,
        strategy_spec=strategy_spec,
        include_regime_gated_swing=include_regime_gated_swing,
        as_of_date=as_of_date,
    )


def screen_candidates(
    market_facts: dict[str, Any],
    strategy_spec: dict[str, Any] | None = None,
    history_records: list[dict[str, Any]] | None = None,
    include_regime_gated_swing: bool = False,
    chip_panel: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """公開確定性選股入口（包裝 screen_from_market_facts，支援標準與扁平 market_facts 結構）。"""
    return screen_from_market_facts(
        market_facts=market_facts,
        history_records=history_records,
        strategy_spec=strategy_spec,
        include_regime_gated_swing=include_regime_gated_swing,
        chip_panel=chip_panel,
    )
