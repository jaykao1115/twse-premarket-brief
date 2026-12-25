"""Offline unit tests for PIT multi-day chip & TDCC panel loader (twse-premarket-brief)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.collectors.chip_panel import (
    build_chip_history_panel,
    compute_main_force_accum_5d_adv20,
    compute_whale_accum_tdcc,
    is_tdcc_anomaly,
    load_pit_tdcc_panel,
)


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def test_tdcc_anomaly_guard_and_whale_accum_formula() -> None:
    normal_base = {"total_holders": 15000, "total_shares": 1_000_000_000, "whale_400_pct": 52.0}
    normal_cur = {"total_holders": 14500, "total_shares": 1_000_000_000, "whale_400_pct": 54.5}
    assert is_tdcc_anomaly(normal_cur, normal_base) is False

    # Case 1: M&A/delisting collapsing total_holders < 100
    assert is_tdcc_anomaly({**normal_cur, "total_holders": 1}, normal_base) is True
    assert is_tdcc_anomaly(normal_cur, {**normal_base, "total_holders": 50}) is True
    # Case 2: Extreme concentration whale_400_pct >= 99.5
    assert is_tdcc_anomaly({**normal_cur, "whale_400_pct": 99.6}, normal_base) is True
    # Case 3: Share-count jump/drop > 25%
    assert is_tdcc_anomaly({**normal_cur, "total_shares": 1_300_000_000}, normal_base) is True

    # Formula: 0.60 * w400 + 0.25 * w1000 - 0.15 * ret_lt50
    score = compute_whale_accum_tdcc(2.0, 1.2, -1.0, is_anomaly=False)
    assert score == pytest.approx(0.60 * 2.0 + 0.25 * 1.2 - 0.15 * (-1.0), abs=1e-6)
    assert compute_whale_accum_tdcc(50.0, 50.0, -50.0, is_anomaly=True) is None


def test_main_force_accum_5d_adv20_continuity_and_margin_divergence() -> None:
    # Base intensity = 50M / 500M = 0.10
    base_no_tilt = compute_main_force_accum_5d_adv20(
        50_000_000.0, 500_000_000.0, mf_streak_days=0, mf_buy_days_5d=1, mg_5d_diff_lots=None
    )
    assert base_no_tilt == pytest.approx(0.10, abs=1e-6)

    # Sustained 5-day buying streak + retail margin reduction gets positive tilt
    strong_tilt = compute_main_force_accum_5d_adv20(
        50_000_000.0,
        500_000_000.0,
        mf_streak_days=5,
        mf_buy_days_5d=5,
        mg_5d_diff_lots=-400.0,
        mf_5d_lots=1000.0,
    )
    # Retail chasing harder than main-force gets slight dampener
    retail_chase = compute_main_force_accum_5d_adv20(
        50_000_000.0,
        500_000_000.0,
        mf_streak_days=5,
        mf_buy_days_5d=5,
        mg_5d_diff_lots=2000.0,
        mf_5d_lots=1000.0,
    )
    assert strong_tilt is not None and retail_chase is not None
    assert strong_tilt > retail_chase > base_no_tilt

    # Negative flow preserves negative sign
    neg = compute_main_force_accum_5d_adv20(-25_000_000.0, 500_000_000.0, mf_streak_days=0, mf_buy_days_5d=0)
    assert neg == pytest.approx(-0.05, abs=1e-6)


def test_load_pit_tdcc_panel_prevents_lookahead_and_flags_anomalies(tmp_path: Path) -> None:
    tdcc_dir = tmp_path / "tdcc"
    # Week 1: effective 2026-12-07 (PIT valid for 2026-12-15)
    _write_json(
        tdcc_dir / "tdcc_20261204.json",
        {
            "data_date": "20261204",
            "data_date_iso": "2026-12-04",
            "pit_effective_date": "2026-12-07",
            "stocks": {
                "2317": {
                    "total_holders": 100000,
                    "total_shares": 10_000_000_000,
                    "whale_400_pct": 60.0,
                    "whale_400_shares": 6_000_000_000,
                    "whale_1000_pct": 50.0,
                    "whale_1000_shares": 5_000_000_000,
                    "retail_lt50_pct": 25.0,
                },
                "2431": {
                    "total_holders": 45000,
                    "total_shares": 200_000_000,
                    "whale_400_pct": 42.9,
                    "whale_400_shares": 85_800_000,
                    "whale_1000_pct": 30.0,
                    "whale_1000_shares": 60_000_000,
                    "retail_lt50_pct": 40.0,
                },
            },
        },
    )
    # Week 2: effective 2026-12-14 (PIT valid for 2026-12-15)
    _write_json(
        tdcc_dir / "tdcc_20261211.json",
        {
            "data_date": "20261211",
            "data_date_iso": "2026-12-11",
            "pit_effective_date": "2026-12-14",
            "stocks": {
                "2317": {
                    "total_holders": 98000,
                    "total_shares": 10_000_000_000,
                    "whale_400_pct": 62.0,
                    "whale_400_shares": 6_200_000_000,
                    "whale_1000_pct": 51.0,
                    "whale_1000_shares": 5_100_000_000,
                    "retail_lt50_pct": 24.0,
                },
                "2431": {
                    "total_holders": 1,
                    "total_shares": 200_000_000,
                    "whale_400_pct": 100.0,
                    "whale_400_shares": 200_000_000,
                    "whale_1000_pct": 100.0,
                    "whale_1000_shares": 200_000_000,
                    "retail_lt50_pct": 0.0,
                },
            },
        },
    )
    # Week 3: FUTURE snapshot effective 2026-12-21 (MUST BE EXCLUDED as of 2026-12-15!)
    _write_json(
        tdcc_dir / "tdcc_20261218.json",
        {
            "data_date": "20261218",
            "data_date_iso": "2026-12-18",
            "pit_effective_date": "2026-12-21",
            "stocks": {
                "2317": {
                    "total_holders": 90000,
                    "total_shares": 10_000_000_000,
                    "whale_400_pct": 80.0,
                    "whale_400_shares": 8_000_000_000,
                    "whale_1000_pct": 75.0,
                    "whale_1000_shares": 7_500_000_000,
                    "retail_lt50_pct": 10.0,
                },
            },
        },
    )

    panel = load_pit_tdcc_panel("2026-12-15", tdcc_dir=tdcc_dir)
    assert panel["status"] == "ok"
    assert panel["data_date_iso"] == "2026-12-11"  # 2026-12-18 excluded!
    assert panel["weeks_window"] == 2

    s2317 = panel["by_code"]["2317"]
    assert s2317["tdcc_is_anomaly"] is False
    assert s2317["whale_400_cum_diff_pp"] == pytest.approx(2.0, abs=1e-6)
    assert s2317["whale_400_cum_lots"] == 200_000
    assert s2317["whale_streak_weeks"] == 1
    assert s2317["whale_accum_tdcc"] == pytest.approx(0.60 * 2.0 + 0.25 * 1.0 - 0.15 * (-1.0), abs=1e-6)

    s2431 = panel["by_code"]["2431"]
    assert s2431["tdcc_is_anomaly"] is True
    assert s2431["whale_accum_tdcc"] is None


def test_build_chip_history_panel_premarket_strict_pit_and_active_mf_excludes_hedge(tmp_path: Path) -> None:
    chip_hist_path = tmp_path / "chip_history.json"
    _write_json(
        chip_hist_path,
        {
            "dates": ["2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16"],
            "days": {
                "2026-12-10": {"2317": {"f_lots": 100, "t_lots": 50, "ds_lots": 50, "dh_lots": -500, "mg_diff": -20, "vol_lots": 2000, "close": 100.0}},
                "2026-12-11": {"2317": {"f_lots": 200, "t_lots": 50, "ds_lots": 50, "dh_lots": -500, "mg_diff": -30, "vol_lots": 2500, "close": 102.0}},
                "2026-12-14": {"2317": {"f_lots": 150, "t_lots": 50, "ds_lots": 0, "dh_lots": -300, "mg_diff": -10, "vol_lots": 2000, "close": 103.0}},
                # Same date as as_of_date -> MUST be excluded in premarket mode (< target_date)
                "2026-12-15": {"2317": {"f_lots": 9999, "t_lots": 9999, "ds_lots": 0, "dh_lots": 0, "mg_diff": 0, "vol_lots": 50000, "close": 150.0}},
                # Future date -> MUST be excluded
                "2026-12-16": {"2317": {"f_lots": 9999, "t_lots": 9999, "ds_lots": 0, "dh_lots": 0, "mg_diff": 0, "vol_lots": 50000, "close": 160.0}},
            },
        },
    )

    panel = build_chip_history_panel(
        "2026-12-15",
        mode="premarket",
        reports_dir=tmp_path / "missing_reports",
        chip_history_path=chip_hist_path,
        tdcc_dir=tmp_path / "missing_tdcc",
    )
    assert panel["dates"] == ["2026-12-10", "2026-12-11", "2026-12-14"]
    st = panel["stocks"]["2317"]
    # Active MF lots = (100+50+50) + (200+50+50) + (150+50+0) = 200 + 300 + 200 = 700 (dh_lots=-1300 excluded!)
    assert st["mf_5d_lots"] == pytest.approx(700.0, abs=1e-6)
    assert st["mf_buy_days_5d"] == 3
    assert st["mf_streak_days"] == 3
    assert st["mg_5d_diff_lots"] == pytest.approx(-60.0, abs=1e-6)
    assert st["adv20_twd"] > 0
    assert st["main_force_accum_5d_adv20"] is not None and st["main_force_accum_5d_adv20"] > 0
    assert st["mf_5d_conc_pct"] == pytest.approx((700.0 / 6500.0) * 100.0, abs=0.01)


def test_build_chip_history_panel_graceful_on_missing_and_corrupt_files(tmp_path: Path) -> None:
    bad_ch = tmp_path / "chip_history.json"
    bad_ch.write_text("{invalid json", encoding="utf-8")
    bad_tdcc_dir = tmp_path / "tdcc"
    bad_tdcc_dir.mkdir(parents=True)
    (bad_tdcc_dir / "tdcc_20261211.json").write_bytes(b"\xff\xfe\x00")

    panel = build_chip_history_panel(
        "2026-12-15",
        mode="premarket",
        reports_dir=tmp_path / "no_reports",
        chip_history_path=bad_ch,
        tdcc_dir=bad_tdcc_dir,
    )
    assert panel["dates"] == []
    assert panel["stocks"] == {}


def test_mf_streak_days_breaks_on_gap_and_trailing_missing_days(tmp_path: Path) -> None:
    """Regression test: gap trading days and trailing missing days MUST break mf_streak_days."""
    chip_hist_path = tmp_path / "chip_history.json"
    _write_json(
        chip_hist_path,
        {
            "dates": ["2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15"],
            "days": {
                # Day 1: Stock A (2317) & Stock B (8888) both bought
                "2026-12-10": {
                    "2317": {"f_lots": 100, "t_lots": 0, "ds_lots": 0, "vol_lots": 1000, "close": 100.0},
                    "8888": {"f_lots": 100, "t_lots": 0, "ds_lots": 0, "vol_lots": 1000, "close": 50.0},
                    "2330": {"f_lots": 100, "t_lots": 0, "ds_lots": 0, "vol_lots": 1000, "close": 1000.0},
                },
                # Day 2: Stock A (2317) has a GAP; Stock B (8888) missing
                "2026-12-11": {
                    "2330": {"f_lots": 100, "t_lots": 0, "ds_lots": 0, "vol_lots": 1000, "close": 1005.0},
                },
                # Day 3: Stock A (2317) bought; Stock B (8888) missing
                "2026-12-14": {
                    "2317": {"f_lots": 120, "t_lots": 0, "ds_lots": 0, "vol_lots": 1200, "close": 102.0},
                    "2330": {"f_lots": 100, "t_lots": 0, "ds_lots": 0, "vol_lots": 1000, "close": 1010.0},
                },
                # Day 4: Stock A (2317) bought; Stock B (8888) missing
                "2026-12-15": {
                    "2317": {"f_lots": 150, "t_lots": 0, "ds_lots": 0, "vol_lots": 1500, "close": 103.0},
                    "2330": {"f_lots": 100, "t_lots": 0, "ds_lots": 0, "vol_lots": 1000, "close": 1015.0},
                },
            },
        },
    )

    panel = build_chip_history_panel(
        "2026-12-16",
        mode="premarket",
        reports_dir=tmp_path / "missing_reports",
        chip_history_path=chip_hist_path,
        tdcc_dir=tmp_path / "missing_tdcc",
    )
    assert panel["dates"] == ["2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15"]
    assert panel["stocks"]["2317"]["mf_streak_days"] == 2
    assert panel["stocks"]["8888"]["mf_streak_days"] == 0
    assert panel["stocks"]["2330"]["mf_streak_days"] == 4


def test_tdcc_whale_streak_weeks_breaks_on_missing_week(tmp_path: Path) -> None:
    """Regression test: missing TDCC week breaks whale_streak_weeks cleanly."""
    tdcc_dir = tmp_path / "tdcc"
    weeks = [
        ("20261120", "2026-11-20", "2026-11-23", {"2317": 50.0, "2330": 40.0}),
        ("20261127", "2026-11-27", "2026-11-30", {"2330": 42.0}),  # 2317 missing in week 2
        ("20261204", "2026-12-04", "2026-12-07", {"2317": 52.0}),  # 2330 missing in week 3
        ("20261211", "2026-12-11", "2026-12-14", {"2317": 54.0, "2330": 45.0}),
    ]
    for dd, iso, eff, stock_pcts in weeks:
        _write_json(
            tdcc_dir / f"tdcc_{dd}.json",
            {
                "data_date": dd,
                "data_date_iso": iso,
                "pit_effective_date": eff,
                "stocks": {
                    code: {
                        "total_holders": 10000,
                        "total_shares": 1_000_000_000,
                        "whale_400_pct": pct,
                        "whale_400_shares": int(pct * 10_000_000),
                        "whale_1000_pct": pct - 10.0,
                        "whale_1000_shares": int((pct - 10.0) * 10_000_000),
                        "retail_lt50_pct": 100.0 - pct,
                    }
                    for code, pct in stock_pcts.items()
                },
            },
        )

    panel = load_pit_tdcc_panel("2026-12-15", tdcc_dir=tdcc_dir)
    assert panel["status"] == "ok"
    # 2317: week 4 (54) > week 3 (52), but week 2 is missing -> streak_w == 1 (NOT 2!)
    assert panel["by_code"]["2317"]["whale_streak_weeks"] == 1
    # 2330: week 3 is missing -> streak_w == 0 (NOT 2!)
    assert panel["by_code"]["2330"]["whale_streak_weeks"] == 0

