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


# ---------------------------------------------------------------------------
# 5. DGPA natural disaster work-suspension tests (all 9 fixtures + edge cases)
# ---------------------------------------------------------------------------

DGPA_FIXTURE_1_NORMAL = """<HTML lang="zh-TW"><HEAD><META http-equiv=Content-Type content="text/html; charset=UTF-8"></HEAD><BODY>
<div class="Header_Div"><div class="Header_YMD">115年 12月 28日 天然災害停止上班及上課情形</div></div>
<div id="Content">
  <div class="f_right Content_Updata"><h4 style="font-weight:normal">更新時間：2026/12/28 07:30:05</h4></div>
  <TABLE id="Table" rules="ALL">
    <TR class="Table_Head"><TH>縣市名稱</TH><TH>是否停止上班上課情形</TH></TR>
    <TBODY class="Table_Body">
      <TR><TD headers='city_Name' vAlign=center align=left width='100%' colspan='2'><FONT color=#000000 ><h2>無停班停課訊息。</h2><br></FONT></TD></TR>
    </TBODY>
  </TABLE>
</div></BODY></HTML>"""

DGPA_FIXTURE_2_FULLDAY = """<HTML lang="zh-TW"><HEAD><META http-equiv=Content-Type content="text/html; charset=UTF-8"></HEAD><BODY>
<div class="Header_Div"><div class="Header_YMD">115年 07月 24日 天然災害停止上班及上課情形</div></div>
<div id="Content">
  <div class="f_right Content_Updata"><h4 style="font-weight:normal">更新時間：2026/07/24 06:15:10</h4></div>
  <TABLE id="Table" rules="ALL">
    <TR class="Table_Head"><TH>縣市名稱</TH><TH>是否停止上班上課情形</TH></TR>
    <TBODY class="Table_Body">
      <TR><TD headers='city_Name' vAlign=center align=middle width='13%'><FONT >基隆市</FONT></TD><TD headers='StopWorkSchool_Info' vAlign=center align=left width='70%'><FONT color=#FF0000 >今天停止上班、停止上課。  </FONT></TD></TR><TR><TD headers='city_Name' vAlign=center align=middle width='13%'><FONT >臺北市</FONT></TD><TD headers='StopWorkSchool_Info' vAlign=center align=left width='70%'><FONT color=#FF0000 >今天停止上班、停止上課。  </FONT></TD></TR>
    </TBODY>
  </TABLE>
</div></BODY></HTML>"""

DGPA_FIXTURE_3_MORNING = """<HTML lang="zh-TW"><HEAD><META http-equiv=Content-Type content="text/html; charset=UTF-8"></HEAD><BODY>
<div class="Header_Div"><div class="Header_YMD">115年 07月 24日 天然災害停止上班及上課情形</div></div>
<div id="Content">
  <div class="f_right Content_Updata"><h4 style="font-weight:normal">更新時間：2026/07/24 05:00:00</h4></div>
  <TABLE id="Table" rules="ALL"><TBODY class="Table_Body">
    <TR><TD headers='city_Name' vAlign=center align=middle width='13%'><FONT >臺北市</FONT></TD><TD headers='StopWorkSchool_Info' vAlign=center align=left width='70%'><FONT color=#FF0000 >今天上午停止上班、停止上課。  </FONT></TD></TR>
  </TBODY></TABLE>
</div></BODY></HTML>"""

DGPA_FIXTURE_4_SCHOOL_ONLY = """<HTML lang="zh-TW"><HEAD><META http-equiv=Content-Type content="text/html; charset=UTF-8"></HEAD><BODY>
<div class="Header_Div"><div class="Header_YMD">115年 07月 24日 天然災害停止上班及上課情形</div></div>
<div id="Content">
  <div class="f_right Content_Updata"><h4 style="font-weight:normal">更新時間：2026/07/24 06:30:00</h4></div>
  <TABLE id="Table" rules="ALL"><TBODY class="Table_Body">
    <TR><TD headers='city_Name' vAlign=center align=middle width='13%'><FONT >臺北市</FONT></TD><TD headers='StopWorkSchool_Info' vAlign=center align=left width='70%'><FONT color=#FF0000 >今天照常上班、停止上課。  </FONT></TD></TR>
  </TBODY></TABLE>
</div></BODY></HTML>"""

DGPA_FIXTURE_5_TOMORROW = """<HTML lang="zh-TW"><HEAD><META http-equiv=Content-Type content="text/html; charset=UTF-8"></HEAD><BODY>
<div class="Header_Div"><div class="Header_YMD">115年 07月 23日 天然災害停止上班及上課情形</div></div>
<div id="Content">
  <div class="f_right Content_Updata"><h4 style="font-weight:normal">更新時間：2026/07/23 20:31:11</h4></div>
  <TABLE id="Table" rules="ALL"><TBODY class="Table_Body">
    <TR><TD headers='city_Name' vAlign=center align=middle width='13%'><FONT >臺北市</FONT></TD><TD headers='StopWorkSchool_Info' vAlign=center align=left width='70%'><FONT color=#000000 >尚未列入警戒區。  </FONT><br><FONT color=#FF0000 >明天停止上班、停止上課。  </FONT></TD></TR>
  </TBODY></TABLE>
</div></BODY></HTML>"""

DGPA_FIXTURE_6_EVENING = """<HTML lang="zh-TW"><HEAD><META http-equiv=Content-Type content="text/html; charset=UTF-8"></HEAD><BODY>
<div class="Header_Div"><div class="Header_YMD">115年 07月 24日 天然災害停止上班及上課情形</div></div>
<div id="Content">
  <div class="f_right Content_Updata"><h4 style="font-weight:normal">更新時間：2026/07/24 10:35:00</h4></div>
  <TABLE id="Table" rules="ALL"><TBODY class="Table_Body">
    <TR><TD headers='city_Name' vAlign=center align=middle width='13%'><FONT >臺北市</FONT></TD><TD headers='StopWorkSchool_Info' vAlign=center align=left width='70%'><FONT color=#FF0000 >今天晚上06:00起停止上班、停止上課。  </FONT></TD></TR>
  </TBODY></TABLE>
</div></BODY></HTML>"""

DGPA_FIXTURE_7_OTHER_COUNTY = """<HTML lang="zh-TW"><HEAD><META http-equiv=Content-Type content="text/html; charset=UTF-8"></HEAD><BODY>
<div class="Header_Div"><div class="Header_YMD">115年 07月 24日 天然災害停止上班及上課情形</div></div>
<div id="Content">
  <div class="f_right Content_Updata"><h4 style="font-weight:normal">更新時間：2026/07/24 07:00:00</h4></div>
  <TABLE id="Table" rules="ALL"><TBODY class="Table_Body">
    <TR><TD headers='city_Name' vAlign=center align=middle width='13%'><FONT >臺北市</FONT></TD><TD headers='StopWorkSchool_Info' vAlign=center align=left width='70%'><FONT color=#000080 >今天照常上班、照常上課。  </FONT></TD></TR><TR><TD headers='city_Name' vAlign=center align=middle width='13%'><FONT >新北市</FONT></TD><TD headers='StopWorkSchool_Info' vAlign=center align=left width='70%'><FONT color=#FF0000 >今天停止上班、停止上課。  </FONT></TD></TR><TR><TD headers='city_Name' vAlign=center align=middle width='13%'><FONT >高雄市</FONT></TD><TD headers='StopWorkSchool_Info' vAlign=center align=left width='70%'><FONT color=#FF0000 >今天停止上班、停止上課。  </FONT></TD></TR>
  </TBODY></TABLE>
</div></BODY></HTML>"""

DGPA_FIXTURE_8_SUBAREA = """<HTML lang="zh-TW"><HEAD><META http-equiv=Content-Type content="text/html; charset=UTF-8"></HEAD><BODY>
<div class="Header_Div"><div class="Header_YMD">115年 10月 25日 天然災害停止上班及上課情形</div></div>
<div id="Content">
  <div class="f_right Content_Updata"><h4 style="font-weight:normal">更新時間：2026/10/25 06:45:00</h4></div>
  <TABLE id="Table" rules="ALL"><TBODY class="Table_Body">
    <TR><TD headers='city_Name' vAlign=center align=middle width='13%'><FONT >臺北市</FONT></TD><TD headers='StopWorkSchool_Info' vAlign=center align=left width='70%'><FONT color=#000080 >今天照常上班、照常上課。  </FONT><br><FONT color=#FF0000 >陽明山國小:今天停止上班、停止上課。  </FONT></TD></TR>
  </TBODY></TABLE>
</div></BODY></HTML>"""

DGPA_FIXTURE_9_STALE = """<HTML lang="zh-TW"><HEAD><META http-equiv=Content-Type content="text/html; charset=UTF-8"></HEAD><BODY>
<div class="Header_Div"><div class="Header_YMD">115年 07月 20日 天然災害停止上班及上課情形</div></div>
<div id="Content">
  <div class="f_right Content_Updata"><h4 style="font-weight:normal">更新時間：2026/07/20 20:00:00</h4></div>
  <TABLE id="Table" rules="ALL"><TBODY class="Table_Body">
    <TR><TD headers='city_Name' vAlign=center align=middle width='13%'><FONT >臺北市</FONT></TD><TD headers='StopWorkSchool_Info' vAlign=center align=left width='70%'><FONT color=#FF0000 >今天停止上班、停止上課。  </FONT></TD></TR>
  </TBODY></TABLE>
</div></BODY></HTML>"""


@pytest.mark.parametrize(
    ("html_doc", "target_date", "expected_closed"),
    [
        (DGPA_FIXTURE_1_NORMAL, "2026-12-28", False),
        (DGPA_FIXTURE_2_FULLDAY, "2026-07-24", True),
        (DGPA_FIXTURE_3_MORNING, "2026-07-24", True),
        (DGPA_FIXTURE_4_SCHOOL_ONLY, "2026-07-24", False),
        (DGPA_FIXTURE_5_TOMORROW, "2026-07-23", False),
        (DGPA_FIXTURE_5_TOMORROW, "2026-07-24", True),
        (DGPA_FIXTURE_6_EVENING, "2026-07-24", False),
        (DGPA_FIXTURE_7_OTHER_COUNTY, "2026-07-24", False),
        (DGPA_FIXTURE_8_SUBAREA, "2026-10-25", False),
        (DGPA_FIXTURE_9_STALE, "2026-07-24", False),
    ],
)
def test_parse_dgpa_all_nine_fixtures(html_doc: str, target_date: str, expected_closed: bool):
    parsed = tc.parse_dgpa_taipei_work_suspension(html_doc, target_date)
    assert parsed["ok"] is True
    assert parsed["is_closed"] is expected_closed


def test_parse_dgpa_additional_edge_cases():
    # Afternoon & noon & 24h >= 12:00 start times -> OPEN per TWSE Art. 1(3)
    for clause in (
        "今天下午停止上班、停止上課。",
        "今天中午12:00起停止上班、停止上課。",
        "今天下午01:30起停止上班、停止上課。",
        "今天18:00起停止上班、停止上課。",
    ):
        html_doc = DGPA_FIXTURE_6_EVENING.replace("今天晚上06:00起停止上班、停止上課。", clause)
        parsed = tc.parse_dgpa_taipei_work_suspension(html_doc, "2026-07-24")
        assert parsed["ok"] is True
        assert parsed["is_closed"] is False

    # Morning clock time (08:00起) is NOT misclassified as sub-area prefix -> CLOSED
    html_am_clock = DGPA_FIXTURE_3_MORNING.replace(
        "今天上午停止上班、停止上課。", "今天上午08:00起停止上班、停止上課。"
    )
    assert tc.parse_dgpa_taipei_work_suspension(html_am_clock, "2026-07-24")["is_closed"] is True

    # City variant 台北市 & Header_YMD ROC fallback (no 更新時間)
    html_roc_only = """<HTML><BODY>
    <div class="Header_YMD">115年 07月 24日 天然災害停止上班及上課情形</div>
    <TABLE><TBODY class="Table_Body">
      <TR><TD  headers='city_Name'><FONT>台北市</FONT></TD><TD><FONT>今天停止上班、停止上課。</FONT></TD></TR>
    </TBODY></TABLE></BODY></HTML>"""
    parsed_roc = tc.parse_dgpa_taipei_work_suspension(html_roc_only, "2026-07-24")
    assert parsed_roc["ok"] is True
    assert parsed_roc["page_date"] == "2026-07-24"
    assert parsed_roc["is_closed"] is True

    # Dec -> Jan year rollover (page_date=2026-12-31, clause says 1月1日停止上班)
    html_rollover = """<HTML><BODY>
    <div>更新時間：2026/12/31 21:00:00</div>
    <TABLE><TBODY class="Table_Body">
      <TR><TD>臺北市</TD><TD>1月1日停止上班、停止上課。</TD></TR>
    </TBODY></TABLE></BODY></HTML>"""
    assert tc.parse_dgpa_taipei_work_suspension(html_rollover, "2027-01-01")["is_closed"] is True
    assert tc.parse_dgpa_taipei_work_suspension(html_rollover, "2026-12-31")["is_closed"] is False


def test_dgpa_integration_precedence_fail_open_and_date_window(monkeypatch, capsys):
    twse_fetcher = lambda url, timeout: SAMPLE_RWD_ZH_2026

    # 1. Full-day Taipei typhoon closes an otherwise-open weekday
    res_typhoon = tc.check_twse_trading_day(
        "2026-07-24",
        fetcher=twse_fetcher,
        dgpa_fetcher=lambda url, timeout: DGPA_FIXTURE_2_FULLDAY,
    )
    assert res_typhoon["is_trading_day"] is False
    assert res_typhoon["is_holiday"] is True
    assert res_typhoon["source"] == "dgpa_nds"
    assert res_typhoon["holiday_name"] == "天然災害停止上班（臺北市）"
    assert "臺北市" in res_typhoon["reason"]

    # 2. Precedence: weekend, env_override, known_holidays, and TWSE holiday never call DGPA
    def forbid_dgpa(url: str, timeout: float) -> str:
        raise AssertionError("DGPA must not be fetched when already closed or known_holidays")

    assert tc.check_twse_trading_day("2026-12-26", fetcher=twse_fetcher, dgpa_fetcher=forbid_dgpa)["source"] == "weekday_rule"
    assert (
        tc.check_twse_trading_day(
            "2026-07-24",
            extra_closed_dates={"2026-07-24"},
            fetcher=twse_fetcher,
            dgpa_fetcher=forbid_dgpa,
        )["source"]
        == "env_override"
    )
    assert (
        tc.check_twse_trading_day("2026-12-25", fetcher=twse_fetcher, dgpa_fetcher=forbid_dgpa)["source"]
        == "twse_rwd_zh"
    )
    assert (
        tc.check_twse_trading_day("2026-07-24", known_holidays=set(), dgpa_fetcher=forbid_dgpa)["source"]
        == "known_holidays"
    )

    # 3. DGPA still closes when TWSE calendar falls back to fallback_fail_open (e.g. year 2030)
    html_2030 = DGPA_FIXTURE_2_FULLDAY.replace("2026/07/24", "2030/05/15").replace("115年 07月 24日", "119年 05月 15日")
    res_2030 = tc.check_twse_trading_day(
        "2030-05-15",
        fetcher=lambda url, timeout: (_ for _ in ()).throw(OSError("TWSE down")),
        dgpa_fetcher=lambda url, timeout: html_2030,
    )
    assert res_2030["is_trading_day"] is False
    assert res_2030["source"] == "dgpa_nds"

    # 4. Fail-open on DGPA network error and malformed HTML (with stderr warning)
    capsys.readouterr()
    res_err = tc.check_twse_trading_day(
        "2026-07-24",
        fetcher=twse_fetcher,
        dgpa_fetcher=lambda url, timeout: (_ for _ in ()).throw(TimeoutError("DGPA timeout")),
    )
    assert res_err["is_trading_day"] is True
    assert res_err["source"] == "twse_rwd_zh"
    assert "fail-open" in capsys.readouterr().err

    res_bad_html = tc.check_twse_trading_day(
        "2026-07-24",
        fetcher=twse_fetcher,
        dgpa_fetcher=lambda url, timeout: "<html><body>Maintenance</body></html>",
    )
    assert res_bad_html["is_trading_day"] is True
    assert "fail-open" in capsys.readouterr().err

    # 5. Live-fetch date-window guard & TWSE_ENABLE_DGPA_CHECK env var
    live_calls = {"n": 0}

    def fake_live_dgpa(url: str, timeout: float = 10.0, retries: int = 1) -> str:
        live_calls["n"] += 1
        return DGPA_FIXTURE_2_FULLDAY

    monkeypatch.setattr(tc, "_default_fetch_text", fake_live_dgpa)
    # Out-of-window (yesterday or +2 days) -> no live DGPA fetch
    tc.check_twse_trading_day("2026-07-22", fetcher=twse_fetcher, today="2026-07-24")
    tc.check_twse_trading_day("2026-07-27", fetcher=twse_fetcher, today="2026-07-24")
    assert live_calls["n"] == 0

    # Disabled via env -> no live DGPA fetch even for today
    monkeypatch.setenv("TWSE_ENABLE_DGPA_CHECK", "false")
    res_disabled = tc.check_twse_trading_day("2026-07-24", fetcher=twse_fetcher, today="2026-07-24")
    assert res_disabled["is_trading_day"] is True
    assert live_calls["n"] == 0

    # Enabled & within [today, today+1d] -> live DGPA fetch executes and closes
    monkeypatch.setenv("TWSE_ENABLE_DGPA_CHECK", "true")
    res_today_live = tc.check_twse_trading_day("2026-07-24", fetcher=twse_fetcher, today="2026-07-24")
    assert res_today_live["is_trading_day"] is False
    assert res_today_live["source"] == "dgpa_nds"
    assert live_calls["n"] == 1


def _make_taipei_dgpa_html(
    taipei_cell_html: str,
    *,
    update_line: str = "更新時間：2026/07/24 08:00:00",
    header_roc: str = "115年 07月 24日 天然災害停止上班及上課情形",
) -> str:
    return (
        f'<HTML lang="zh-TW"><BODY>'
        f'<div class="Header_YMD">{header_roc}</div>'
        f"<div>{update_line}</div>"
        f'<TABLE><TBODY class="Table_Body">'
        f"<TR><TD><FONT>臺北市</FONT></TD><TD>{taipei_cell_html}</TD></TR>"
        f"</TBODY></TABLE></BODY></HTML>"
    )


def test_dgpa_r2_regression_fixes():
    import time

    # 1. Inline </FONT> must NOT split clauses; <br clear="all"> MUST split
    for inline_html in (
        "<FONT>明天</FONT><FONT color=red>停止上班、停止上課。</FONT>",
        "<FONT>陽明山國小:</FONT><FONT color=red>今天停止上班、停止上課。</FONT>",
        "<FONT>今天下午</FONT><FONT color=red>停止上班、停止上課。</FONT>",
        "<FONT>今天未達</FONT><FONT color=red>停止上班及上課標準。</FONT>",
    ):
        parsed = tc.parse_dgpa_taipei_work_suspension(
            _make_taipei_dgpa_html(inline_html), "2026-07-24"
        )
        assert parsed["ok"] is True
        assert parsed["is_closed"] is False, f"Inline font split bug on: {inline_html}"

    parsed_br_attr = tc.parse_dgpa_taipei_work_suspension(
        _make_taipei_dgpa_html(
            '<FONT>尚未列入警戒區。</FONT><br clear="all"><FONT>明天停止上班、停止上課。</FONT>',
            update_line="更新時間：2026/07/23 20:00:00",
        ),
        "2026-07-24",
    )
    assert parsed_br_attr["ok"] is True
    assert parsed_br_attr["is_closed"] is True

    # 2. Morning suspension + afternoon normal/resume -> CLOSED; morning normal + afternoon suspension -> OPEN
    for clause, expected in (
        ("今天上午停止上班、停止上課，下午照常上班、照常上課。", True),
        ("今天上午停止上班、停止上課，下午恢復上班、上課。", True),
        ("今天上午照常上班、照常上課，下午停止上班、停止上課。", False),
    ):
        parsed = tc.parse_dgpa_taipei_work_suspension(
            _make_taipei_dgpa_html(clause), "2026-07-24"
        )
        assert parsed["is_closed"] is expected, f"Failed on: {clause}"

    # 3. Sub-area colon filter must NOT drop city-wide closures with notes/URLs/timestamps
    for clause, expected in (
        ("今天停止上班、停止上課。（備註：詳見本府官網）", True),
        ("今天停止上班、停止上課。詳情請見 https://www.gov.taipei", True),
        ("今天停止上班、停止上課。(發布時間：08:00)", True),
        ("陽明山國小:今天上午08:00起停止上班、停止上課。", False),
        ("陽明山國小：今天停止上班、停止上課。", False),
    ):
        parsed = tc.parse_dgpa_taipei_work_suspension(
            _make_taipei_dgpa_html(clause), "2026-07-24"
        )
        assert parsed["is_closed"] is expected, f"Failed on: {clause}"

    # 4. Short-form negations -> OPEN
    for clause in (
        "今天未達停班停課標準。",
        "今天未達停班標準。",
        "今天尚未達停班標準。",
        "今天無停班停課。",
        "今天不停班、不停課。",
        "今天不停止上班、不停止上課。",
        "今天未停班。",
        "今天照常辦公、停止上課。",
        "今天正常辦公。",
    ):
        parsed = tc.parse_dgpa_taipei_work_suspension(
            _make_taipei_dgpa_html(clause), "2026-07-24"
        )
        assert parsed["is_closed"] is False, f"Negation failed on: {clause}"

    # 5. ReDoS linear-time guard (< 50 ms on pathological unclosed tbody)
    evil_html = (
        "更新時間：2026/07/24 08:00:00 <tbody "
        + "class=foo " * 5000
        + "Table_Body "
        + "x=1 " * 5000
    )
    t0 = time.perf_counter()
    parsed_evil = tc.parse_dgpa_taipei_work_suspension(evil_html, "2026-07-24")
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert parsed_evil["ok"] is False
    assert elapsed_ms < 50.0, f"ReDoS regression: took {elapsed_ms:.2f} ms"

    # 6. Full-width digits and slash normalization
    assert tc.parse_dgpa_taipei_work_suspension(
        _make_taipei_dgpa_html("今天１２時起停止上班、停止上課。"), "2026-07-24"
    )["is_closed"] is False
    assert tc.parse_dgpa_taipei_work_suspension(
        _make_taipei_dgpa_html("今天０８：００起停止上班、停止上課。"), "2026-07-24"
    )["is_closed"] is True
    assert tc.parse_dgpa_taipei_work_suspension(
        _make_taipei_dgpa_html(
            "７月２４日停止上班、停止上課。", update_line="更新時間：2026/07/23 20:00:00"
        ),
        "2026-07-24",
    )["is_closed"] is True
    assert tc.parse_dgpa_taipei_work_suspension(
        _make_taipei_dgpa_html(
            "７／２４停止上班、停止上課。", update_line="更新時間：2026/07/23 20:00:00"
        ),
        "2026-07-24",
    )["is_closed"] is True

    # 7. Parenthesized relative dates 今(DD)日 / 明(DD)日 / 後(DD)日
    html_paren_tmrw = _make_taipei_dgpa_html(
        "明(24)日停止上班、停止上課。", update_line="更新時間：2026/07/23 20:00:00"
    )
    assert tc.parse_dgpa_taipei_work_suspension(html_paren_tmrw, "2026-07-23")["is_closed"] is False
    assert tc.parse_dgpa_taipei_work_suspension(html_paren_tmrw, "2026-07-24")["is_closed"] is True

    html_paren_after = _make_taipei_dgpa_html(
        "後（25）日停止上班、停止上課。", update_line="更新時間：2026/07/23 20:00:00"
    )
    assert tc.parse_dgpa_taipei_work_suspension(html_paren_after, "2026-07-25")["is_closed"] is True
    assert tc.parse_dgpa_taipei_work_suspension(html_paren_after, "2026-07-23")["is_closed"] is False

    # 8. Entity in 更新時間, ROC slash date 115/07/24, 24h 開始, and out-of-range entity
    parsed_ent_time = tc.parse_dgpa_taipei_work_suspension(
        _make_taipei_dgpa_html(
            "今天停止上班、停止上課。", update_line="更新時間&#65306;2026/07/24 08:00:00"
        ),
        "2026-07-24",
    )
    assert parsed_ent_time["ok"] is True
    assert parsed_ent_time["is_closed"] is True

    html_roc_slash = _make_taipei_dgpa_html(
        "115/07/24停止上班、停止上課。", update_line="更新時間：2025/07/24 08:00:00"
    )
    assert tc.parse_dgpa_taipei_work_suspension(html_roc_slash, "2025-07-24")["is_closed"] is False
    assert tc.parse_dgpa_taipei_work_suspension(html_roc_slash, "2026-07-24")["is_closed"] is True

    assert tc.parse_dgpa_taipei_work_suspension(
        _make_taipei_dgpa_html("今天14:00開始停止上班、停止上課。"), "2026-07-24"
    )["is_closed"] is False

    parsed_oor = tc.parse_dgpa_taipei_work_suspension(
        _make_taipei_dgpa_html("&#99999999;今天停止上班&amp;#39;。"), "2026-07-24"
    )
    assert parsed_oor["is_closed"] is True
    assert "&#39;" in parsed_oor["matched_clause"]


def test_dgpa_r3_regression_fixes():
    import time

    # 1. All 4 ReDoS payloads must finish in < 100 ms
    redos_payloads = [
        ("10k_unclosed_tbody", "更新時間：2026/07/24 08:00:00 " + "<tbody " * 10000, False),
        (
            "10k_unclosed_tr",
            '更新時間：2026/07/24 08:00:00 <tbody class="Table_Body">' + "<tr>" * 10000 + "</tbody>",
            True,
        ),
        (
            "10k_unclosed_td",
            '更新時間：2026/07/24 08:00:00 <tbody class="Table_Body"><tr>' + "<td>" * 10000 + "</tr></tbody>",
            True,
        ),
        (
            "20k_open_angles",
            '更新時間：2026/07/24 08:00:00 <tbody class="Table_Body"><tr><td>臺北市</td><td>' + "<" * 20000 + "</td></tr></tbody>",
            True,
        ),
    ]
    for label, payload, expected_ok in redos_payloads:
        t0 = time.perf_counter()
        res = tc.parse_dgpa_taipei_work_suspension(payload, "2026-07-24")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert res["ok"] is expected_ok, f"{label}: unexpected ok={res['ok']}"
        assert elapsed_ms < 100.0, f"ReDoS regression ({label}): took {elapsed_ms:.2f} ms"

    # 2. Exact CSS class token matching (prevent MyTable_Body2 / MyHeader_YMD2 / data-class collisions)
    html_tbody_collision = (
        '更新時間：2026/07/24 08:00:00 '
        '<tbody class="MyTable_Body2"><tr><td>臺北市</td><td>照常上班</td></tr></tbody>'
        '<tbody data-class="Table_Body"><tr><td>臺北市</td><td>照常上班</td></tr></tbody>'
        '<tbody class="foo Table_Body bar"><tr><td>臺北市</td><td>今天停止上班。</td></tr></tbody>'
    )
    res_tbody_col = tc.parse_dgpa_taipei_work_suspension(html_tbody_collision, "2026-07-24")
    assert res_tbody_col["ok"] is True
    assert res_tbody_col["is_closed"] is True

    html_tbody_fake_only = (
        '更新時間：2026/07/24 08:00:00 '
        '<tbody class="MyTable_Body2"><tr><td>臺北市</td><td>照常上班</td></tr></tbody>'
        '<tbody data-class="Table_Body"><tr><td>臺北市</td><td>照常上班</td></tr></tbody>'
    )
    assert tc.parse_dgpa_taipei_work_suspension(html_tbody_fake_only, "2026-07-24")["ok"] is False

    html_header_collision = (
        '<div class="MyHeader_YMD2">民國114年01月01日</div>'
        '<div data-class="Header_YMD">民國114年02月02日</div>'
        '<div class="Header_YMD">民國115年07月24日</div>'
        '<tbody class="Table_Body"><tr><td>臺北市</td><td>今天停止上班。</td></tr></tbody>'
    )
    res_hdr_col = tc.parse_dgpa_taipei_work_suspension(html_header_collision, "2026-07-24")
    assert res_hdr_col["ok"] is True
    assert res_hdr_col["page_date"] == "2026-07-24"
    assert res_hdr_col["is_closed"] is True

    # 3. Scan Taipei row BEFORE "無停班停課訊息" short-circuit (and ignore comment)
    html_no_msg_other = (
        '更新時間：2026/07/24 08:00:00 <tbody class="Table_Body">'
        "<!-- 無停班停課訊息 -->"
        "<tr><td>嘉義縣</td><td>無停班停課訊息</td></tr>"
        "<tr><td>臺北市</td><td>今天停止上班、停止上課。</td></tr>"
        "</tbody>"
    )
    res_no_msg_other = tc.parse_dgpa_taipei_work_suspension(html_no_msg_other, "2026-07-24")
    assert res_no_msg_other["ok"] is True
    assert res_no_msg_other["is_closed"] is True

    html_no_msg_comment_only = (
        '更新時間：2026/07/24 08:00:00 <tbody class="Table_Body">'
        "<!-- 無停班停課訊息 -->"
        "<tr><td>嘉義縣</td><td>照常上班</td></tr>"
        "</tbody>"
    )
    res_comment_only = tc.parse_dgpa_taipei_work_suspension(html_no_msg_comment_only, "2026-07-24")
    assert res_comment_only["ok"] is True
    assert res_comment_only["is_closed"] is False
    assert "未列臺北市" in res_comment_only["reason"]

    # 4. Leading note/citywide prefix keywords must NOT be discarded as sub-areas
    for prefix in ("備註", "說明", "公告", "全區", "全市"):
        res_prefix = tc.parse_dgpa_taipei_work_suspension(
            _make_taipei_dgpa_html(f"{prefix}：今天停止上班、停止上課。"), "2026-07-24"
        )
        assert res_prefix["is_closed"] is True, f"Prefix dropped: {prefix}"

    # 5. Unicode & HTML entity parity (fullwidth hyphen, ZWSP, BOM, emsp/ensp, null/surrogate)
    res_fw_hyphen = tc.parse_dgpa_taipei_work_suspension(
        _make_taipei_dgpa_html(
            "２０２６－０７－２４停止上班。",
            update_line="更新時間：２０２６－０７－２４ ０８：００：００",
        ),
        "2026-07-24",
    )
    assert res_fw_hyphen["ok"] is True
    assert res_fw_hyphen["is_closed"] is True

    for city_html, clause_html in (
        ("臺\u200b北市", "今天停止\u200b上班、停止上課。"),
        ("\ufeff臺北市", "今天停止上班、停止上課。"),
        ("臺&emsp;北&ensp;市", "今天停止上班、停止上課。"),
    ):
        html_uni = (
            '更新時間：2026/07/24 08:00:00 <tbody class="Table_Body">'
            f"<tr><td>{city_html}</td><td>{clause_html}</td></tr></tbody>"
        )
        res_uni = tc.parse_dgpa_taipei_work_suspension(html_uni, "2026-07-24")
        assert res_uni["ok"] is True
        assert res_uni["is_closed"] is True, f"Unicode failed for {city_html!r}"

    # 6. Period-separated morning suspension + afternoon normal -> CLOSED
    res_period_split = tc.parse_dgpa_taipei_work_suspension(
        _make_taipei_dgpa_html("今天上午停止上班、停止上課。下午照常上班、照常上課。"),
        "2026-07-24",
    )
    assert res_period_split["ok"] is True
    assert res_period_split["is_closed"] is True
