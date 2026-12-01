"""Offline unit tests for F16 verify_watchlist_semantics."""

from __future__ import annotations

from src.pdf.verifier import verify_watchlist_semantics


def _base_facts() -> dict:
    return {
        "mi_index": {
            "stocks": {
                "2317": {"code": "2317", "name": "鴻海", "close": 200.0},
                "2303": {"code": "2303", "name": "聯電", "close": 50.0},
                "2408": {"code": "2408", "name": "南亞科", "close": 320.0},
                "3035": {"code": "3035", "name": "智原", "close": 180.0},
                "2337": {"code": "2337", "name": "旺宏", "close": 35.0},
            }
        },
        "punish": {"active_codes": ["3035"]},
        "twtb4u": {"suspended_codes": ["2337"]},
    }


def test_verify_watchlist_semantics_passes_on_grounded_report():
    watchlist = {
        "date": "2026-11-27",
        "swing": ["2317"],
        "daytrade": ["2303"],
        "broker": [],
        "dedup_codes": ["2317", "2303"],
    }
    md_report = """
# 台股盤前簡報（2026-11-27）
- 2317 鴻海 收盤價：201.0 元（偏差 0.5% <= 2%）
- 2303 聯電 最新價：50.0 元（高流動性觀察名單）

```json
{
  "date": "2026-11-27",
  "swing": ["2317"],
  "daytrade": ["2303"],
  "broker": [],
  "dedup_codes": ["2317", "2303"]
}
```
"""
    res = verify_watchlist_semantics(watchlist, _base_facts(), md_report, max_price=300.0)
    assert res["passed"] is True
    assert res["errors"] == []
    assert len(res["price_checks"]) == 2


def test_verify_watchlist_semantics_rejects_price_hallucination_gt_2pct():
    # Simulates Run #46046471413 style price hallucination (2317 reported at 150 vs official 200)
    watchlist = {
        "date": "2026-11-27",
        "swing": ["2317"],
        "daytrade": [],
        "broker": [],
        "dedup_codes": ["2317"],
    }
    md_report = "- 2317 鴻海 收盤價：150.0 元\n"
    res = verify_watchlist_semantics(watchlist, _base_facts(), md_report, max_price=300.0)
    assert res["passed"] is False
    assert any("價格幻覺" in e and "2317" in e for e in res["errors"])


def test_verify_watchlist_semantics_rejects_price_cap_punish_suspended_and_financial():
    watchlist = {
        "date": "2026-11-27",
        "swing": ["2408", "3035", "2881"],
        "daytrade": ["2337"],
        "broker": [],
        "dedup_codes": ["2408", "3035", "2881", "2337"],
    }
    md_report = "- 2408 收盤 320 元\n- 3035 收盤 180 元\n- 2881 收盤 90 元\n- 2337 收盤 35 元\n"
    res = verify_watchlist_semantics(watchlist, _base_facts(), md_report, max_price=300.0)
    assert res["passed"] is False
    assert any("價格上限違規" in e and "2408" in e for e in res["errors"])
    assert any("處置股違規" in e and "3035" in e for e in res["errors"])
    assert any("金融股違規" in e and "2881" in e for e in res["errors"])
    assert any("當沖暫停違規" in e and "2337" in e for e in res["errors"])


def test_verify_watchlist_semantics_rejects_cross_artifact_mismatch_and_etf():
    watchlist = {
        "date": "2026-11-27",
        "swing": ["2317", "0050"],
        "daytrade": [],
        "broker": [],
        "dedup_codes": ["2317"],  # Missing 0050 -> dedup mismatch + ETF violation
    }
    md_report = """
- 2317 收盤價：200 元
```json
{"swing": ["2303"], "daytrade": [], "dedup_codes": ["2303"]}
```
"""
    res = verify_watchlist_semantics(watchlist, _base_facts(), md_report, max_price=300.0)
    assert res["passed"] is False
    assert any("非4碼普通股" in e and "0050" in e for e in res["errors"])
    assert any("跨欄位不一致" in e for e in res["errors"])
    assert any("跨產物不一致" in e for e in res["errors"])


def test_verify_watchlist_semantics_passes_on_empty_sample():
    watchlist = {"date": "2026-11-27", "swing": [], "daytrade": [], "broker": [], "dedup_codes": []}
    md_report = '```json\n{"date": "2026-11-27", "swing": [], "daytrade": [], "broker": [], "dedup_codes": []}\n```'
    res = verify_watchlist_semantics(watchlist, {}, md_report, max_price=300.0)
    assert res["passed"] is True
    assert res["errors"] == []


def _wl(swing, daytrade=()):
    allc = list(dict.fromkeys(list(swing) + list(daytrade)))
    return {"date": "2026-11-27", "swing": list(swing), "daytrade": list(daytrade), "broker": [], "dedup_codes": allc}


def test_verifier_does_not_flag_stop_loss_and_target_prices_as_close_mismatch():
    md_report = "- 2317 鴻海：昨收 200.0 元，站穩 202 元偏多觀察，停損 194 元（-3%），目標 212 元（+6%）\n"
    res = verify_watchlist_semantics(_wl(["2317"]), _base_facts(), md_report, max_price=300.0)
    assert res["passed"] is True, res["errors"]


def test_verifier_still_rejects_wrong_close_even_with_sl_tp_on_same_line():
    md_report = "- 2317 鴻海：昨收 150.0 元，停損 194 元，目標 212 元\n"
    res = verify_watchlist_semantics(_wl(["2317"]), _base_facts(), md_report, max_price=300.0)
    assert res["passed"] is False
    assert any("價格幻覺" in e for e in res["errors"])


def test_verifier_rejects_swing_daytrade_overlap_as_error():
    md_report = "- 2317 鴻海 收盤價：200.0 元\n"
    res = verify_watchlist_semantics(_wl(["2317"], ["2317"]), _base_facts(), md_report, max_price=300.0)
    assert res["passed"] is False
    assert any("重疊" in e for e in res["errors"])


def test_verifier_rejects_unlabelled_markdown_table_price_hallucination():
    md_report = "| 代號 | 名稱 | 價格 |\n|---|---|---|\n| 2317 | 鴻海 | 120.0 |\n"
    res = verify_watchlist_semantics(_wl(["2317"]), _base_facts(), md_report, max_price=300.0)
    assert res["passed"] is False
    assert any("價格幻覺" in e for e in res["errors"])


def test_verifier_accepts_unlabelled_markdown_table_price_matching_official_close():
    md_report = "| 代號 | 名稱 | 價格 |\n|---|---|---|\n| 2317 | 鴻海 | 200.0 |\n"
    res = verify_watchlist_semantics(_wl(["2317"]), _base_facts(), md_report, max_price=300.0)
    assert res["passed"] is True, res["errors"]


def test_verifier_accepts_dict_watchlist_entries_without_dedup_codes_and_flat_stocks():
    facts = {
        "stocks": {
            "2317": {"code": "2317", "name": "鴻海", "close": 200.0, "industry_category": "其他電子業"},
            "2303": {"code": "2303", "name": "聯電", "close": 52.5, "industry_category": "半導體業"},
        },
        "punish": [],
        "punish_codes": [],
    }
    wl = {
        "swing": [{"code": "2317", "name": "鴻海", "close": 200.0}],
        "daytrade": [{"code": "2303", "name": "聯電", "close": 52.5}],
    }
    md_report = "- 2317 鴻海 收盤價 200.0 元\n- 2303 聯電 收盤價 52.5 元\n"
    res = verify_watchlist_semantics(wl, facts, md_report, max_price=300.0)
    assert res["passed"] is True, res["errors"]

    # Dict item close mismatch (>2%) must be rejected even if markdown omits price
    bad_wl = {
        "swing": [{"code": "2317", "name": "鴻海", "close": 120.0}],
        "daytrade": [],
    }
    res_bad = verify_watchlist_semantics(bad_wl, facts, "2317 鴻海", max_price=300.0)
    assert res_bad["passed"] is False
    assert any("價格幻覺" in e for e in res_bad["errors"])


def test_verifier_unwraps_nested_postmarket_candidates_dicts():
    postmarket_candidates = {
        "signal_date": "2026-11-26",
        "swing": {
            "strategy_id": "sw_sector_flow_20d_k5",
            "holding_days": 20,
            "deploy_recommendation": "active",
            "eligible_universe_count": 50,
            "candidates": [{"code": "2317", "name": "鴻海", "close": 200.0}],
        },
        "daytrade": {
            "strategy_id": "dt_selective_regime_k3",
            "deploy_recommendation": "watchlist_only_no_auto_trade",
            "candidates": [{"code": "2303", "name": "聯電", "close": 50.0}],
        },
    }
    md_report = """
# 盤前簡報
- 2317 鴻海 收盤價：200.0 元
- 2303 聯電 收盤價：50.0 元
```json
{
  "swing": {"strategy_id": "sw_sector_flow_20d_k5", "candidates": [{"code": "2317"}]},
  "daytrade": {"strategy_id": "dt_selective_regime_k3", "candidates": [{"code": "2303"}]}
}
```
"""
    res = verify_watchlist_semantics(postmarket_candidates, _base_facts(), md_report, max_price=300.0)
    assert res["passed"] is True, res["errors"]
    assert res["errors"] == []

    # Embedded nested dict mismatch must still be caught
    md_mismatch = """
- 2317 鴻海 收盤價：200.0 元
- 2303 聯電 收盤價：50.0 元
```json
{
  "swing": {"candidates": [{"code": "2303"}]},
  "daytrade": {"candidates": [{"code": "2303"}]}
}
```
"""
    res_mismatch = verify_watchlist_semantics(postmarket_candidates, _base_facts(), md_mismatch, max_price=300.0)
    assert res_mismatch["passed"] is False
    assert any("跨產物不一致" in e for e in res_mismatch["errors"])
