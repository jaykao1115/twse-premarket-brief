"""Offline unit tests for F16 deterministic quant screener."""

from __future__ import annotations

import math
from statistics import NormalDist

from src.quant.screener import (
    compute_regime_state,
    is_common_stock,
    is_financial_stock,
    rank_gaussian,
    screen_from_market_facts,
    screen_from_records,
)


def test_rank_gaussian_exact_parity_including_ties():
    vals = {"A": 10.0, "B": 20.0, "C": 20.0, "D": 40.0, "E": 50.0}
    z = rank_gaussian(vals, min_valid=5)
    nd = NormalDist()
    # Ranks: A=1, B=2.5, C=2.5, D=4, E=5
    assert math.isclose(z["A"], nd.inv_cdf((1.0 - 0.5) / 5.0), rel_tol=1e-9)
    assert math.isclose(z["B"], nd.inv_cdf((2.5 - 0.5) / 5.0), rel_tol=1e-9)
    assert math.isclose(z["B"], z["C"], rel_tol=1e-12)
    assert math.isclose(z["E"], nd.inv_cdf((5.0 - 0.5) / 5.0), rel_tol=1e-9)
    # Insufficient count returns empty
    assert rank_gaussian({"A": 1.0, "B": 2.0}, min_valid=5) == {}


def test_universe_classification_helpers():
    assert is_common_stock("2317") is True
    assert is_common_stock("0050") is False  # ETF
    assert is_common_stock("9105") is False  # TDR
    assert is_common_stock("2317", "ETF") is False

    assert is_financial_stock("2881") is True
    assert is_financial_stock("5880") is True
    assert is_financial_stock("2841") is False  # Non-financial exception
    assert is_financial_stock("5871") is False  # Non-financial exception
    assert is_financial_stock("2317", "金融保險") is True


def _make_sample_universe() -> list[dict]:
    """Create a rich synthetic cross-section exercising all guardrails and factor rankings."""
    eligible_stocks = []
    # 12 clean, liquid common stocks under 300 TWD with distinct factor profiles
    for i in range(12):
        code = f"{2301 + i}"
        # First 6 are strong swing stocks; stocks 7..11 are strong daytrade stocks
        is_dt_star = i >= 8
        eligible_stocks.append(
            {
                "code": code,
                "name": f"測試股{i}",
                "close": 50.0 + i * 10.0,
                "adv20_twd": 200_000_000.0,
                "turnover_twd": 250_000_000.0 if is_dt_star else 180_000_000.0,
                "industry_category": "電子零組件",
                "industry_rs_20d": 0.15 - i * 0.01,
                "inst_flow_5d_adv20": 0.08 - i * 0.005,
                "risk_adj_rs_20d": 1.5 - i * 0.1,
                "risk_adj_rs_60d": 1.2 - i * 0.08,
                "low_vol_20d": -0.01 - i * 0.002,
                "dividend_yield_fac": 4.0 - i * 0.2,
                "book_to_price": 0.8 - i * 0.03,
                "anti_chase_5d": (0.05 + i * 0.01) if is_dt_star else (-0.01 - i * 0.005),
                "inst_net_val_adv20": (0.08 + i * 0.01) if is_dt_star else (0.01 + i * 0.001),
                "ft_consensus_strength": (0.06 + i * 0.01) if is_dt_star else (0.001 * i),
                "vol_surge_20d": (1.8 + i * 0.1) if is_dt_star else (0.8 + i * 0.01),
                "ret_1d": 0.01,
                "ret_5d": 0.03,
                "is_punish": False,
                "is_limit_up_lock": False,
                "daytrade_suspended": False,
            }
        )

    # Guardrail-violating stocks (must ALL be rejected despite extreme factor scores!)
    violators = [
        # Price > 300
        {**eligible_stocks[0], "code": "2408", "name": "超高價股", "close": 320.0, "industry_rs_20d": 9.9, "inst_flow_5d_adv20": 9.9},
        # ADV20 below 30M
        {**eligible_stocks[0], "code": "3001", "name": "低流動股", "adv20_twd": 10_000_000.0, "industry_rs_20d": 9.9},
        # ETF
        {**eligible_stocks[0], "code": "0050", "name": "元大台灣50", "industry_rs_20d": 9.9},
        # Financial
        {**eligible_stocks[0], "code": "2881", "name": "富邦金", "industry_rs_20d": 9.9},
        # Disposition (punish)
        {**eligible_stocks[0], "code": "3035", "name": "處置股", "is_punish": True, "industry_rs_20d": 9.9},
        # Prior limit-up lock
        {**eligible_stocks[0], "code": "3036", "name": "漲停鎖死股", "is_limit_up_lock": True, "industry_rs_20d": 9.9},
        # Anti-chase ret_1d > 6%
        {**eligible_stocks[0], "code": "3037", "name": "急漲股1d", "ret_1d": 0.08, "industry_rs_20d": 9.9},
        # Anti-chase ret_5d > 15%
        {**eligible_stocks[0], "code": "3038", "name": "急漲股5d", "ret_5d": 0.20, "industry_rs_20d": 9.9},
        # Daytrade suspended (eligible for swing if scored high, forbidden for daytrade)
        {**eligible_stocks[11], "code": "3039", "name": "暫停當沖股", "daytrade_suspended": True, "anti_chase_5d": 9.9, "inst_net_val_adv20": 9.9, "ft_consensus_strength": 9.9, "vol_surge_20d": 9.9},
    ]
    return eligible_stocks + violators


def test_screener_guardrails_regime_gates_disjoint_and_honest_framing():
    universe = _make_sample_universe()
    risk_on = {"regime_score": 0.8, "regime_state": "risk_on", "regime_risk_on": True, "regime_not_risk_off": True}
    risk_off = {"regime_score": 0.2, "regime_state": "risk_off", "regime_risk_on": False, "regime_not_risk_off": False}

    res_on = screen_from_records(
        universe,
        market_regime=risk_on,
        include_regime_gated_swing=True,
        as_of_date="2026-11-26",
    )
    res_on_repeat = screen_from_records(
        universe,
        market_regime=risk_on,
        include_regime_gated_swing=True,
        as_of_date="2026-11-26",
    )

    # Deterministic repeatability
    assert res_on == res_on_repeat

    # Swing top_k = 5, all hard guardrails respected
    assert len(res_on["swing"]) == 5
    forbidden = {"2408", "3001", "0050", "2881", "3035", "3036", "3037", "3038"}
    assert forbidden.isdisjoint(set(res_on["swing_codes"]))
    assert all(p["close"] <= 300.0 for p in res_on["swing"])

    # Daytrade: top_k <= 3, disjoint from Swing, excludes daytrade_suspended ("3039"), honest framing
    assert 1 <= len(res_on["daytrade"]) <= 3
    assert set(res_on["swing_codes"]).isdisjoint(set(res_on["daytrade_codes"]))
    assert "3039" not in res_on["daytrade_codes"]
    assert all(p["score"] >= 0.85 for p in res_on["daytrade"])
    assert res_on["daytrade_deploy_recommendation"] == "watchlist_only_no_auto_trade"
    assert res_on["daytrade_empirical_viability"] == "negative_net_ev"
    assert "-81.17%" in res_on["daytrade_honest_assessment"]

    # Regime-gated strategies suppressed in risk_off
    res_off = screen_from_records(
        universe,
        market_regime=risk_off,
        include_regime_gated_swing=True,
        as_of_date="2026-11-26",
    )
    assert res_off["daytrade_suppressed_by_regime"] is True
    assert res_off["daytrade"] == []
    assert res_off["swing_regime_gated_suppressed"] is True
    assert res_off["swing_regime_gated"] == []
    # Main sw_sector_flow_20d_k5 has regime_gate.enabled == False
    assert len(res_off["swing"]) == 5


def test_compute_regime_state_and_screen_from_market_facts():
    bull_facts = {
        "target_date": "2026-11-27",
        "anchor_trade_date": "2026-11-26",
        "twse_prev_close": {
            "latest": {"taiex": 23000.0, "trade_value_billion_twd": 4200.0},
            "taiex_ma20": 22500.0,
            "avg_20d_value_twd_billion": 3800.0,
        },
        "mi_index": {
            "breadth": {"up": 600, "down": 300},
            "stocks": {
                f"{2310 + i}": {
                    "code": f"{2310 + i}",
                    "name": f"股{i}",
                    "close": 80.0 + i * 5.0,
                    "turnover_twd": 150_000_000.0 + i * 20_000_000.0,
                    "ret_1d": 0.01,
                    "is_limit_up_lock": False,
                }
                for i in range(6)
            },
        },
        "twse_t86_latest": {
            "by_code": {
                f"{2310 + i}": {
                    "foreign_net_shares": 100_000.0 * (i + 1),
                    "trust_net_shares": 50_000.0 * (i + 1),
                    "inst_total_net_shares": 150_000.0 * (i + 1),
                }
                for i in range(6)
            }
        },
        "cross_market": [
            {"symbol": "SOXX", "change_pct": 1.2},
            {"symbol": "TSM", "change_pct": 0.8},
            {"symbol": "^GSPC", "change_pct": 0.5},
        ],
        "punish": {"active_codes": ["2315"]},
        "twtb4u": {"suspended_codes": []},
    }
    regime = compute_regime_state(bull_facts)
    assert regime["regime_state"] == "risk_on"
    assert regime["regime_score"] == 1.0

    screened = screen_from_market_facts(bull_facts)
    assert screened["as_of_date"] == "2026-11-26"
    assert "2315" not in screened["swing_codes"]
    assert "2315" not in screened["daytrade_codes"]
    assert len(screened["swing"]) == 5
