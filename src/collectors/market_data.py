"""蒐集盤前已確認市場數據（跨市場、TWSE 前一交易日與 5/20 日均量、新聞、主力資料）。

設計原則：
1. 每筆資料皆附帶截至時間、時區（US Eastern 與 Asia/Taipei 換算）與報價狀態。
2. 任何來源若連線失敗或欄位缺漏，明確標註「無法確認」，絕不填補模擬假數據。
"""

from __future__ import annotations

import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from typing import Any

from src.config import (
    KNOWN_FINANCIAL_CODES,
    NON_FINANCIAL_28_58_EXCEPTIONS,
    TAIPEI_TZ,
    US_EASTERN_TZ,
    taipei_now,
)

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36"
)

CROSS_MARKET_SYMBOLS: list[dict[str, str]] = [
    {"symbol": "^GSPC", "name": "S&P 500", "category": "US Index"},
    {"symbol": "^IXIC", "name": "Nasdaq Composite", "category": "US Index"},
    {"symbol": "^SOX", "name": "費城半導體 SOX", "category": "US Index"},
    {"symbol": "SOXX", "name": "iShares 半導體 ETF (SOXX)", "category": "US ETF"},
    {"symbol": "QQQ", "name": "Invesco QQQ ETF", "category": "US ETF"},
    {"symbol": "TSM", "name": "台積電 ADR (TSM)", "category": "Taiwan ADR"},
    {"symbol": "UMC", "name": "聯電 ADR (UMC)", "category": "Taiwan ADR"},
    {"symbol": "NVDA", "name": "NVIDIA (NVDA)", "category": "Key US Stock"},
    {"symbol": "AMD", "name": "AMD", "category": "Key US Stock"},
    {"symbol": "AVGO", "name": "Broadcom (AVGO)", "category": "Key US Stock"},
    {"symbol": "MU", "name": "Micron (MU)", "category": "Key US Stock"},
    {"symbol": "AAPL", "name": "Apple (AAPL)", "category": "Key US Stock"},
    {"symbol": "TWD=X", "name": "美元/新台幣 (USD/TWD)", "category": "FX"},
    {"symbol": "^TNX", "name": "美國 10 年期公債殖利率", "category": "Rates"},
    {"symbol": "CL=F", "name": "WTI 原油期貨", "category": "Commodity"},
    {"symbol": "GC=F", "name": "黃金期貨", "category": "Commodity"},
]

FINMIND_US_MAP: dict[str, str] = {
    "SOXX": "SOXX",
    "QQQ": "QQQ",
    "TSM": "TSM",
    "UMC": "UMC",
    "NVDA": "NVDA",
    "AMD": "AMD",
    "AVGO": "AVGO",
    "MU": "MU",
    "AAPL": "AAPL",
    "^GSPC": "SPY",
}

NEWS_FEEDS: list[tuple[str, str]] = [
    (
        "台股盤前焦點",
        "https://news.google.com/rss/search?q=%E5%8F%B0%E8%82%A1+%E5%8F%B0%E7%A9%8D%E9%9B%BB+OR+%E5%8A%A0%E6%AC%8A%E6%8C%87%E6%95%B8+when:1d&hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
    ),
    (
        "美股與半導體",
        "https://news.google.com/rss/search?q=%E7%BE%8E%E8%82%A1+%E8%B2%BB%E5%8D%8A+OR+NVIDIA+OR+%E8%81%AF%E6%BA%96%E6%9C%83+when:1d&hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
    ),
]


def _http_get(url: str, timeout: int = 18, headers: dict[str, str] | None = None) -> bytes:
    req_headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return resp.read()


def _http_get_json(url: str, timeout: int = 18) -> Any:
    raw = _http_get(url, timeout=timeout, headers={"Accept": "application/json, text/plain, */*"})
    return json.loads(raw.decode("utf-8", errors="replace"))


def _parse_num(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).replace(",", "").replace("%", "").replace("+", "").strip()
    if not s or s in {"--", "-", "N/A", "null", "X", "除息", "除權"}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _roc_to_iso(raw_date: str) -> str | None:
    """轉換民國年日期（如 115/11/27 或 115.11.27）為 YYYY-MM-DD。"""
    s = str(raw_date or "").strip()
    m = re.match(r"^(\d{2,3})[./-](\d{1,2})[./-](\d{1,2})$", s)
    if not m:
        return None
    y = int(m.group(1)) + 1911
    return f"{y:04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"


def _normalize_payload_date(raw: Any) -> str | None:
    """將 TWSE payload 日期（YYYYMMDD、YYYY-MM-DD、YYYY/MM/DD 或民國年）正規化並驗證為 YYYY-MM-DD。"""
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    cand: str | None = None
    m8 = re.match(r"^(\d{4})(\d{2})(\d{2})$", s)
    if m8:
        cand = f"{m8.group(1)}-{m8.group(2)}-{m8.group(3)}"
    else:
        m_iso = re.match(r"^(\d{4})[-/\.](\d{1,2})[-/\.](\d{1,2})$", s)
        if m_iso:
            cand = f"{int(m_iso.group(1)):04d}-{int(m_iso.group(2)):02d}-{int(m_iso.group(3)):02d}"
        else:
            cand = _roc_to_iso(s)
    if not cand:
        return None
    try:
        datetime.strptime(cand, "%Y-%m-%d")
        return cand
    except ValueError:
        return None


def _is_financial_code(code: str) -> bool:
    if code in NON_FINANCIAL_28_58_EXCEPTIONS:
        return False
    if code in KNOWN_FINANCIAL_CODES:
        return True
    return code[:2] in {"28", "58"}


def _is_common_code(code: str) -> bool:
    if not re.match(r"^[1-9]\d{3}$", code):
        return False
    if code.startswith("91"):
        return False
    return True


def _fmt_timestamps(epoch: int | float | None) -> dict[str, str]:
    if not epoch:
        return {
            "us_eastern": "無法確認",
            "taipei": "無法確認",
            "iso_utc": "無法確認",
        }
    dt_tp = datetime.fromtimestamp(float(epoch), tz=TAIPEI_TZ)
    dt_et = dt_tp.astimezone(US_EASTERN_TZ)
    return {
        "us_eastern": dt_et.strftime("%Y-%m-%d %H:%M %Z"),
        "taipei": dt_tp.strftime("%Y-%m-%d %H:%M Asia/Taipei"),
        "iso_taipei": dt_tp.isoformat(),
    }


def check_taiwan_trading_day(
    target_date: str,
    known_holidays: set[str] | None = None,
) -> dict[str, Any]:
    """檢查目標日期是否為台灣股市交易日（排除週末與已知國定假日）。"""
    dt = datetime.strptime(target_date, "%Y-%m-%d")
    weekday = dt.weekday()
    is_weekend = weekday >= 5
    holidays = known_holidays or set()
    is_holiday = target_date in holidays
    is_trading_day = not (is_weekend or is_holiday)
    if is_weekend:
        reason = "週末休市"
    elif is_holiday:
        reason = "國定假日休市"
    else:
        reason = "正常交易日"
    return {
        "target_date": target_date,
        "weekday": weekday,
        "is_weekend": is_weekend,
        "is_holiday": is_holiday,
        "is_trading_day": is_trading_day,
        "reason": reason,
    }


def fetch_finmind_us_quote(
    symbol_info: dict[str, str],
    target_date: str,
    token: str = "",
) -> dict[str, Any]:
    """FinMind v4 USStockPrice 備援（嚴格限制 end_date < target_date 杜絕前視偏差）。"""
    sym = symbol_info["symbol"]
    fm_sym = FINMIND_US_MAP.get(sym, sym)
    target_dt = datetime.strptime(target_date, "%Y-%m-%d")
    end_iso = (target_dt - timedelta(days=1)).strftime("%Y-%m-%d")
    start_iso = (target_dt - timedelta(days=14)).strftime("%Y-%m-%d")

    params = {
        "dataset": "USStockPrice",
        "data_id": fm_sym,
        "start_date": start_iso,
        "end_date": end_iso,
    }
    if token:
        params["token"] = token
    url = f"https://api.finmindtrade.com/api/v4/data?{urllib.parse.urlencode(params)}"

    base: dict[str, Any] = {
        "symbol": sym,
        "name": symbol_info["name"],
        "category": symbol_info["category"],
        "source": "FinMind USStockPrice (fallback)",
        "source_url": f"https://api.finmindtrade.com/api/v4/data?dataset=USStockPrice&data_id={fm_sym}",
    }
    if fm_sym != sym:
        base["fallback_proxy"] = fm_sym

    try:
        payload = _http_get_json(url, timeout=15)
        rows = payload.get("data") or []
        valid_rows = [
            r for r in rows
            if str(r.get("date", "")) < target_date and _parse_num(r.get("close")) is not None
        ]
        valid_rows.sort(key=lambda r: str(r.get("date", "")))
        if len(valid_rows) < 2:
            raise ValueError(f"FinMind USStockPrice returned insufficient bars (<2) for {fm_sym}")
        prev_row = valid_rows[-2]
        last_row = valid_rows[-1]
        price = _parse_num(last_row.get("close"))
        prev_close = _parse_num(prev_row.get("close"))
        change = (price - prev_close) if (price is not None and prev_close is not None) else None
        change_pct = (change / prev_close * 100.0) if (change is not None and prev_close) else None
        last_date = str(last_row.get("date", ""))
        return {
            **base,
            "price": round(price, 4) if price is not None else None,
            "prev_close": round(prev_close, 4) if prev_close is not None else None,
            "change": round(change, 4) if change is not None else None,
            "change_pct": round(change_pct, 2) if change_pct is not None else None,
            "currency": "USD",
            "quote_status": "已收盤",
            "as_of_us_eastern": f"{last_date} 16:00 EST",
            "as_of_taipei": f"{last_date} (美股收盤/FinMind)",
            "post_market_price": None,
        }
    except Exception as exc:
        return {
            **base,
            "price": None,
            "prev_close": None,
            "change": None,
            "change_pct": None,
            "quote_status": "無法確認",
            "as_of_us_eastern": "無法確認",
            "as_of_taipei": "無法確認",
            "error": str(exc),
        }


def fetch_yahoo_quote(
    symbol_info: dict[str, str],
    target_date: str | None = None,
    finmind_token: str = "",
) -> dict[str, Any]:
    """抓取 Yahoo Finance 1 日收盤變動（以 closes[-2] 修正 chartPreviousClose 5日誤差，並支援 query2 與 FinMind 備援）。"""
    sym = symbol_info["symbol"]
    encoded = urllib.parse.quote(sym, safe="")
    urls = [
        f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}?interval=1d&range=5d",
        f"https://query2.finance.yahoo.com/v8/finance/chart/{encoded}?interval=1d&range=5d",
    ]
    base = {
        "symbol": sym,
        "name": symbol_info["name"],
        "category": symbol_info["category"],
        "source": "Yahoo Finance",
        "source_url": f"https://finance.yahoo.com/quote/{encoded}",
    }

    last_exc: Exception | None = None
    for url in urls:
        try:
            data = _http_get_json(url, timeout=15)
            result = (data.get("chart", {}).get("result") or [None])[0]
            if not result:
                raise ValueError("empty chart result")
            meta = result.get("meta", {})
            quote_list = result.get("indicators", {}).get("quote") or [{}]
            raw_closes = (quote_list[0] or {}).get("close") or []
            closes = [val for c in raw_closes if (val := _parse_num(c)) is not None]

            price = _parse_num(meta.get("regularMarketPrice"))
            if price is None and closes:
                price = closes[-1]

            # 修正 Yahoo range=5d 下 chartPreviousClose 為 5 日前收盤價之問題
            if len(closes) >= 2:
                prev_close = closes[-2]
            else:
                prev_close = _parse_num(meta.get("previousClose") or meta.get("chartPreviousClose"))

            change = (price - prev_close) if (price is not None and prev_close is not None) else None
            change_pct = (change / prev_close * 100.0) if (change is not None and prev_close) else None
            market_time = meta.get("regularMarketTime")
            ts = _fmt_timestamps(market_time)

            state = str(meta.get("marketState", "")).upper()
            if state in {"CLOSED", "POST", "POSTPOST", "PRE", "PREPRE"}:
                quote_status = "已收盤"
            elif state == "REGULAR":
                quote_status = "即時/盤中延遲"
            else:
                quote_status = "延遲/待核實"

            return {
                **base,
                "price": round(price, 4) if price is not None else None,
                "prev_close": round(prev_close, 4) if prev_close is not None else None,
                "change": round(change, 4) if change is not None else None,
                "change_pct": round(change_pct, 2) if change_pct is not None else None,
                "currency": meta.get("currency", ""),
                "quote_status": quote_status,
                "as_of_us_eastern": ts["us_eastern"],
                "as_of_taipei": ts["taipei"],
                "post_market_price": _parse_num(meta.get("postMarketPrice")),
            }
        except Exception as exc:
            last_exc = exc
            continue

    # Yahoo query1 & query2 皆失敗（如 HTTP 429）時，對支援標的自動改用 FinMind USStockPrice
    if sym in FINMIND_US_MAP:
        eff_date = target_date or taipei_now().strftime("%Y-%m-%d")
        fm_res = fetch_finmind_us_quote(symbol_info, eff_date, token=finmind_token)
        if fm_res.get("price") is not None:
            fm_res["yahoo_error"] = str(last_exc)
            return fm_res

    return {
        **base,
        "price": None,
        "prev_close": None,
        "change": None,
        "change_pct": None,
        "quote_status": "無法確認",
        "as_of_us_eastern": "無法確認",
        "as_of_taipei": "無法確認",
        "error": str(last_exc) if last_exc else "unknown error",
    }


def fetch_twse_recent_fmtqik(target_dt: datetime) -> dict[str, Any]:
    """抓取最近三個月 TWSE FMTQIK，嚴格過濾 < target_date 計算前一交易日大盤與 5/20 日均量基準。"""
    target_iso = target_dt.strftime("%Y-%m-%d")
    rows: list[dict[str, Any]] = []
    seen_dates: set[str] = set()

    # 抓取當月與前兩個月（共 3 個月），確保農曆春節連假後仍有足夠 20 個交易日
    m0 = target_dt.replace(day=1)
    m1 = (m0 - timedelta(days=1)).replace(day=1)
    m2 = (m1 - timedelta(days=1)).replace(day=1)
    month_anchors = [
        target_dt.strftime("%Y%m%d"),
        m1.strftime("%Y%m%d"),
        m2.strftime("%Y%m%d"),
    ]
    for anchor in month_anchors:
        url = f"https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?response=json&date={anchor}"
        try:
            payload = _http_get_json(url, timeout=18)
            if payload.get("stat") != "OK" or not payload.get("data"):
                continue
            for r in payload["data"]:
                iso_date = _roc_to_iso(str(r[0]).strip())
                if not iso_date:
                    continue
                # 盤前嚴格不變數：僅納入嚴格小於 target_date 之歷史交易日
                if iso_date >= target_iso:
                    continue
                if iso_date in seen_dates:
                    continue
                seen_dates.add(iso_date)
                rows.append(
                    {
                        "date": iso_date,
                        "trade_volume_shares": _parse_num(r[1]),
                        "trade_value_twd": _parse_num(r[2]),
                        "transactions": _parse_num(r[3]),
                        "taiex": _parse_num(r[4]),
                        "change": _parse_num(r[5]),
                    }
                )
        except Exception:
            continue

    rows.sort(key=lambda x: x["date"])
    if not rows:
        return {
            "status": "無法確認",
            "source": "TWSE FMTQIK",
            "latest": None,
            "avg_5d_value_twd_billion": None,
            "avg_20d_value_twd_billion": None,
            "taiex_ma20": None,
            "recent_dates": [],
            "trading_days_loaded": 0,
        }

    latest = rows[-1]
    values_bn = [r["trade_value_twd"] / 1e8 for r in rows if r["trade_value_twd"]]
    taiex_vals = [r["taiex"] for r in rows if r["taiex"] is not None]
    avg_5d = round(sum(values_bn[-5:]) / len(values_bn[-5:]), 2) if len(values_bn) >= 5 else None
    avg_20d = round(sum(values_bn[-20:]) / len(values_bn[-20:]), 2) if len(values_bn) >= 20 else None
    taiex_ma20 = round(sum(taiex_vals[-20:]) / 20.0, 2) if len(taiex_vals) >= 20 else None
    latest_val_bn = round(latest["trade_value_twd"] / 1e8, 2) if latest["trade_value_twd"] else None

    return {
        "status": "已收盤",
        "source": "TWSE FMTQIK",
        "source_url": "https://www.twse.com.tw/zh/trading/historical/fmtqik.html",
        "latest": {
            **latest,
            "trade_value_billion_twd": latest_val_bn,
        },
        "avg_5d_value_twd_billion": avg_5d,
        "avg_20d_value_twd_billion": avg_20d,
        "taiex_ma20": taiex_ma20,
        "recent_dates": [r["date"] for r in rows[-25:]],
        "trading_days_loaded": len(rows),
    }


def fetch_twse_latest_t86_summary(
    target_dt: datetime,
    anchor_date: str | None = None,
) -> dict[str, Any]:
    """回溯嚴格小於 target_dt 之最近交易日抓取 TWSE T86 三大法人買賣超彙總、完整 by_code 與前十名。"""
    target_iso = target_dt.strftime("%Y-%m-%d")
    if anchor_date and anchor_date < target_iso:
        cursor = datetime.strptime(anchor_date, "%Y-%m-%d").replace(tzinfo=TAIPEI_TZ)
    else:
        cursor = target_dt - timedelta(days=1)

    for _ in range(12):
        if cursor.strftime("%Y-%m-%d") >= target_iso or cursor.weekday() >= 5:
            cursor -= timedelta(days=1)
            continue
        ymd = cursor.strftime("%Y%m%d")
        iso = cursor.strftime("%Y-%m-%d")
        url = f"https://www.twse.com.tw/rwd/zh/fund/T86?response=json&date={ymd}&selectType=ALLBUT0999"
        try:
            payload = _http_get_json(url, timeout=18)
            if payload.get("stat") == "OK" and payload.get("data"):
                raw_payload_date = str(payload.get("date") or "").strip()
                payload_iso: str | None = None
                if re.match(r"^\d{8}$", raw_payload_date):
                    payload_iso = f"{raw_payload_date[:4]}-{raw_payload_date[4:6]}-{raw_payload_date[6:8]}"
                elif re.match(r"^\d{4}-\d{2}-\d{2}$", raw_payload_date):
                    payload_iso = raw_payload_date
                if payload_iso and payload_iso >= target_iso:
                    cursor -= timedelta(days=1)
                    continue

                fields = [str(f).replace(" ", "") for f in payload.get("fields", [])]
                idx_code = next((i for i, f in enumerate(fields) if "證券代號" in f), 0)
                idx_name = next((i for i, f in enumerate(fields) if "證券名稱" in f), 1)
                idx_foreign_ex = next(
                    (i for i, f in enumerate(fields) if "外陸資買賣超股數" in f and "不含" in f),
                    next((i for i, f in enumerate(fields) if "外陸資買賣超股數" in f), -1),
                )
                idx_foreign_dealer = next(
                    (i for i, f in enumerate(fields) if "外資自營商買賣超股數" in f),
                    -1,
                )
                idx_trust = next((i for i, f in enumerate(fields) if "投信買賣超股數" in f), -1)
                idx_dealer_total = next(
                    (
                        i for i, f in enumerate(fields)
                        if "自營商買賣超股數" in f and "自行" not in f and "避險" not in f and "外資" not in f
                    ),
                    -1,
                )
                idx_dealer_self = next(
                    (i for i, f in enumerate(fields) if "自營商買賣超股數(自行買賣)" in f),
                    -1,
                )
                idx_dealer_hedge = next(
                    (i for i, f in enumerate(fields) if "自營商買賣超股數(避險)" in f),
                    -1,
                )
                idx_total = next((i for i, f in enumerate(fields) if "三大法人買賣超股數" in f), -1)

                records: list[dict[str, Any]] = []
                by_code: dict[str, dict[str, Any]] = {}
                for r in payload["data"]:
                    code = str(r[idx_code]).strip()
                    if not _is_common_code(code):
                        continue
                    f_ex = (_parse_num(r[idx_foreign_ex]) or 0.0) if idx_foreign_ex >= 0 else 0.0
                    f_dlr = (_parse_num(r[idx_foreign_dealer]) or 0.0) if idx_foreign_dealer >= 0 else 0.0
                    foreign_shares = f_ex + f_dlr
                    trust_shares = (_parse_num(r[idx_trust]) or 0.0) if idx_trust >= 0 else 0.0
                    if idx_dealer_total >= 0:
                        dealer_shares = _parse_num(r[idx_dealer_total]) or 0.0
                    else:
                        d_s = (_parse_num(r[idx_dealer_self]) or 0.0) if idx_dealer_self >= 0 else 0.0
                        d_h = (_parse_num(r[idx_dealer_hedge]) or 0.0) if idx_dealer_hedge >= 0 else 0.0
                        dealer_shares = d_s + d_h
                    total_shares = (
                        (_parse_num(r[idx_total]) or 0.0)
                        if idx_total >= 0
                        else (foreign_shares + trust_shares + dealer_shares)
                    )
                    name = str(r[idx_name]).strip()
                    entry = {
                        "code": code,
                        "name": name,
                        "foreign_net_shares": foreign_shares,
                        "trust_net_shares": trust_shares,
                        "dealer_net_shares": dealer_shares,
                        "inst_total_net_shares": total_shares,
                        "foreign_lots": round(foreign_shares / 1000.0, 1),
                        "trust_lots": round(trust_shares / 1000.0, 1),
                        "dealer_lots": round(dealer_shares / 1000.0, 1),
                        "inst_total_lots": round(total_shares / 1000.0, 1),
                    }
                    by_code[code] = entry
                    if not _is_financial_code(code):
                        records.append(entry)

                top_buy = sorted(records, key=lambda x: x["inst_total_lots"], reverse=True)[:10]
                top_sell = sorted(records, key=lambda x: x["inst_total_lots"])[:10]
                return {
                    "status": "已收盤",
                    "date": payload_iso or iso,
                    "raw_date": payload.get("date", ymd),
                    "source": "TWSE T86",
                    "source_url": "https://www.twse.com.tw/zh/trading/foreign/t86.html",
                    "common_stock_count": len(by_code),
                    "non_financial_stock_count": len(records),
                    "top_buy_10": top_buy,
                    "top_sell_10": top_sell,
                    "by_code": by_code,
                }
        except Exception:
            pass
        cursor -= timedelta(days=1)

    return {
        "status": "無法確認",
        "date": "無法確認",
        "source": "TWSE T86",
        "top_buy_10": [],
        "top_sell_10": [],
        "by_code": {},
    }


def fetch_taifex_night_futures(target_date: str | None = None) -> dict[str, Any]:
    """抓取期交所近月臺指期 (TX)、電子期 (TE)、台積電期貨 (CDF) 日夜盤資料，避免截斷並驗證日期新鮮度。"""
    url = "https://openapi.taifex.com.tw/v1/DailyMarketReportFut"
    try:
        rows = _http_get_json(url, timeout=18)
        if not isinstance(rows, list):
            raise ValueError("unexpected TAIFEX payload")

        target_contracts = ("TX", "TE", "CDF")
        grouped: dict[str, list[dict[str, Any]]] = {c: [] for c in target_contracts}
        for r in rows:
            c = str(r.get("Contract", "")).strip()
            if c in grouped:
                grouped[c].append(r)

        selected: list[dict[str, Any]] = []
        contracts_present: list[str] = []
        for c in target_contracts:
            c_rows = grouped[c]
            if not c_rows:
                continue
            contracts_present.append(c)
            # 同時保留最近到期之夜盤 (AfterMarket) 與日盤 (Regular) 各最多 2 筆，避免單一盤別擠掉夜盤
            month_key = lambda x: str(x.get("ContractMonth(Week)", x.get("ContractMonth", ""))).strip()
            after_rows = sorted(
                [r for r in c_rows if str(r.get("TradingSession", "")).strip() == "AfterMarket"],
                key=month_key,
            )
            regular_rows = sorted(
                [r for r in c_rows if str(r.get("TradingSession", "")).strip() != "AfterMarket"],
                key=month_key,
            )
            selected.extend(after_rows[:2] + regular_rows[:2])

        if not selected:
            raise ValueError("no TX/TE/CDF contracts found")

        parsed_dates: list[str] = []
        contract_dates: dict[str, list[str]] = {}
        contract_has_missing_date: dict[str, bool] = {}
        for r in selected:
            c = str(r.get("Contract", "")).strip()
            raw_d = str(r.get("Date", "")).strip()
            norm_d: str | None = None
            cand: str | None = None
            m8 = re.match(r"^(\d{4})(\d{2})(\d{2})$", raw_d)
            m_sep = re.match(r"^(\d{4})[-/](\d{2})[-/](\d{2})$", raw_d)
            if m8:
                cand = f"{m8.group(1)}-{m8.group(2)}-{m8.group(3)}"
            elif m_sep:
                cand = f"{m_sep.group(1)}-{m_sep.group(2)}-{m_sep.group(3)}"
            if cand:
                try:
                    datetime.strptime(cand, "%Y-%m-%d")
                    norm_d = cand
                except ValueError:
                    norm_d = None
            if norm_d:
                parsed_dates.append(norm_d)
                contract_dates.setdefault(c, []).append(norm_d)
            else:
                contract_has_missing_date[c] = True

        latest_date = max(parsed_dates) if parsed_dates else None
        oldest_date = min(parsed_dates) if parsed_dates else None
        stale_contracts: list[str] = []
        is_stale = False
        if target_date:
            try:
                t_dt = datetime.strptime(target_date, "%Y-%m-%d")
            except ValueError:
                t_dt = None
            if t_dt is None or not parsed_dates:
                stale_contracts = list(contracts_present)
                is_stale = True
            else:
                for c in contracts_present:
                    c_dates = contract_dates.get(c) or []
                    if not c_dates or contract_has_missing_date.get(c, False):
                        stale_contracts.append(c)
                        continue
                    c_is_stale = False
                    for d in c_dates:
                        c_dt = datetime.strptime(d, "%Y-%m-%d")
                        c_diff = (t_dt - c_dt).days
                        if c_diff > 4 or c_diff < 0:
                            c_is_stale = True
                            break
                    if c_is_stale:
                        stale_contracts.append(c)
                o_dt = datetime.strptime(oldest_date, "%Y-%m-%d")
                o_diff = (t_dt - o_dt).days
                is_stale = bool(stale_contracts) or (o_diff > 4 or o_diff < 0)
        elif any(contract_has_missing_date.values()) or not parsed_dates:
            stale_contracts = [
                c for c in contracts_present
                if contract_has_missing_date.get(c, False) or not contract_dates.get(c)
            ]
            is_stale = True

        has_after_market = any(
            str(r.get("TradingSession", "")).strip() == "AfterMarket" for r in selected
        )
        status = "資料過期/待核實" if is_stale else "已收盤/官方 OpenAPI"

        return {
            "status": status,
            "source": "TAIFEX OpenAPI DailyMarketReportFut",
            "source_url": "https://www.taifex.com.tw/cht/3/futDailyMarketReport",
            "latest_date": latest_date,
            "oldest_date": oldest_date,
            "is_stale": is_stale,
            "stale_contracts": stale_contracts,
            "has_after_market": has_after_market,
            "contracts_present": contracts_present,
            "contracts": selected,
            "note": "已依 TX/TE/CDF 分組保留近月日夜盤；請核對 TradingSession 欄位區分 Regular(日盤) 與 AfterMarket(夜盤)。",
        }
    except Exception as exc:
        return {
            "status": "無法確認",
            "source": "TAIFEX",
            "source_url": "https://www.taifex.com.tw/cht/3/futDailyMarketReport",
            "latest_date": None,
            "oldest_date": None,
            "is_stale": True,
            "stale_contracts": [],
            "has_after_market": False,
            "contracts_present": [],
            "contracts": [],
            "error": str(exc),
        }


def parse_mi_index_payload(payload: dict[str, Any], date_iso: str) -> dict[str, Any]:
    """解析 TWSE MI_INDEX JSON（嚴格依標題比對表格，絕不使用 tables[-1]）。"""
    if not isinstance(payload, dict) or payload.get("stat") != "OK":
        return {"status": "無法確認", "date": date_iso, "stocks": {}, "breadth": {}}

    tables = payload.get("tables") or []
    stocks: dict[str, dict[str, Any]] = {}
    breadth: dict[str, Any] = {}

    for tbl in tables:
        if not isinstance(tbl, dict):
            continue
        title = str(tbl.get("title", ""))
        data = tbl.get("data") or []
        if not data:
            continue

        if "漲跌證券數合計" in title:
            # 取「股票」欄（通常 col 2；若只有 2 欄則取 col 1）
            for row in data:
                label = str(row[0]).strip()
                val_str = str(row[2] if len(row) >= 3 else row[1]).strip()
                m_pair = re.match(r"^([\d,]+)\(([\d,]+)\)$", val_str)
                main_num = _parse_num(m_pair.group(1) if m_pair else val_str)
                sub_num = _parse_num(m_pair.group(2)) if m_pair else None
                if "上漲" in label:
                    breadth["up"] = int(main_num) if main_num is not None else None
                    breadth["limit_up"] = int(sub_num) if sub_num is not None else 0
                elif "下跌" in label:
                    breadth["down"] = int(main_num) if main_num is not None else None
                    breadth["limit_down"] = int(sub_num) if sub_num is not None else 0
                elif "持平" in label:
                    breadth["flat"] = int(main_num) if main_num is not None else None

        elif "每日收盤行情" in title:
            for row in data:
                if len(row) < 15:
                    continue
                code = str(row[0]).strip()
                if not re.match(r"^\d{4}$", code):
                    continue
                close_px = _parse_num(row[8])
                if close_px is None or close_px <= 0:
                    continue
                last_bid_px = _parse_num(row[11])
                last_bid_vol = _parse_num(row[12])
                last_ask_px = _parse_num(row[13])
                last_ask_vol = _parse_num(row[14])

                is_limit_up_lock = bool(
                    last_bid_px is not None
                    and last_bid_px > 0
                    and (last_ask_px is None or last_ask_px <= 0 or (last_ask_vol is not None and last_ask_vol == 0))
                )
                is_limit_down_lock = bool(
                    last_ask_px is not None
                    and last_ask_px > 0
                    and (last_bid_px is None or last_bid_px <= 0 or (last_bid_vol is not None and last_bid_vol == 0))
                )

                dir_raw = str(row[9])
                dir_text = re.sub(r"<[^>]*>", "", dir_raw).strip()
                dir_upper = dir_text.upper()
                chg_abs = _parse_num(row[10]) or 0.0
                is_ex_div = ("X" in dir_upper) or ("除權" in dir_text) or ("除息" in dir_text)
                if is_ex_div:
                    signed_chg = 0.0
                elif "-" in dir_text or "－" in dir_text or "−" in dir_text:
                    signed_chg = -abs(chg_abs)
                elif "+" in dir_text or "＋" in dir_text:
                    signed_chg = abs(chg_abs)
                elif "green" in dir_raw.lower():
                    signed_chg = -abs(chg_abs)
                elif "red" in dir_raw.lower():
                    signed_chg = abs(chg_abs)
                else:
                    signed_chg = chg_abs

                prev_est = close_px - signed_chg
                ret_1d = (signed_chg / prev_est) if (not is_ex_div and prev_est and prev_est > 0) else None

                stocks[code] = {
                    "code": code,
                    "name": str(row[1]).strip(),
                    "volume_shares": _parse_num(row[2]) or 0.0,
                    "transactions": _parse_num(row[3]) or 0.0,
                    "turnover_twd": _parse_num(row[4]) or 0.0,
                    "open": _parse_num(row[5]),
                    "high": _parse_num(row[6]),
                    "low": _parse_num(row[7]),
                    "close": close_px,
                    "change": round(signed_chg, 4),
                    "ret_1d": round(ret_1d, 6) if ret_1d is not None else None,
                    "last_bid_price": last_bid_px,
                    "last_ask_price": last_ask_px,
                    "is_limit_up_lock": is_limit_up_lock,
                    "is_limit_down_lock": is_limit_down_lock,
                }

    return {
        "status": "已收盤" if stocks else "無法確認",
        "date": date_iso,
        "source": "TWSE MI_INDEX",
        "stock_count": len(stocks),
        "breadth": breadth,
        "stocks": stocks,
    }


def fetch_twse_mi_index(
    trade_date_iso: str | None,
    allow_stock_day_all_fallback: bool = True,
) -> dict[str, Any]:
    """抓取指定交易日（必須 <= T-1）之 TWSE MI_INDEX 收盤行情；失敗時可視日期相符性降級至 STOCK_DAY_ALL。"""
    if not trade_date_iso:
        return {"status": "無法確認", "date": None, "source": "TWSE MI_INDEX", "stocks": {}, "breadth": {}}

    ymd = trade_date_iso.replace("-", "")
    url = f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?response=json&date={ymd}&type=ALLBUT0999"
    try:
        payload = _http_get_json(url, timeout=20)
        payload_iso = _normalize_payload_date(payload.get("date")) if isinstance(payload, dict) else None
        if payload_iso and payload_iso > trade_date_iso:
            mi_err = f"MI_INDEX returned future date {payload_iso} > {trade_date_iso}"
        else:
            parsed = parse_mi_index_payload(payload, trade_date_iso)
            if parsed["stocks"]:
                return parsed
            mi_err = "MI_INDEX returned no stocks"
    except Exception as exc:
        mi_err = str(exc)

    if allow_stock_day_all_fallback:
        try:
            fb_url = "https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY_ALL?response=json"
            fb_payload = _http_get_json(fb_url, timeout=18)
            fb_date = str(fb_payload.get("date", "")).strip()
            if fb_payload.get("stat") == "OK" and fb_date == ymd and fb_payload.get("data"):
                stocks: dict[str, dict[str, Any]] = {}
                for row in fb_payload["data"]:
                    if len(row) < 10:
                        continue
                    code = str(row[0]).strip()
                    if not re.match(r"^\d{4}$", code):
                        continue
                    close_px = _parse_num(row[7])
                    if close_px is None or close_px <= 0:
                        continue
                    stocks[code] = {
                        "code": code,
                        "name": str(row[1]).strip(),
                        "volume_shares": _parse_num(row[2]) or 0.0,
                        "turnover_twd": _parse_num(row[3]) or 0.0,
                        "open": _parse_num(row[4]),
                        "high": _parse_num(row[5]),
                        "low": _parse_num(row[6]),
                        "close": close_px,
                        "change": _parse_num(row[8]) or 0.0,
                        "transactions": _parse_num(row[9]) or 0.0,
                        "ret_1d": None,
                        "last_bid_price": None,
                        "last_ask_price": None,
                        "is_limit_up_lock": False,
                        "is_limit_down_lock": False,
                    }
                if stocks:
                    return {
                        "status": "已收盤",
                        "date": trade_date_iso,
                        "source": "TWSE STOCK_DAY_ALL (fallback)",
                        "stock_count": len(stocks),
                        "breadth": {},
                        "stocks": stocks,
                    }
        except Exception:
            pass

    return {
        "status": "無法確認",
        "date": trade_date_iso,
        "source": "TWSE MI_INDEX",
        "stock_count": 0,
        "breadth": {},
        "stocks": {},
        "error": mi_err,
    }


def parse_mi_margn_payload(payload: dict[str, Any], date_iso: str) -> dict[str, Any]:
    """解析 TWSE MI_MARGN（嚴格使用位置索引避免重複表頭覆寫）。"""
    if not isinstance(payload, dict) or payload.get("stat") != "OK":
        return {"status": "無法確認", "date": date_iso, "source": "TWSE MI_MARGN", "by_code": {}}

    by_code: dict[str, dict[str, Any]] = {}
    for tbl in payload.get("tables") or []:
        if not isinstance(tbl, dict):
            continue
        title = str(tbl.get("title", ""))
        if "融資融券彙總" not in title:
            continue
        for row in tbl.get("data") or []:
            if len(row) < 13:
                continue
            code = str(row[0]).strip()
            if not re.match(r"^\d{4}$", code):
                continue
            margin_buy = _parse_num(row[2]) or 0.0
            margin_sell = _parse_num(row[3]) or 0.0
            margin_prev = _parse_num(row[5]) or 0.0
            margin_bal = _parse_num(row[6]) or 0.0
            short_prev = _parse_num(row[11]) or 0.0
            short_bal = _parse_num(row[12]) or 0.0
            by_code[code] = {
                "code": code,
                "name": str(row[1]).strip(),
                "margin_buy": margin_buy,
                "margin_sell": margin_sell,
                "margin_balance": margin_bal,
                "margin_change": margin_bal - margin_prev,
                "short_balance": short_bal,
                "short_change": short_bal - short_prev,
            }

    return {
        "status": "已收盤" if by_code else "無法確認",
        "date": date_iso,
        "source": "TWSE MI_MARGN",
        "count": len(by_code),
        "by_code": by_code,
    }


def fetch_twse_mi_margn(trade_date_iso: str | None) -> dict[str, Any]:
    if not trade_date_iso:
        return {"status": "無法確認", "date": None, "source": "TWSE MI_MARGN", "by_code": {}}
    ymd = trade_date_iso.replace("-", "")
    url = f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?response=json&date={ymd}&selectType=ALL"
    try:
        payload = _http_get_json(url, timeout=18)
        payload_iso = _normalize_payload_date(payload.get("date")) if isinstance(payload, dict) else None
        if payload_iso and payload_iso > trade_date_iso:
            return {
                "status": "無法確認",
                "date": trade_date_iso,
                "source": "TWSE MI_MARGN",
                "by_code": {},
                "error": f"future payload date {payload_iso} > {trade_date_iso}",
            }
        return parse_mi_margn_payload(payload, trade_date_iso)
    except Exception as exc:
        return {"status": "無法確認", "date": trade_date_iso, "source": "TWSE MI_MARGN", "by_code": {}, "error": str(exc)}


def parse_bwibbu_payload(payload: dict[str, Any], date_iso: str) -> dict[str, Any]:
    """解析 TWSE BWIBBU_d 本益比、殖利率與股價淨值比。"""
    if not isinstance(payload, dict) or payload.get("stat") != "OK":
        return {"status": "無法確認", "date": date_iso, "source": "TWSE BWIBBU_d", "by_code": {}}

    fields = [str(f).replace(" ", "") for f in payload.get("fields", [])]
    rows = payload.get("data") or []
    if not rows and payload.get("tables"):
        tbl = payload["tables"][0]
        fields = [str(f).replace(" ", "") for f in tbl.get("fields", [])]
        rows = tbl.get("data") or []

    idx_code = next((i for i, f in enumerate(fields) if "證券代號" in f), 0)
    idx_yield = next((i for i, f in enumerate(fields) if "殖利率" in f), 2)
    idx_pe = next((i for i, f in enumerate(fields) if "本益比" in f), 4)
    idx_pb = next((i for i, f in enumerate(fields) if "股價淨值比" in f), 5)

    by_code: dict[str, dict[str, Any]] = {}
    for row in rows:
        if len(row) <= max(idx_code, idx_yield, idx_pe, idx_pb):
            continue
        code = str(row[idx_code]).strip()
        if not re.match(r"^\d{4}$", code):
            continue
        by_code[code] = {
            "code": code,
            "dividend_yield": _parse_num(row[idx_yield]),
            "pe_ratio": _parse_num(row[idx_pe]),
            "pb_ratio": _parse_num(row[idx_pb]),
        }

    return {
        "status": "已收盤" if by_code else "無法確認",
        "date": date_iso,
        "source": "TWSE BWIBBU_d",
        "count": len(by_code),
        "by_code": by_code,
    }


def fetch_twse_bwibbu(trade_date_iso: str | None) -> dict[str, Any]:
    if not trade_date_iso:
        return {"status": "無法確認", "date": None, "source": "TWSE BWIBBU_d", "by_code": {}}
    ymd = trade_date_iso.replace("-", "")
    url = f"https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU_d?response=json&date={ymd}&selectType=ALL"
    try:
        payload = _http_get_json(url, timeout=18)
        payload_iso = _normalize_payload_date(payload.get("date")) if isinstance(payload, dict) else None
        if payload_iso and payload_iso > trade_date_iso:
            return {
                "status": "無法確認",
                "date": trade_date_iso,
                "source": "TWSE BWIBBU_d",
                "by_code": {},
                "error": f"future payload date {payload_iso} > {trade_date_iso}",
            }
        return parse_bwibbu_payload(payload, trade_date_iso)
    except Exception as exc:
        return {"status": "無法確認", "date": trade_date_iso, "source": "TWSE BWIBBU_d", "by_code": {}, "error": str(exc)}


def parse_twtb4u_payload(payload: dict[str, Any], date_iso: str) -> dict[str, Any]:
    """解析 TWSE TWTB4U 當日沖銷交易標的與暫停現股當沖註記（相容休市日 stat=OK 異常格式）。"""
    if not isinstance(payload, dict) or payload.get("stat") != "OK":
        return {"status": "無法確認", "date": date_iso, "source": "TWSE TWTB4U", "by_code": {}, "suspended_codes": []}

    by_code: dict[str, dict[str, Any]] = {}
    suspended_codes: list[str] = []
    for tbl in payload.get("tables") or []:
        if not isinstance(tbl, dict):
            continue
        title = str(tbl.get("title", ""))
        fields = tbl.get("fields") or []
        if "當日沖銷交易標的及成交量值" not in title or len(fields) != 6:
            continue
        for row in tbl.get("data") or []:
            if len(row) < 6:
                continue
            code = str(row[0]).strip()
            if not re.match(r"^\d{4}$", code):
                continue
            suspended = str(row[2]).strip().upper() == "Y"
            if suspended:
                suspended_codes.append(code)
            by_code[code] = {
                "code": code,
                "name": str(row[1]).strip(),
                "daytrade_suspended": suspended,
                "daytrade_volume_shares": _parse_num(row[3]) or 0.0,
                "daytrade_buy_twd": _parse_num(row[4]) or 0.0,
                "daytrade_sell_twd": _parse_num(row[5]) or 0.0,
            }

    return {
        "status": "已收盤" if by_code else "無法確認",
        "date": date_iso,
        "source": "TWSE TWTB4U",
        "count": len(by_code),
        "suspended_codes": sorted(set(suspended_codes)),
        "by_code": by_code,
    }


def fetch_twse_twtb4u(trade_date_iso: str | None) -> dict[str, Any]:
    if not trade_date_iso:
        return {"status": "無法確認", "date": None, "source": "TWSE TWTB4U", "by_code": {}, "suspended_codes": []}
    ymd = trade_date_iso.replace("-", "")
    url = f"https://www.twse.com.tw/rwd/zh/dayTrading/TWTB4U?response=json&date={ymd}"
    try:
        payload = _http_get_json(url, timeout=18)
        payload_iso = _normalize_payload_date(payload.get("date")) if isinstance(payload, dict) else None
        if payload_iso and payload_iso > trade_date_iso:
            return {
                "status": "無法確認",
                "date": trade_date_iso,
                "source": "TWSE TWTB4U",
                "by_code": {},
                "suspended_codes": [],
                "error": f"future payload date {payload_iso} > {trade_date_iso}",
            }
        return parse_twtb4u_payload(payload, trade_date_iso)
    except Exception as exc:
        return {
            "status": "無法確認",
            "date": trade_date_iso,
            "source": "TWSE TWTB4U",
            "by_code": {},
            "suspended_codes": [],
            "error": str(exc),
        }


def parse_punish_payload(payload: dict[str, Any], target_date_iso: str) -> dict[str, Any]:
    """解析 TWSE 處置有價證券公告，篩選出於 target_date_iso 生效中之處置股。"""
    if not isinstance(payload, dict) or payload.get("stat") != "OK":
        return {"status": "無法確認", "target_date": target_date_iso, "source": "TWSE punish", "active_codes": [], "records": []}

    active_codes: set[str] = set()
    records: list[dict[str, Any]] = []
    for row in payload.get("data") or []:
        if len(row) < 7:
            continue
        code = str(row[2]).strip()
        if not re.match(r"^\d{4}$", code):
            continue
        period_str = str(row[6]).strip()
        m = re.search(r"(\d{2,3}[./-]\d{1,2}[./-]\d{1,2})\s*[～~至-]\s*(\d{2,3}[./-]\d{1,2}[./-]\d{1,2})", period_str)
        if not m:
            continue
        start_iso = _roc_to_iso(m.group(1))
        end_iso = _roc_to_iso(m.group(2))
        if not start_iso or not end_iso:
            continue
        is_active = start_iso <= target_date_iso <= end_iso
        if is_active:
            active_codes.add(code)
            records.append(
                {
                    "code": code,
                    "name": str(row[3]).strip(),
                    "start_date": start_iso,
                    "end_date": end_iso,
                    "period_raw": period_str,
                }
            )

    return {
        "status": "已核實",
        "target_date": target_date_iso,
        "source": "TWSE punish",
        "active_codes": sorted(active_codes),
        "records": records,
    }


def fetch_twse_punish(target_date_iso: str, anchor_date_iso: str | None) -> dict[str, Any]:
    """查詢處置股公告（endDate 嚴格設為 anchor_date_iso < target_date_iso）。"""
    t_dt = datetime.strptime(target_date_iso, "%Y-%m-%d")
    end_iso = anchor_date_iso if (anchor_date_iso and anchor_date_iso < target_date_iso) else (t_dt - timedelta(days=1)).strftime("%Y-%m-%d")
    start_iso = (t_dt - timedelta(days=45)).strftime("%Y-%m-%d")
    url = (
        f"https://www.twse.com.tw/rwd/zh/announcement/punish?response=json"
        f"&startDate={start_iso.replace('-', '')}&endDate={end_iso.replace('-', '')}"
    )
    try:
        payload = _http_get_json(url, timeout=18)
        return parse_punish_payload(payload, target_date_iso)
    except Exception as exc:
        return {
            "status": "無法確認",
            "target_date": target_date_iso,
            "source": "TWSE punish",
            "active_codes": [],
            "records": [],
            "error": str(exc),
        }


def parse_notice_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """解析 TWSE 注意交易資訊公告（支援點分隔民國日期 115.11.27）。"""
    if not isinstance(payload, dict) or payload.get("stat") != "OK":
        return {"status": "無法確認", "source": "TWSE notice", "recent_codes": [], "records": []}

    recent_codes: set[str] = set()
    records: list[dict[str, Any]] = []
    for row in payload.get("data") or []:
        if len(row) < 6:
            continue
        code = str(row[1]).strip()
        if not re.match(r"^\d{4}$", code):
            continue
        date_iso = _roc_to_iso(str(row[5]).strip()) or str(row[5]).strip()
        recent_codes.add(code)
        records.append({"code": code, "name": str(row[2]).strip(), "date": date_iso})

    return {
        "status": "已核實",
        "source": "TWSE notice",
        "recent_codes": sorted(recent_codes),
        "records": records,
    }


def fetch_twse_notice(anchor_date_iso: str | None) -> dict[str, Any]:
    if not anchor_date_iso:
        return {"status": "無法確認", "source": "TWSE notice", "recent_codes": [], "records": []}
    end_dt = datetime.strptime(anchor_date_iso, "%Y-%m-%d")
    start_iso = (end_dt - timedelta(days=7)).strftime("%Y-%m-%d")
    url = (
        f"https://www.twse.com.tw/rwd/zh/announcement/notice?response=json"
        f"&startDate={start_iso.replace('-', '')}&endDate={anchor_date_iso.replace('-', '')}"
    )
    try:
        payload = _http_get_json(url, timeout=18)
        return parse_notice_payload(payload)
    except Exception as exc:
        return {"status": "無法確認", "source": "TWSE notice", "recent_codes": [], "records": [], "error": str(exc)}


def fetch_news_headlines(max_per_feed: int = 8) -> list[dict[str, str]]:
    """從公開 RSS 抓取近 24 小時重要台股與美股半導體新聞候選清單。"""
    items: list[dict[str, str]] = []
    seen_titles: set[str] = set()
    for category, feed_url in NEWS_FEEDS:
        try:
            raw = _http_get(feed_url, timeout=15)
            root = ET.fromstring(raw)
            for item in root.findall(".//item")[:max_per_feed]:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub_date = (item.findtext("pubDate") or "").strip()
                source_el = item.find("source")
                source_name = (source_el.text or "").strip() if source_el is not None else "RSS"
                if not title or title in seen_titles:
                    continue
                seen_titles.add(title)
                items.append(
                    {
                        "category": category,
                        "title": title,
                        "source": source_name,
                        "published_raw": pub_date,
                        "url": link,
                    }
                )
        except Exception:
            continue
    return items


def collect_all_premarket_facts(target_date: str, finmind_token: str = "") -> dict[str, Any]:
    """彙整所有盤前已確認市場數據（嚴格對齊 <= T-1 / 美股隔夜收盤）。"""
    now_tp = taipei_now()
    target_dt = datetime.strptime(target_date, "%Y-%m-%d").replace(tzinfo=TAIPEI_TZ)

    trading_day_check = check_taiwan_trading_day(target_date)
    fmtqik = fetch_twse_recent_fmtqik(target_dt)
    anchor_date: str | None = (fmtqik.get("latest") or {}).get("date")

    cross_market = [
        fetch_yahoo_quote(s, target_date=target_date, finmind_token=finmind_token)
        for s in CROSS_MARKET_SYMBOLS
    ]
    t86 = fetch_twse_latest_t86_summary(target_dt, anchor_date=anchor_date)
    if not anchor_date and t86.get("date") and t86["date"] != "無法確認":
        anchor_date = t86["date"]

    taifex = fetch_taifex_night_futures(target_date=target_date)
    mi_index = fetch_twse_mi_index(anchor_date)
    mi_margn = fetch_twse_mi_margn(anchor_date)
    bwibbu = fetch_twse_bwibbu(anchor_date)
    twtb4u = fetch_twse_twtb4u(anchor_date)
    punish = fetch_twse_punish(target_date, anchor_date)
    notice = fetch_twse_notice(anchor_date)
    news = fetch_news_headlines()

    return {
        "target_date": target_date,
        "collected_at_taipei": now_tp.strftime("%Y-%m-%d %H:%M:%S Asia/Taipei"),
        "trading_day_check": trading_day_check,
        "anchor_trade_date": anchor_date,
        "cross_market": cross_market,
        "twse_prev_close": fmtqik,
        "twse_t86_latest": t86,
        "taifex_futures": taifex,
        "mi_index": mi_index,
        "mi_margn": mi_margn,
        "bwibbu": bwibbu,
        "twtb4u": twtb4u,
        "punish": punish,
        "notice": notice,
        "news_candidates": news,
        "wantgoo_broker_status": {
            "status": "待 AI 檢索核實或標註無法確認",
            "rule": "排除 ETF 與金融股、僅納入可確認股價 <= 300 元者；若無法存取或欄位缺漏，明確標註「無法確認」，不可用他處資料冒充。",
        },
    }
