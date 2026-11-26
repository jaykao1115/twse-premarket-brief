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

from src.config import TAIPEI_TZ, US_EASTERN_TZ, taipei_now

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
    if not s or s in {"--", "-", "N/A", "null"}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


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


def fetch_yahoo_quote(symbol_info: dict[str, str]) -> dict[str, Any]:
    sym = symbol_info["symbol"]
    encoded = urllib.parse.quote(sym, safe="")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}?interval=1d&range=5d"
    base = {
        "symbol": sym,
        "name": symbol_info["name"],
        "category": symbol_info["category"],
        "source": "Yahoo Finance",
        "source_url": f"https://finance.yahoo.com/quote/{encoded}",
    }
    try:
        data = _http_get_json(url, timeout=15)
        result = (data.get("chart", {}).get("result") or [None])[0]
        if not result:
            raise ValueError("empty chart result")
        meta = result.get("meta", {})
        price = _parse_num(meta.get("regularMarketPrice"))
        prev_close = _parse_num(meta.get("chartPreviousClose") or meta.get("previousClose"))
        change = (price - prev_close) if (price is not None and prev_close is not None) else None
        change_pct = (change / prev_close * 100.0) if (change is not None and prev_close) else None
        market_time = meta.get("regularMarketTime")
        ts = _fmt_timestamps(market_time)

        # 判別報價狀態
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


def fetch_twse_recent_fmtqik(target_dt: datetime) -> dict[str, Any]:
    """抓取最近兩個月 TWSE FMTQIK，計算前一交易日大盤與 5 日／20 日均量基準。"""
    rows: list[dict[str, Any]] = []
    seen_dates: set[str] = set()

    # 抓取當月與前一個月，確保跨月初時仍有足夠 20 個交易日
    month_anchors = [
        target_dt.strftime("%Y%m%d"),
        (target_dt.replace(day=1) - timedelta(days=5)).strftime("%Y%m%d"),
    ]
    for anchor in month_anchors:
        url = f"https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?response=json&date={anchor}"
        try:
            payload = _http_get_json(url, timeout=18)
            if payload.get("stat") != "OK" or not payload.get("data"):
                continue
            for r in payload["data"]:
                raw_date = str(r[0]).strip()
                m = re.match(r"^(\d{2,3})/(\d{1,2})/(\d{1,2})$", raw_date)
                if not m:
                    continue
                y = int(m.group(1)) + 1911
                iso_date = f"{y:04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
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
        }

    latest = rows[-1]
    values_bn = [r["trade_value_twd"] / 1e8 for r in rows if r["trade_value_twd"]]
    avg_5d = round(sum(values_bn[-5:]) / len(values_bn[-5:]), 2) if len(values_bn) >= 5 else None
    avg_20d = round(sum(values_bn[-20:]) / len(values_bn[-20:]), 2) if len(values_bn) >= 20 else None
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
        "trading_days_loaded": len(rows),
    }


def fetch_twse_latest_t86_summary(target_dt: datetime) -> dict[str, Any]:
    """回溯最近交易日抓取 TWSE T86 三大法人買賣超彙總與前十名。"""
    cursor = target_dt
    for _ in range(10):
        if cursor.weekday() >= 5:
            cursor -= timedelta(days=1)
            continue
        ymd = cursor.strftime("%Y%m%d")
        url = f"https://www.twse.com.tw/rwd/zh/fund/T86?response=json&date={ymd}&selectType=ALLBUT0999"
        try:
            payload = _http_get_json(url, timeout=18)
            if payload.get("stat") == "OK" and payload.get("data"):
                fields = [str(f).replace(" ", "") for f in payload.get("fields", [])]
                idx_code = next((i for i, f in enumerate(fields) if "證券代號" in f), 0)
                idx_name = next((i for i, f in enumerate(fields) if "證券名稱" in f), 1)
                idx_foreign = next((i for i, f in enumerate(fields) if "外陸資買賣超股數" in f), -1)
                idx_trust = next((i for i, f in enumerate(fields) if "投信買賣超股數" in f), -1)
                idx_total = next((i for i, f in enumerate(fields) if "三大法人買賣超股數" in f), -1)

                records = []
                for r in payload["data"]:
                    code = str(r[idx_code]).strip()
                    if not re.match(r"^[1-9]\d{3}$", code):
                        continue
                    total_shares = _parse_num(r[idx_total]) if idx_total >= 0 else 0.0
                    foreign_shares = _parse_num(r[idx_foreign]) if idx_foreign >= 0 else 0.0
                    trust_shares = _parse_num(r[idx_trust]) if idx_trust >= 0 else 0.0
                    records.append(
                        {
                            "code": code,
                            "name": str(r[idx_name]).strip(),
                            "foreign_lots": round((foreign_shares or 0.0) / 1000.0, 1),
                            "trust_lots": round((trust_shares or 0.0) / 1000.0, 1),
                            "inst_total_lots": round((total_shares or 0.0) / 1000.0, 1),
                        }
                    )
                top_buy = sorted(records, key=lambda x: x["inst_total_lots"], reverse=True)[:10]
                top_sell = sorted(records, key=lambda x: x["inst_total_lots"])[:10]
                return {
                    "status": "已收盤",
                    "date": payload.get("date", ymd),
                    "source": "TWSE T86",
                    "source_url": "https://www.twse.com.tw/zh/trading/foreign/t86.html",
                    "common_stock_count": len(records),
                    "top_buy_10": top_buy,
                    "top_sell_10": top_sell,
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
    }


def fetch_taifex_night_futures() -> dict[str, Any]:
    """嘗試抓取期交所近月臺指期／夜盤參考資料；若官方頁無法直接解析則誠實標註無法確認。"""
    url = "https://openapi.taifex.com.tw/v1/DailyMarketReportFut"
    try:
        rows = _http_get_json(url, timeout=18)
        if not isinstance(rows, list):
            raise ValueError("unexpected TAIFEX payload")
        tx_rows = [
            r for r in rows
            if str(r.get("Contract", "")).strip() in {"TX", "TE", "CDF"}
        ]
        if not tx_rows:
            raise ValueError("no TX/TE/CDF contracts found")
        return {
            "status": "已收盤/官方 OpenAPI",
            "source": "TAIFEX OpenAPI DailyMarketReportFut",
            "source_url": "https://www.taifex.com.tw/cht/3/futDailyMarketReport",
            "contracts": tx_rows[:12],
            "note": "請核對 TradingSession 欄位區分 Regular(日盤) 與 AfterMarket(夜盤)，不同時點不得混比價差。",
        }
    except Exception as exc:
        return {
            "status": "無法確認",
            "source": "TAIFEX",
            "source_url": "https://www.taifex.com.tw/cht/3/futDailyMarketReport",
            "contracts": [],
            "error": str(exc),
        }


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


def collect_all_premarket_facts(target_date: str) -> dict[str, Any]:
    """彙整所有盤前已確認市場數據與時間戳記。"""
    now_tp = taipei_now()
    target_dt = datetime.strptime(target_date, "%Y-%m-%d").replace(tzinfo=TAIPEI_TZ)

    cross_market = [fetch_yahoo_quote(s) for s in CROSS_MARKET_SYMBOLS]
    fmtqik = fetch_twse_recent_fmtqik(target_dt)
    t86 = fetch_twse_latest_t86_summary(target_dt)
    taifex = fetch_taifex_night_futures()
    news = fetch_news_headlines()

    return {
        "target_date": target_date,
        "collected_at_taipei": now_tp.strftime("%Y-%m-%d %H:%M:%S Asia/Taipei"),
        "cross_market": cross_market,
        "twse_prev_close": fmtqik,
        "twse_t86_latest": t86,
        "taifex_futures": taifex,
        "news_candidates": news,
        "wantgoo_broker_status": {
            "status": "待 AI 檢索核實或標註無法確認",
            "rule": "排除 ETF 與金融股、僅納入可確認股價 <= 300 元者；若無法存取或欄位缺漏，明確標註「無法確認」，不可用他處資料冒充。",
        },
    }
