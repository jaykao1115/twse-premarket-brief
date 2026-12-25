"""Unit and CLI tests for TWSE trading-day calendar gate (twse-premarket-brief).

Designed with zero PIL/Pillow dependency so it runs in all Python 3.12 environments.
"""

from __future__ import annotations

import importlib
import json
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.collectors import market_data as md
from src.collectors import trading_calendar as tc

SAMPLE_RWD_ZH_2026 = {
    "stat": "ok",
    "title": "115 年市場開休市日期",
    "fields": ["日期", "名稱", "說明"],
    "data": [
        ["2026-01-01", "中華民國開國紀念日", "依規定放假1日。"],
        ["2026-01-02", "國曆新年開始交易日", "國曆新年開始交易。"],
        ["2026-02-11", "農曆春節前最後交易日", "農曆春節前最後交易。\r\n"],
        ["2026-02-12", "市場無交易，僅辦理結算交割作業", ""],
        ["2026-02-13", "市場無交易，僅辦理結算交割作業", ""],
        ["2026-02-16", "農曆除夕及春節", "依規定放假。"],
        ["2026-02-23", "農曆春節後開始交易日", "農曆春節後開始交易。"],
        ["2026-12-25", "行憲紀念日", "依規定放假1日。"],
    ],
}

SAMPLE_RWD_ZH_2027 = {
    "stat": "ok",
    "title": "116 年市場開休市日期",
    "fields": ["日期", "名稱", "說明"],
    "data": [
        ["2027-01-01", "中華民國開國紀念日", "依規定放假1日。"],
        ["2027-01-04", "國曆新年開始交易日", "國曆新年開始交易。"],
        [
            "2027-02-01",
            "農曆春節前最後交易日",
            "農曆春節前最後交易。\r\n2月2日及2月3日市場無交易，僅辦理結算交割作業。\r\n",
        ],
        ["2027-02-02", "市場無交易，僅辦理結算交割作業。", ""],
        ["2027-02-03", "市場無交易，僅辦理結算交割作業。", ""],
        ["2027-02-11", "農曆春節後開始交易日", "農曆春節後開始交易。"],
        ["2027-12-31", "117年中華民國開國紀念日", "補假1日。"],
    ],
}


# ---------------------------------------------------------------------------
# 1. Row classification tests
# ---------------------------------------------------------------------------


def test_is_twse_closure_row_open_milestones():
    assert tc.is_twse_closure_row("國曆新年開始交易日", "國曆新年開始交易。") is False
    assert tc.is_twse_closure_row("農曆春節後開始交易日", "農曆春節後開始交易。") is False
    assert tc.is_twse_closure_row("農曆春節前最後交易日", "農曆春節前最後交易。\r\n") is False


def test_is_twse_closure_row_2027_02_01_description_trap():
    # 2027-02-01 is OPEN even though desc mentions Feb 2-3 settlement-only closure
    assert (
        tc.is_twse_closure_row(
            "農曆春節前最後交易日",
            "農曆春節前最後交易。\r\n2月2日及2月3日市場無交易，僅辦理結算交割作業。\r\n",
        )
        is False
    )


def test_is_twse_closure_row_2021_2022_name_reuse_settlement_only():
    # 2021-02-08/09 reused '農曆春節前最後交易日' in name while desc says 無交易 without 最後交易
    assert (
        tc.is_twse_closure_row(
            "農曆春節前最後交易日",
            "2月8日市場無交易，僅辦理結算交割作業。",
        )
        is True
    )


def test_is_twse_closure_row_settlement_only_empty_desc_and_holidays():
    assert tc.is_twse_closure_row("市場無交易，僅辦理結算交割作業", "") is True
    assert tc.is_twse_closure_row("市場無交易，僅辦理結算交割作業。", "") is True
    assert tc.is_twse_closure_row("行憲紀念日", "依規定放假1日。") is True


# ---------------------------------------------------------------------------
# 2. Live lookup, fallback chain, weekends, and env override
# ---------------------------------------------------------------------------


def test_check_twse_trading_day_weekend_never_hits_network():
    def fail_fetcher(url: str, timeout: float):
        raise AssertionError("Weekend check should not perform network fetch")

    sat = tc.check_twse_trading_day("2026-12-26", fetcher=fail_fetcher)
    sun = tc.check_twse_trading_day("2026-12-27", fetcher=fail_fetcher)
    assert sat["is_trading_day"] is False
    assert sat["is_weekend"] is True
    assert sat["source"] == "weekday_rule"
    assert sun["is_trading_day"] is False
    assert sun["is_weekend"] is True
    assert sun["source"] == "weekday_rule"


def test_check_twse_trading_day_primary_rwd_zh_2026_and_2027():
    called_urls: list[str] = []

    def fake_fetcher(url: str, timeout: float):
        called_urls.append(url)
        if "rwd/zh" in url and "date=20260101" in url:
            return SAMPLE_RWD_ZH_2026
        if "rwd/zh" in url and "date=20270101" in url:
            return SAMPLE_RWD_ZH_2027
        raise RuntimeError("unexpected url")

    # 2026-12-25 Constitution Day -> CLOSED
    res_hol = tc.check_twse_trading_day("2026-12-25", fetcher=fake_fetcher)
    assert res_hol["is_trading_day"] is False
    assert res_hol["is_holiday"] is True
    assert "行憲紀念日" in res_hol["reason"]
    assert res_hol["source"] == "twse_rwd_zh"

    # 2026-12-24 normal Thursday -> OPEN
    res_open = tc.check_twse_trading_day("2026-12-24", fetcher=fake_fetcher)
    assert res_open["is_trading_day"] is True
    assert res_open["source"] == "twse_rwd_zh"

    # 2026-01-02 open milestone -> OPEN
    res_open_ms = tc.check_twse_trading_day("2026-01-02", fetcher=fake_fetcher)
    assert res_open_ms["is_trading_day"] is True
    assert res_open_ms["source"] == "twse_rwd_zh"

    # 2026-02-12 settlement-only -> CLOSED
    res_settle = tc.check_twse_trading_day("2026-02-12", fetcher=fake_fetcher)
    assert res_settle["is_trading_day"] is False
    assert res_settle["is_holiday"] is True
    assert "結算交割" in res_settle["reason"]

    # 2027-02-01 desc trap -> OPEN; 2027-02-02 settlement-only -> CLOSED
    assert tc.check_twse_trading_day("2027-02-01", fetcher=fake_fetcher)["is_trading_day"] is True
    assert tc.check_twse_trading_day("2027-02-02", fetcher=fake_fetcher)["is_trading_day"] is False
    assert any("date=20260101" in u for u in called_urls)
    assert any("date=20270101" in u for u in called_urls)


def test_fallback_chain_rwd_en_and_taiwan_calendar_and_static_and_fail_open(capsys):
    # 1) ZH fails -> EN succeeds
    def en_only_fetcher(url: str, timeout: float):
        if "rwd/zh" in url:
            raise TimeoutError("ZH timeout")
        if "rwd/en" in url:
            return {
                "stat": "ok",
                "data": [
                    ["2026-01-02", "Trading Begins"],
                    ["2026-12-25", "Constitution Day"],
                ],
            }
        raise RuntimeError("should not reach CDN")

    res_en_closed = tc.check_twse_trading_day("2026-12-25", fetcher=en_only_fetcher)
    assert res_en_closed["is_trading_day"] is False
    assert res_en_closed["source"] == "twse_rwd_en"
    res_en_open = tc.check_twse_trading_day("2026-01-02", fetcher=en_only_fetcher)
    assert res_en_open["is_trading_day"] is True
    assert res_en_open["source"] == "twse_rwd_en"

    # 2) ZH & EN fail -> TaiwanCalendar CDN succeeds
    def cdn_only_fetcher(url: str, timeout: float):
        if "twse.com.tw" in url:
            return {"stat": "ok", "data": []}
        if "TaiwanCalendar" in url:
            return [
                {"date": "20261224", "week": "四", "isHoliday": False, "description": ""},
                {"date": "20261225", "week": "五", "isHoliday": True, "description": "行憲紀念日"},
            ]
        raise RuntimeError("unexpected")

    res_cdn = tc.check_twse_trading_day("2026-12-25", fetcher=cdn_only_fetcher)
    assert res_cdn["is_trading_day"] is False
    assert res_cdn["source"] == "taiwan_calendar_cdn"

    # 3) All live sources fail -> static_fallback for 2026 & 2027
    def always_fail(url: str, timeout: float):
        raise OSError("network down")

    res_static_closed = tc.check_twse_trading_day("2026-12-25", fetcher=always_fail)
    assert res_static_closed["is_trading_day"] is False
    assert res_static_closed["source"] == "static_fallback"
    assert "行憲紀念日" in res_static_closed["reason"]

    res_static_settle = tc.check_twse_trading_day("2026-02-12", fetcher=always_fail)
    assert res_static_settle["is_trading_day"] is False
    assert res_static_settle["source"] == "static_fallback"

    res_static_open = tc.check_twse_trading_day("2026-12-24", fetcher=always_fail)
    assert res_static_open["is_trading_day"] is True
    assert res_static_open["source"] == "static_fallback"

    # 4) All live sources fail on uncached year (e.g. 2030) -> fallback_fail_open + warning
    res_fail_open = tc.check_twse_trading_day("2030-05-15", fetcher=always_fail)
    assert res_fail_open["is_trading_day"] is True
    assert res_fail_open["source"] == "fallback_fail_open"
    captured = capsys.readouterr()
    assert "fail-open" in captured.err


def test_extra_closed_dates_env_override(monkeypatch):
    monkeypatch.setenv("TWSE_EXTRA_CLOSED_DATES", "2026-07-24, 2026-10-02")

    def fail_fetcher(url: str, timeout: float):
        raise AssertionError("env override should short-circuit before network fetch")

    res = tc.check_twse_trading_day("2026-07-24", fetcher=fail_fetcher)
    assert res["is_trading_day"] is False
    assert res["is_holiday"] is True
    assert res["source"] == "env_override"
    assert "臨時休市" in res["reason"]


# ---------------------------------------------------------------------------
# 3. CLI --github-output and market_data backward compatibility
# ---------------------------------------------------------------------------


def test_cli_github_output(tmp_path: Path, monkeypatch, capsys):
    gh_out = tmp_path / "github_output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_out))
    monkeypatch.setattr(
        tc,
        "_default_fetch_json",
        lambda url, timeout=10.0, retries=2: SAMPLE_RWD_ZH_2026,
    )

    rc = tc.main(["--date", "2026-12-25", "--github-output"])
    assert rc == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["is_trading_day"] is False
    assert payload["target_date"] == "2026-12-25"
    assert "[SKIP]" in captured.err

    lines = dict(line.split("=", 1) for line in gh_out.read_text(encoding="utf-8").splitlines())
    assert lines["is_trading_day"] == "false"
    assert lines["should_run"] == "false"
    assert lines["target_date"] == "2026-12-25"
    assert lines["source"] == "twse_rwd_zh"
    assert "行憲紀念日" in lines["reason"]


def test_market_data_check_taiwan_trading_day_compat(monkeypatch):
    # Explicit known_holidays preserves unit test behavior without network
    res_known = md.check_taiwan_trading_day("2026-11-27", known_holidays={"2026-11-27"})
    assert res_known["is_trading_day"] is False
    assert res_known["is_holiday"] is True
    assert res_known["source"] == "known_holidays"

    # When known_holidays is None, delegates to TWSE calendar
    monkeypatch.setattr(
        tc,
        "_default_fetch_json",
        lambda url, timeout=10.0, retries=2: SAMPLE_RWD_ZH_2026,
    )
    res_live = md.check_taiwan_trading_day("2026-12-25")
    assert res_live["is_trading_day"] is False
    assert res_live["is_holiday"] is True
    assert res_live["source"] == "twse_rwd_zh"


# ---------------------------------------------------------------------------
# 4. src/main.py early gate vs --force (PIL-free)
# ---------------------------------------------------------------------------


def _import_main_without_pil(monkeypatch):
    """Import src.main cleanly even in environments without Pillow/PIL."""
    if "src.pdf.verifier" not in sys.modules:
        try:
            import PIL  # noqa: F401
        except ModuleNotFoundError:
            stub = types.ModuleType("src.pdf.verifier")
            stub.verify_mobile_pdf = MagicMock()
            stub.verify_watchlist_semantics = MagicMock()
            monkeypatch.setitem(sys.modules, "src.pdf.verifier", stub)
    if "src.main" in sys.modules:
        return importlib.reload(sys.modules["src.main"])
    return importlib.import_module("src.main")


def test_main_skips_on_non_trading_day_without_side_effects(monkeypatch, tmp_path: Path, capsys):
    main_mod = _import_main_without_pil(monkeypatch)
    monkeypatch.setattr(main_mod, "SCRATCH_DIR", tmp_path / "scratch")
    monkeypatch.setattr(main_mod, "REPORTS_DIR", tmp_path / "reports")
    monkeypatch.setattr(
        main_mod,
        "check_taiwan_trading_day",
        lambda d: {
            "target_date": d,
            "is_trading_day": False,
            "reason": "台股休市（行憲紀念日）",
            "source": "twse_rwd_zh",
        },
    )
    collect_mock = MagicMock(side_effect=AssertionError("Should not collect on non-trading day"))
    monkeypatch.setattr(main_mod, "collect_all_premarket_facts", collect_mock)
    monkeypatch.setattr(sys, "argv", ["src.main", "--date", "2026-12-25"])

    rc = main_mod.main()
    assert rc == 0
    assert not (tmp_path / "reports").exists()
    assert not (tmp_path / "scratch").exists()
    assert collect_mock.call_count == 0
    assert "[SKIP]" in capsys.readouterr().out


def test_main_force_bypasses_trading_day_gate(monkeypatch, tmp_path: Path):
    main_mod = _import_main_without_pil(monkeypatch)
    monkeypatch.setattr(main_mod, "SCRATCH_DIR", tmp_path / "scratch")
    monkeypatch.setattr(main_mod, "REPORTS_DIR", tmp_path / "reports")

    check_mock = MagicMock(side_effect=AssertionError("--force must bypass check_taiwan_trading_day"))
    monkeypatch.setattr(main_mod, "check_taiwan_trading_day", check_mock)

    # Stop right after gate to prove execution proceeded past the gate
    sentinel = RuntimeError("REACHED_PIPELINE")
    monkeypatch.setattr(main_mod, "load_previous_postmarket_review", MagicMock(side_effect=sentinel))
    monkeypatch.setattr(main_mod, "_notify_failure", MagicMock())
    monkeypatch.setattr(sys, "argv", ["src.main", "--date", "2026-12-25", "--force", "--dry-run"])

    rc = main_mod.main()
    assert rc == 1  # caught sentinel RuntimeError inside pipeline try/except
    assert check_mock.call_count == 0
