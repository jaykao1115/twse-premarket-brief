"""Offline unit tests for F15 market_data fixes and official TWSE collectors."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import patch

from src.collectors import market_data as md
from src.config import TAIPEI_TZ


def test_check_taiwan_trading_day_weekday_weekend_and_holiday():
    # 2026-11-27 is Friday, 2026-11-28 is Saturday, 2026-11-29 is Sunday
    fri = md.check_taiwan_trading_day("2026-11-27")
    sat = md.check_taiwan_trading_day("2026-11-28")
    sun = md.check_taiwan_trading_day("2026-11-29")
    hol = md.check_taiwan_trading_day("2026-11-27", known_holidays={"2026-11-27"})

    assert fri["is_trading_day"] is True
    assert fri["is_weekend"] is False
    assert sat["is_trading_day"] is False
    assert sat["is_weekend"] is True
    assert sun["is_trading_day"] is False
    assert hol["is_trading_day"] is False
    assert hol["is_holiday"] is True


def test_fmtqik_strict_less_than_target_date_and_three_month_lookback():
    requested_urls: list[str] = []

    def fake_get_json(url: str, timeout: int = 18):
        requested_urls.append(url)
        if "date=20261127" in url:
            return {
                "stat": "OK",
                "data": [
                    # Target date and future date MUST be excluded!
                    ["115/11/25", "100", "350,000,000,000", "10", "22,500.00", "+50"],
                    ["115/11/26", "100", "360,000,000,000", "10", "22,600.00", "+100"],
                    ["115/11/27", "100", "999,000,000,000", "10", "29,999.00", "+7399"],
                    ["115/11/30", "100", "888,000,000,000", "10", "30,000.00", "+1"],
                ],
            }
        if "date=20261001" in url:
            return {
                "stat": "OK",
                "data": [
                    [f"115/10/{d:02d}", "100", "300,000,000,000", "10", "22,000.00", "+10"]
                    for d in range(1, 16)
                ],
            }
        if "date=20260901" in url:
            return {
                "stat": "OK",
                "data": [
                    [f"115/09/{d:02d}", "100", "300,000,000,000", "10", "21,800.00", "+10"]
                    for d in range(1, 11)
                ],
            }
        return {"stat": "NO DATA"}

    target_dt = datetime(2026, 11, 27, tzinfo=TAIPEI_TZ)
    with patch.object(md, "_http_get_json", side_effect=fake_get_json):
        res = md.fetch_twse_recent_fmtqik(target_dt)

    assert len(requested_urls) == 3  # 3-month lookback
    assert res["status"] == "已收盤"
    assert res["latest"]["date"] == "2026-11-26"  # strictly < 2026-11-27
    assert res["latest"]["taiex"] == 22600.0
    assert all(d < "2026-11-27" for d in res["recent_dates"])
    assert res["taiex_ma20"] is not None
    assert res["avg_20d_value_twd_billion"] is not None


def test_t86_strict_prior_date_foreign_sum_and_full_by_code():
    requested_dates: list[str] = []

    def fake_get_json(url: str, timeout: int = 18):
        requested_dates.append(url)
        return {
            "stat": "OK",
            "date": "20261126",
            "fields": [
                "證券代號",
                "證券名稱",
                "外陸資買進股數(不含外資自營商)",
                "外陸資賣出股數(不含外資自營商)",
                "外陸資買賣超股數(不含外資自營商)",
                "外資自營商買進股數",
                "外資自營商賣出股數",
                "外資自營商買賣超股數",
                "投信買進股數",
                "投信賣出股數",
                "投信買賣超股數",
                "自營商買賣超股數",
                "三大法人買賣超股數",
            ],
            "data": [
                # Common non-financial stock: foreign_ex=5000 + foreign_dealer=2000 => 7000 shares
                ["2330", "台積電", "0", "0", "5,000", "0", "0", "2,000", "0", "0", "1,000", "500", "8,500"],
                # Financial stock: must be in by_code but excluded from top_buy_10
                ["2881", "富邦金", "0", "0", "90,000", "0", "0", "0", "0", "0", "0", "0", "90,000"],
                # ETF & TDR: excluded completely
                ["0050", "元大台灣50", "0", "0", "50,000", "0", "0", "0", "0", "0", "0", "0", "50,000"],
                ["9105", "泰金寶-DR", "0", "0", "50,000", "0", "0", "0", "0", "0", "0", "0", "50,000"],
            ],
        }

    target_dt = datetime(2026, 11, 27, tzinfo=TAIPEI_TZ)
    with patch.object(md, "_http_get_json", side_effect=fake_get_json):
        res = md.fetch_twse_latest_t86_summary(target_dt)

    # First query MUST be 20261126 (target_dt - 1d), NEVER 20261127
    assert "date=20261126" in requested_dates[0]
    assert not any("date=20261127" in u for u in requested_dates)
    assert res["date"] == "2026-11-26"
    assert res["by_code"]["2330"]["foreign_net_shares"] == 7000.0
    assert res["by_code"]["2330"]["dealer_net_shares"] == 500.0
    assert "0050" not in res["by_code"]
    assert "9105" not in res["by_code"]
    assert [r["code"] for r in res["top_buy_10"]] == ["2330"]  # 2881 excluded from top_buy_10


def test_yahoo_uses_closes_minus_2_not_chart_previous_close():
    payload = {
        "chart": {
            "result": [
                {
                    "meta": {
                        "regularMarketPrice": 110.0,
                        "chartPreviousClose": 90.0,  # 5-day-ago close (must NOT be used!)
                        "marketState": "CLOSED",
                        "regularMarketTime": 1764200000,
                        "currency": "USD",
                    },
                    "indicators": {
                        "quote": [
                            {"close": [92.0, 95.0, 100.0, 108.0, 110.0]}
                        ]
                    },
                }
            ]
        }
    }
    sym = {"symbol": "TSM", "name": "台積電 ADR", "category": "Taiwan ADR"}
    with patch.object(md, "_http_get_json", return_value=payload):
        res = md.fetch_yahoo_quote(sym, target_date="2026-11-27")

    assert res["prev_close"] == 108.0
    assert res["price"] == 110.0
    assert res["change"] == 2.0
    assert res["change_pct"] == round(2.0 / 108.0 * 100.0, 2)


def test_yahoo_429_falls_back_to_query2_then_finmind_strict_lt_target_date():
    calls: list[str] = []

    def fake_get_json(url: str, timeout: int = 18):
        calls.append(url)
        if "finance.yahoo.com" in url:
            raise RuntimeError("HTTP Error 429: Too Many Requests")
        if "api.finmindtrade.com" in url:
            return {
                "msg": "success",
                "data": [
                    {"date": "2026-11-25", "close": 500.0},
                    {"date": "2026-11-26", "close": 510.0},
                    # Future/same-day bar MUST be ignored
                    {"date": "2026-11-27", "close": 999.0},
                ],
            }
        raise AssertionError(f"Unexpected URL: {url}")

    sym = {"symbol": "^GSPC", "name": "S&P 500", "category": "US Index"}
    with patch.object(md, "_http_get_json", side_effect=fake_get_json):
        res = md.fetch_yahoo_quote(sym, target_date="2026-11-27")

    assert any("query1.finance.yahoo.com" in u for u in calls)
    assert any("query2.finance.yahoo.com" in u for u in calls)
    assert any("api.finmindtrade.com" in u and "data_id=SPY" in u and "end_date=2026-11-26" in u for u in calls)
    assert res["source"] == "FinMind USStockPrice (fallback)"
    assert res["fallback_proxy"] == "SPY"
    assert res["price"] == 510.0
    assert res["prev_close"] == 500.0
    assert res["change_pct"] == 2.0


def test_taifex_preserves_tx_te_cdf_and_detects_stale_date():
    # 15 TX rows followed by TE and CDF rows (old [:12] would drop TE and CDF!)
    rows = [
        {"Date": "20261126", "Contract": "TX", "ContractMonth(Week)": f"2026{m:02d}", "TradingSession": "Regular"}
        for m in range(1, 13)
    ] + [
        {"Date": "20261126", "Contract": "TX", "ContractMonth(Week)": "202612", "TradingSession": "AfterMarket"},
        {"Date": "20261126", "Contract": "TE", "ContractMonth(Week)": "202612", "TradingSession": "Regular"},
        {"Date": "20261126", "Contract": "CDF", "ContractMonth(Week)": "202612", "TradingSession": "Regular"},
    ]
    with patch.object(md, "_http_get_json", return_value=rows):
        fresh = md.fetch_taifex_night_futures(target_date="2026-11-27")
        stale = md.fetch_taifex_night_futures(target_date="2026-12-10")

    assert set(fresh["contracts_present"]) == {"TX", "TE", "CDF"}
    assert fresh["is_stale"] is False
    assert fresh["has_after_market"] is True
    assert fresh["latest_date"] == "2026-11-26"
    assert stale["is_stale"] is True
    assert "過期" in stale["status"]


def test_taifex_mixed_stale_contracts_are_flagged_stale():
    rows = [
        {"Date": "20261126", "Contract": "TX", "ContractMonth(Week)": "202612", "TradingSession": "Regular"},
        {"Date": "20261110", "Contract": "TE", "ContractMonth(Week)": "202612", "TradingSession": "Regular"},
        {"Date": "20261110", "Contract": "CDF", "ContractMonth(Week)": "202612", "TradingSession": "Regular"},
    ]
    with patch.object(md, "_http_get_json", return_value=rows):
        res = md.fetch_taifex_night_futures(target_date="2026-11-27")
    assert res["latest_date"] == "2026-11-26"
    assert res["oldest_date"] == "2026-11-10"
    assert res["is_stale"] is True
    assert set(res["stale_contracts"]) == {"TE", "CDF"}


def test_t86_rejects_payload_dated_on_or_after_target_date():
    def fake_get_json(url: str, timeout: int = 18):
        # Misbehaving endpoint: always answers with a payload dated target date (look-ahead)
        return {
            "stat": "OK",
            "date": "20261127",
            "fields": ["證券代號", "證券名稱", "外陸資買賣超股數(不含外資自營商)", "三大法人買賣超股數"],
            "data": [["2330", "台積電", "5,000", "5,000"]],
        }

    target_dt = datetime(2026, 11, 27, tzinfo=TAIPEI_TZ)
    with patch.object(md, "_http_get_json", side_effect=fake_get_json):
        res = md.fetch_twse_latest_t86_summary(target_dt)
    assert res["status"] == "無法確認"
    assert res["by_code"] == {}


def test_official_twse_parsers_and_graceful_degradation():
    # MI_INDEX: title-matched, limit-up lock, breadth
    mi_payload = {
        "stat": "OK",
        "tables": [
            {
                "title": "漲跌證券數合計",
                "data": [
                    ["上漲(漲停)", "500(12)", "420(10)"],
                    ["下跌(跌停)", "400(3)", "350(2)"],
                    ["持平", "100", "80"],
                ],
            },
            {
                "title": "115年11月26日 每日收盤行情(全部(不含權證、牛熊證))",
                "data": [
                    # Limit-up lock: last_bid > 0, last_ask == '--'
                    ["2303", "聯電", "50000000", "15000", "2500000000", "48.0", "50.0", "47.5", "50.0", "+", "4.5", "50.0", "12000", "--", "0"],
                    # Normal stock
                    ["2317", "鴻海", "40000000", "20000", "8000000000", "200.0", "202.0", "199.0", "201.0", "+", "1.0", "200.5", "500", "201.0", "400"],
                ],
            },
            # Trailing unrelated table to prove we do NOT use tables[-1]
            {"title": "備註", "data": [["note"]]},
        ],
    }
    mi = md.parse_mi_index_payload(mi_payload, "2026-11-26")
    assert mi["status"] == "已收盤"
    assert mi["breadth"] == {"up": 420, "limit_up": 10, "down": 350, "limit_down": 2, "flat": 80}
    assert mi["stocks"]["2303"]["is_limit_up_lock"] is True
    assert mi["stocks"]["2317"]["is_limit_up_lock"] is False
    assert mi["stocks"]["2317"]["close"] == 201.0

    # MI_MARGN: positional indexing
    margn_payload = {
        "stat": "OK",
        "tables": [
            {
                "title": "融資融券彙總",
                "data": [
                    ["2317", "鴻海", "100", "50", "0", "1000", "1050", "5000", "10", "5", "0", "200", "205", "1000", "0", ""],
                ],
            }
        ],
    }
    mg = md.parse_mi_margn_payload(margn_payload, "2026-11-26")
    assert mg["by_code"]["2317"]["margin_change"] == 50.0
    assert mg["by_code"]["2317"]["short_change"] == 5.0

    # BWIBBU_d
    bw_payload = {
        "stat": "OK",
        "fields": ["證券代號", "證券名稱", "殖利率(%)", "股利年度", "本益比", "股價淨值比", "財報年/季"],
        "data": [["2317", "鴻海", "2.75", "114", "15.20", "1.85", "115/3"]],
    }
    bw = md.parse_bwibbu_payload(bw_payload, "2026-11-26")
    assert bw["by_code"]["2317"]["dividend_yield"] == 2.75
    assert bw["by_code"]["2317"]["pe_ratio"] == 15.20
    assert bw["by_code"]["2317"]["pb_ratio"] == 1.85

    # TWTB4U: normal + holiday quirk (len(fields) != 6)
    twtb_payload = {
        "stat": "OK",
        "tables": [
            {
                "title": "當日沖銷交易標的及成交量值",
                "fields": ["證券代號", "證券名稱", "暫停現股賣出後現款買進當沖註記", "當日沖銷交易成交股數", "當日沖銷交易買進成交金額", "當日沖銷交易賣出成交金額"],
                "data": [
                    ["2317", "鴻海", "", "100000", "20000000", "20100000"],
                    ["2408", "南亞科", "Y", "50000", "10000000", "10000000"],
                ],
            }
        ],
    }
    tb = md.parse_twtb4u_payload(twtb_payload, "2026-11-26")
    assert tb["suspended_codes"] == ["2408"]
    assert tb["by_code"]["2317"]["daytrade_suspended"] is False

    tb_holiday = md.parse_twtb4u_payload({"stat": "OK", "tables": [{"title": "當日沖銷交易標的及成交量值", "fields": ["a", "b"], "data": [["x", "y"]]}]}, "2026-11-26")
    assert tb_holiday["status"] == "無法確認"

    # punish ROC range
    punish_payload = {
        "stat": "OK",
        "data": [
            ["1", "115/11/20", "3035", "智原", "10", "處置", "115/11/20～115/12/03", "分盤"],
            ["2", "115/10/01", "2337", "旺宏", "10", "處置", "115/10/01～115/10/15", "分盤"],
        ],
    }
    pn = md.parse_punish_payload(punish_payload, "2026-11-27")
    assert pn["active_codes"] == ["3035"]

    # notice dot-delimited ROC date
    notice_payload = {
        "stat": "OK",
        "data": [["1", "2317", "鴻海", "1", "注意", "115.11.26"]],
    }
    nt = md.parse_notice_payload(notice_payload)
    assert nt["recent_codes"] == ["2317"]
    assert nt["records"][0]["date"] == "2026-11-26"

    # Graceful degradation on network failure
    with patch.object(md, "_http_get_json", side_effect=RuntimeError("network down")):
        assert md.fetch_twse_mi_index("2026-11-26")["status"] == "無法確認"
        assert md.fetch_twse_mi_margn("2026-11-26")["status"] == "無法確認"
        assert md.fetch_twse_bwibbu("2026-11-26")["status"] == "無法確認"
        assert md.fetch_twse_twtb4u("2026-11-26")["status"] == "無法確認"
        assert md.fetch_twse_punish("2026-11-27", "2026-11-26")["status"] == "無法確認"
        assert md.fetch_twse_notice("2026-11-26")["status"] == "無法確認"


def test_premarket_twse_fetchers_reject_future_payload_dates():
    """Fix Spec 2: MI_INDEX, MI_MARGN, BWIBBU_d, TWTB4U reject payload dated > trade_date_iso."""
    mi_future = {
        "stat": "OK",
        "date": "20261127",
        "tables": [
            {
                "title": "每日收盤行情(全部(不含權證、牛熊證))",
                "data": [
                    ["2317", "鴻海", "40000000", "20000", "8000000000", "200.0", "202.0", "199.0", "201.0", "+", "1.0", "200.5", "500", "201.0", "400"],
                ],
            }
        ],
    }
    margn_future = {
        "stat": "OK",
        "date": "20261127",
        "tables": [{"title": "融資融券彙總", "data": [["2317", "鴻海", "100", "50", "0", "1000", "1050", "5000", "10", "5", "0", "200", "205", "1000", "0", ""]]}],
    }
    bw_future = {
        "stat": "OK",
        "date": "20261127",
        "fields": ["證券代號", "證券名稱", "殖利率(%)", "股利年度", "本益比", "股價淨值比", "財報年/季"],
        "data": [["2317", "鴻海", "2.75", "114", "15.20", "1.85", "115/3"]],
    }
    twtb_future = {
        "stat": "OK",
        "date": "20261127",
        "tables": [
            {
                "title": "當日沖銷交易標的及成交量值",
                "fields": ["證券代號", "證券名稱", "暫停現股賣出後現款買進當沖註記", "當日沖銷交易成交股數", "當日沖銷交易買進成交金額", "當日沖銷交易賣出成交金額"],
                "data": [["2317", "鴻海", "", "100000", "20000000", "20100000"]],
            }
        ],
    }

    with patch.object(md, "_http_get_json", return_value=mi_future):
        res_mi = md.fetch_twse_mi_index("2026-11-26", allow_stock_day_all_fallback=False)
        assert res_mi["status"] == "無法確認"
        assert res_mi["stocks"] == {}

    with patch.object(md, "_http_get_json", return_value=margn_future):
        res_mg = md.fetch_twse_mi_margn("2026-11-26")
        assert res_mg["status"] == "無法確認"
        assert res_mg["by_code"] == {}

    with patch.object(md, "_http_get_json", return_value=bw_future):
        res_bw = md.fetch_twse_bwibbu("2026-11-26")
        assert res_bw["status"] == "無法確認"
        assert res_bw["by_code"] == {}

    with patch.object(md, "_http_get_json", return_value=twtb_future):
        res_tb = md.fetch_twse_twtb4u("2026-11-26")
        assert res_tb["status"] == "無法確認"
        assert res_tb["by_code"] == {}


def test_taifex_rejects_empty_unparseable_invalid_and_partial_missing_dates():
    """Fix Spec 4: empty, unparseable, invalid calendar (20269999), and partial missing dates MUST be flagged stale."""
    cases = [
        (
            "all_empty",
            [
                {"Date": "", "Contract": "TX", "ContractMonth(Week)": "202612", "TradingSession": "Regular"},
                {"Date": "", "Contract": "TE", "ContractMonth(Week)": "202612", "TradingSession": "Regular"},
            ],
            {"TX", "TE"},
        ),
        (
            "all_unparseable",
            [
                {"Date": "N/A", "Contract": "TX", "ContractMonth(Week)": "202612", "TradingSession": "Regular"},
            ],
            {"TX"},
        ),
        (
            "invalid_calendar_8digit",
            [
                {"Date": "20269999", "Contract": "TX", "ContractMonth(Week)": "202612", "TradingSession": "Regular"},
            ],
            {"TX"},
        ),
        (
            "partial_missing_same_contract",
            [
                {"Date": "20261126", "Contract": "TX", "ContractMonth(Week)": "202612", "TradingSession": "Regular"},
                {"Date": "", "Contract": "TX", "ContractMonth(Week)": "202612", "TradingSession": "AfterMarket"},
                {"Date": "20261126", "Contract": "TE", "ContractMonth(Week)": "202612", "TradingSession": "Regular"},
            ],
            {"TX"},
        ),
    ]
    for label, rows, expected_stale in cases:
        with patch.object(md, "_http_get_json", return_value=rows):
            res = md.fetch_taifex_night_futures(target_date="2026-11-27")
        assert res["is_stale"] is True, label
        assert ("過期" in res["status"] or "待核實" in res["status"]), label
        assert expected_stale.issubset(set(res["stale_contracts"])), (label, res["stale_contracts"])


def test_mi_index_html_sign_stripping_and_yahoo_comma_close_strings():
    """Fix Spec 7: strip HTML tags before sign detection in MI_INDEX and parse comma-formatted Yahoo close strings."""
    mi_payload = {
        "stat": "OK",
        "tables": [
            {
                "title": "115年11月26日 每日收盤行情(全部(不含權證、牛熊證))",
                "data": [
                    # CSS hyphen in font-weight must NOT flip '+' to '-'
                    ["2317", "鴻海", "40000000", "20000", "8000000000", "200.0", "206.0", "199.0", "205.0", '<p style="font-weight:bold;color:red">+</p>', "5.0", "204.5", "500", "205.0", "400"],
                    # CSS hyphen in text-align must NOT flip 'X' to '-'
                    ["2603", "長榮", "20000000", "10000", "4000000000", "195.0", "198.0", "194.0", "196.0", '<p style="text-align:center">X</p>', "5.0", "195.5", "100", "196.0", "100"],
                ],
            }
        ],
    }
    parsed = md.parse_mi_index_payload(mi_payload, "2026-11-26")
    assert parsed["stocks"]["2317"]["change"] == 5.0
    assert parsed["stocks"]["2317"]["ret_1d"] == round(5.0 / 200.0, 6)
    assert parsed["stocks"]["2603"]["change"] == 0.0
    assert parsed["stocks"]["2603"]["ret_1d"] is None

    yahoo_payload = {
        "chart": {
            "result": [
                {
                    "meta": {
                        "regularMarketPrice": "1,100.0",
                        "marketState": "CLOSED",
                        "regularMarketTime": 1764200000,
                        "currency": "USD",
                    },
                    "indicators": {
                        "quote": [{"close": ["1,050.0", "1,100.0"]}],
                    },
                }
            ]
        }
    }
    sym = {"symbol": "TSM", "name": "台積電 ADR", "category": "Taiwan ADR"}
    with patch.object(md, "_http_get_json", return_value=yahoo_payload):
        q = md.fetch_yahoo_quote(sym, target_date="2026-11-27")
    assert q["prev_close"] == 1050.0
    assert q["price"] == 1100.0
    assert q["change"] == 50.0


def test_t86_rejects_slash_and_roc_target_dates_finmind_empty_date_and_bwibbu_none_table() -> None:
    """Iter 2 Fix Spec 3: reject slash/ROC T86 target_date, reject empty FinMind dates, and guard non-dict BWIBBU table."""
    target_dt = datetime(2026, 11, 27, tzinfo=TAIPEI_TZ)
    for bad_date in ("2026/11/27", "115/11/27"):
        payload = {
            "stat": "OK",
            "date": bad_date,
            "fields": ["證券代號", "證券名稱", "外陸資買賣超股數(不含外資自營商)", "三大法人買賣超股數"],
            "data": [["2330", "台積電", "5,000", "5,000"]],
        }
        with patch.object(md, "_http_get_json", return_value=payload):
            res = md.fetch_twse_latest_t86_summary(target_dt)
        assert res["status"] == "無法確認", bad_date
        assert res["by_code"] == {}, bad_date

    # FinMind US quote must ignore empty / malformed date rows rather than treating "" < target_date as valid
    fm_payload = {
        "msg": "success",
        "data": [
            {"date": "", "close": 100.0},
            {"date": "bad-date", "close": 101.0},
            {"date": "2026-11-26", "close": 105.0},
        ],
    }
    sym = {"symbol": "SOXX", "name": "SOXX", "category": "US ETF"}
    with patch.object(md, "_http_get_json", return_value=fm_payload):
        fm_res = md.fetch_finmind_us_quote(sym, target_date="2026-11-27")
    assert fm_res["quote_status"] == "無法確認"
    assert fm_res["price"] is None

    # parse_bwibbu_payload must safely handle tables=[None] without raising AttributeError
    bw_none = md.parse_bwibbu_payload({"stat": "OK", "tables": [None]}, "2026-11-26")
    assert bw_none["status"] == "無法確認"
    assert bw_none["by_code"] == {}


