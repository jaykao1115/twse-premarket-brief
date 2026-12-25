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


def test_screen_candidates_flat_stocks_dict_and_guardrails():
    from src.quant.screener import screen_candidates

    facts = {
        "as_of_date": "2026-11-26",
        "taiex": {"close": 23150.0, "ma20": 22700.0, "breadth_up": 620, "breadth_down": 310, "bfi82u_foreign_net_twd": 15e9},
        "us_overnight": {"SOXX": 0.015, "TSM": 0.018, "SPY": 0.006},
        "stocks": {
            "2317": {"code": "2317", "name": "鴻海", "close": 200.0, "turnover_twd": 9e9, "adv20_twd": 8.5e9, "inst_total_net_shares": 16_000_000, "foreign_net_shares": 12_000_000, "trust_net_shares": 4_000_000, "ret_1d": 0.01, "ret_5d": 0.03, "ret_20d": 0.08, "industry_category": "其他電子業", "is_common_stock": True, "is_financial": False, "is_punish": False, "daytrade_suspended": False},
            "2603": {"code": "2603", "name": "長榮", "close": 180.0, "turnover_twd": 4.5e9, "adv20_twd": 4.2e9, "inst_total_net_shares": 11_000_000, "foreign_net_shares": 8_000_000, "trust_net_shares": 3_000_000, "ret_1d": 0.015, "ret_5d": 0.04, "ret_20d": 0.09, "industry_category": "航運業", "is_common_stock": True, "is_financial": False, "is_punish": False, "daytrade_suspended": False},
            "2303": {"code": "2303", "name": "聯電", "close": 52.5, "turnover_twd": 1.8e9, "adv20_twd": 1.7e9, "inst_total_net_shares": 12_000_000, "foreign_net_shares": 10_000_000, "trust_net_shares": 2_000_000, "ret_1d": 0.008, "ret_5d": 0.025, "ret_20d": 0.06, "industry_category": "半導體業", "is_common_stock": True, "is_financial": False, "is_punish": False, "daytrade_suspended": False},
            "0050": {"code": "0050", "name": "元大台灣50", "close": 190.0, "turnover_twd": 9e9, "adv20_twd": 8.5e9, "inst_total_net_shares": 99_000_000, "is_common_stock": False},
            "2408": {"code": "2408", "name": "南亞科", "close": 350.0, "turnover_twd": 9e9, "adv20_twd": 8.5e9, "inst_total_net_shares": 88_000_000},
            "2409": {"code": "2409", "name": "友達", "close": 18.0, "turnover_twd": 9e9, "adv20_twd": 8.5e9, "inst_total_net_shares": 77_000_000, "is_punish": True},
        },
        "punish": ["2409"],
        "punish_codes": ["2409"],
        "notice": [],
        "notice_codes": [],
    }
    res1 = screen_candidates(facts)
    res2 = screen_candidates(facts)
    assert res1 == res2
    all_codes = set(res1["swing_codes"]) | set(res1["daytrade_codes"])
    assert len(all_codes) >= 1
    assert {"0050", "2408", "2409"}.isdisjoint(all_codes)


def test_screener_deduplicates_duplicate_input_stock_codes():
    """Fix Spec 6: duplicate stock code rows in input cannot produce duplicate Top-K picks."""
    universe = _make_sample_universe()
    top_rec = dict(universe[0], code="2317", industry_rs_20d=5.0, inst_flow_5d_adv20=5.0, risk_adj_rs_20d=5.0)
    dup_rec = dict(top_rec, code=" 2317 ")
    res = screen_from_records([top_rec, dup_rec] + universe, as_of_date="2026-11-26")
    assert len(res["swing_codes"]) == len(set(res["swing_codes"]))
    assert res["swing_codes"].count("2317") <= 1
    assert res["rejected_summary"]["swing"].get("duplicate_code", 0) >= 1


def test_screener_twtb4u_list_suspended_codes_and_top_level_daytrade_suspended() -> None:
    """Iter 2 Fix Spec 2: support list twtb4u, dict suspended_codes without by_code, and top-level daytrade_suspended_codes."""
    base_stocks = {}
    for i in range(10):
        code = f"{2310 + i}"
        is_star = code == "2317"
        base_stocks[code] = {
            "code": code,
            "name": f"測試{code}",
            "close": 100.0 + i * 5.0,
            "adv20_twd": 500_000_000.0,
            "turnover_twd": 900_000_000.0 if is_star else 250_000_000.0,
            "industry_category": "電子零組件",
            "industry_rs_20d": 0.01 if is_star else 0.15 - i * 0.005,
            "inst_flow_5d_adv20": 0.01 if is_star else 0.08 - i * 0.003,
            "risk_adj_rs_20d": 0.1 if is_star else 1.5 - i * 0.05,
            "low_vol_20d": -0.05 if is_star else -0.01 - i * 0.001,
            "anti_chase_5d": 0.50 if is_star else -0.02 - i * 0.002,
            "inst_net_val_adv20": 0.50 if is_star else 0.01 + i * 0.001,
            "ft_consensus_strength": 0.50 if is_star else 0.001 * i,
            "vol_surge_20d": 5.0 if is_star else 1.0 + i * 0.02,
            "ret_1d": 0.01,
            "ret_5d": 0.02,
            "is_limit_up_lock": False,
        }

    base_facts = {
        "as_of_date": "2026-11-26",
        "taiex": {"close": 23200.0, "ma20": 22500.0, "breadth_up": 650, "breadth_down": 250, "bfi82u_foreign_net_twd": 15e9},
        "us_overnight": {"SOXX": 0.02, "TSM": 0.02, "SPY": 0.01},
        "stocks": base_stocks,
    }

    # Sanity check: without suspension, 2317 is selected as a daytrade pick
    res_unsuspended = screen_from_market_facts(dict(base_facts))
    assert "2317" in res_unsuspended["daytrade_codes"]

    # Case (a): twtb4u passed as list -> must NOT crash and must exclude 2317 from daytrade
    res_list = screen_from_market_facts({**base_facts, "twtb4u": ["2317"]})
    assert "2317" not in res_list["daytrade_codes"]

    # Case (b): twtb4u passed as dict with suspended_codes only (no by_code)
    res_dict = screen_from_market_facts({**base_facts, "twtb4u": {"suspended_codes": ["2317"]}})
    assert "2317" not in res_dict["daytrade_codes"]

    # Case (c): top-level daytrade_suspended_codes
    res_top = screen_from_market_facts({**base_facts, "daytrade_suspended_codes": ["2317"]})
    assert "2317" not in res_top["daytrade_codes"]


def test_screener_disqualified_first_duplicate_row_cannot_be_bypassed() -> None:
    """Iter 2 Fix Spec 5a: a disqualified first row (e.g. punish) must block a clean duplicate second row."""
    universe = _make_sample_universe()
    punish_2317 = dict(
        universe[0],
        code="2317",
        is_punish=True,
        industry_rs_20d=9.0,
        inst_flow_5d_adv20=9.0,
        risk_adj_rs_20d=9.0,
    )
    clean_2317 = dict(punish_2317, code=" 2317 ", is_punish=False)
    res = screen_from_records([punish_2317, clean_2317] + universe, as_of_date="2026-11-26")
    assert "2317" not in res["swing_codes"]
    assert "2317" not in res["daytrade_codes"]
    assert res["rejected_summary"]["swing"].get("punish_disposition", 0) >= 1
    assert res["rejected_summary"]["swing"].get("duplicate_code", 0) >= 1


def test_default_winning_strategy_m3_weights_and_guardrails() -> None:
    from src.quant.screener import DEFAULT_WINNING_STRATEGY

    sw_factors = DEFAULT_WINNING_STRATEGY["swing_strategy"]["factors"]
    dt_factors = DEFAULT_WINNING_STRATEGY["daytrade_strategy"]["factors"]
    assert math.isclose(sum(sw_factors.values()), 1.0, abs_tol=1e-9)
    assert math.isclose(sum(dt_factors.values()), 1.0, abs_tol=1e-9)
    assert sw_factors == {
        "industry_rs_20d": 0.22,
        "main_force_accum_5d_adv20": 0.23,
        "whale_accum_tdcc": 0.18,
        "inst_flow_5d_adv20": 0.10,
        "risk_adj_rs_20d": 0.15,
        "low_vol_20d": 0.12,
    }
    assert dt_factors == {
        "anti_chase_5d": 0.25,
        "main_force_accum_5d_adv20": 0.20,
        "inst_net_val_adv20": 0.20,
        "ft_consensus_strength": 0.15,
        "whale_accum_tdcc": 0.05,
        "vol_surge_20d": 0.15,
    }
    assert DEFAULT_WINNING_STRATEGY["universe_guardrails"]["max_price"] == 300.0
    assert DEFAULT_WINNING_STRATEGY["daytrade_strategy"]["deploy_recommendation"] == "watchlist_only_no_auto_trade"


def test_screener_with_chip_panel_factors_and_anomaly_exclusion() -> None:
    stocks = {}
    panel_stocks = {}
    for i in range(8):
        code = f"{2310 + i}"
        is_top = code == "2317"
        is_anom = code == "2316"
        stocks[code] = {
            "code": code,
            "name": f"股{code}",
            "close": 100.0,
            "turnover_twd": 300_000_000.0,
            "ret_1d": 0.01,
            "industry_category": "電子零組件",
            "is_limit_up_lock": False,
        }
        panel_stocks[code] = {
            "adv20_twd": 250_000_000.0,
            "ret_5d": 0.02,
            "ret_20d": 0.05,
            "anti_chase_5d": -0.02,
            "vol_20d": 0.015,
            "low_vol_20d": -0.015,
            "risk_adj_rs_20d": 1.0,
            "industry_rs_20d": 0.05,
            "vol_surge_20d": 1.2,
            "inst_flow_5d_adv20": 0.02,
            "mf_5d_lots": 5000.0 if is_top else 200.0 * i,
            "mf_5d_net_val": 500_000_000.0 if is_top else 20_000_000.0 * i,
            "mf_streak_days": 5 if is_top else 1,
            "mf_buy_days_5d": 5 if is_top else 2,
            "mg_5d_diff_lots": -300.0 if is_top else 50.0,
            "whale_400_cum_diff_pp": 55.0 if is_anom else (3.5 if is_top else 0.1 * i),
            "whale_400_cum_lots": 99999 if is_anom else (4200 if is_top else 100 * i),
            "whale_1000_cum_diff_pp": 50.0 if is_anom else (2.0 if is_top else 0.05 * i),
            "retail_lt50_cum_diff_pp": -50.0 if is_anom else (-1.5 if is_top else 0.0),
            "tdcc_is_anomaly": is_anom,
        }

    facts = {
        "anchor_trade_date": "2026-12-17",
        "taiex": {"close": 23200.0, "ma20": 22500.0, "breadth_up": 650, "breadth_down": 250, "bfi82u_foreign_net_twd": 15e9},
        "us_overnight": {"SOXX": 0.01, "TSM": 0.01, "SPY": 0.01},
        "mi_index": {"stocks": stocks},
    }
    res = screen_from_market_facts(facts, chip_panel={"stocks": panel_stocks})
    assert res["metadata"]["degraded_factors"] == []
    top = res["swing"][0]
    assert top["code"] == "2317"
    assert top["main_force_5d_lots"] == 5000.0
    assert top["main_force_streak_days"] == 5
    assert top["whale_400_cum_diff_pp"] == 3.5
    assert top["whale_400_cum_lots"] == 4200
    assert "main_force_accum_5d_adv20" in top["factor_zscores"]
    assert "whale_accum_tdcc" in top["factor_zscores"]

    # Anomalous stock 2316 must NOT receive whale_accum_tdcc z-score or whale metadata
    by_code = {p["code"]: p for p in res["swing"]}
    if "2316" in by_code:
        assert "whale_accum_tdcc" not in by_code["2316"]["factor_zscores"]
        assert by_code["2316"]["whale_400_cum_diff_pp"] is None
        assert by_code["2316"]["whale_400_cum_lots"] is None

    # Watchlist string-array compatibility check (for twse-daytrade-dashboard)
    assert all(isinstance(c, str) for c in res["swing_codes"])
    assert all(isinstance(c, str) for c in res["daytrade_codes"])




