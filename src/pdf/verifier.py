"""單頁直式 9:16 手機版 PDF 機械檢查、文字層檢查與轉圖目視驗證。"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from PIL import Image


def _inspect_pdf_mechanical(pdf_path: Path) -> dict[str, Any]:
    """檢查頁數、MediaBox 尺寸與文字層（優先使用 pypdf，無安裝時使用純 Python 與 pdftotext 備援）。"""
    page_count = 0
    width_pt = 0.0
    height_pt = 0.0
    extracted_text = ""

    try:
        from pypdf import PdfReader

        reader = PdfReader(str(pdf_path))
        page_count = len(reader.pages)
        if page_count > 0:
            box = reader.pages[0].mediabox
            width_pt = float(box.width)
            height_pt = float(box.height)
            extracted_text = "\n".join((p.extract_text() or "") for p in reader.pages)
    except ImportError:
        raw = pdf_path.read_bytes()
        # 純 Python 解析 /Type /Page 與 /MediaBox
        pages = re.findall(rb"/Type\s*/Page\b(?!s)", raw)
        page_count = len(pages)
        mb = re.search(rb"/MediaBox\s*\[\s*([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s*\]", raw)
        if mb:
            width_pt = float(mb.group(3)) - float(mb.group(1))
            height_pt = float(mb.group(4)) - float(mb.group(2))
        try:
            res = subprocess.run(
                ["pdftotext", str(pdf_path), "-"],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            if res.returncode == 0:
                extracted_text = res.stdout
        except FileNotFoundError:
            extracted_text = ""

    return {
        "page_count": page_count,
        "width_pt": round(width_pt, 2),
        "height_pt": round(height_pt, 2),
        "text": extracted_text,
    }


def verify_mobile_pdf(
    pdf_path: Path,
    preview_png: Path,
    target_date: str,
    expected_title: str,
    dom_overflow_px: int = 0,
) -> dict[str, Any]:
    """執行完整交付前驗證：存在且 >0、恰 1 頁、直式 9:16、文字層無殘留舊日期或重複標題、PNG 視覺完整性。"""
    errors: list[str] = []

    if not pdf_path.exists() or pdf_path.stat().st_size <= 0:
        return {"passed": False, "errors": ["PDF 檔案不存在或大小為 0"]}

    mech = _inspect_pdf_mechanical(pdf_path)
    page_count = mech["page_count"]
    w = mech["width_pt"]
    h = mech["height_pt"]
    text = mech["text"]

    if page_count != 1:
        errors.append(f"頁數必須恰為 1 頁，實際為 {page_count} 頁")

    if w <= 0 or h <= 0:
        errors.append("無法讀取 PDF MediaBox 尺寸")
    else:
        ratio = w / h
        expected_ratio = 9.0 / 16.0
        if not (h > w and abs(ratio - expected_ratio) <= 0.02):
            errors.append(f"版面比例非直式 9:16（實際 {w}x{h} pt, ratio={ratio:.4f}）")

    if dom_overflow_px > 0:
        errors.append(f"HTML 版面垂直溢出 {dom_overflow_px}px")

    # 文字層檢查（當 pypdf 或 pdftotext 可擷取文字時執行）
    text_checked = False
    if text.strip():
        text_checked = True
        if text.count(expected_title) != 1:
            errors.append(f"主標題「{expected_title}」於文字層應出現 1 次，實際 {text.count(expected_title)} 次")
        if text.count(target_date) < 1:
            errors.append(f"文字層缺少今日日期標頭 {target_date}")
        other_dates = [d for d in set(re.findall(r"\b20\d{2}-\d{2}-\d{2}\b", text)) if d != target_date]
        if other_dates:
            errors.append(f"文字層偵測到非今日殘留日期：{', '.join(sorted(other_dates))}")

    # 轉圖目視尺寸檢查
    png_info: dict[str, Any] = {}
    if not preview_png.exists() or preview_png.stat().st_size <= 0:
        errors.append("缺少轉圖目視檢查 PNG")
    else:
        with Image.open(preview_png) as img:
            pw, ph = img.size
            png_info = {"width_px": pw, "height_px": ph}
            if not (ph > pw and abs((pw / ph) - (9.0 / 16.0)) <= 0.02):
                errors.append(f"預覽圖比例非直式 9:16（實際 {pw}x{ph}）")

    return {
        "passed": len(errors) == 0,
        "file_size_bytes": pdf_path.stat().st_size,
        "page_count": page_count,
        "dimensions_pt": f"{w}x{h}",
        "dom_overflow_px": dom_overflow_px,
        "text_layer_checked": text_checked,
        "preview_png": png_info,
        "errors": errors,
    }


def _extract_official_closes(market_facts: dict[str, Any]) -> dict[str, float]:
    """從 market_facts 萃取官方收盤價對照表（優先 MI_INDEX，其次備援欄位）。"""
    prices: dict[str, float] = {}

    mi_stocks = (market_facts.get("mi_index") or {}).get("stocks") or {}
    if isinstance(mi_stocks, dict):
        for code, info in mi_stocks.items():
            if isinstance(info, dict) and info.get("close") is not None:
                try:
                    px = float(info["close"])
                    if px > 0:
                        prices[str(code).strip()] = px
                except (TypeError, ValueError):
                    pass

    # 支援合成測試或簡化輸入
    for key in ("stocks", "mi_index_stocks", "official_ohlc", "official_closes", "stock_quotes"):
        alt = market_facts.get(key)
        if isinstance(alt, dict):
            for code, val in alt.items():
                c = str(code).strip()
                if c in prices:
                    continue
                raw_px = val.get("close") if isinstance(val, dict) else val
                try:
                    px = float(raw_px)
                    if px > 0:
                        prices[c] = px
                except (TypeError, ValueError):
                    pass
        elif isinstance(alt, list):
            for item in alt:
                if not isinstance(item, dict):
                    continue
                c = str(item.get("code") or item.get("stock_id") or "").strip()
                if not c or c in prices:
                    continue
                try:
                    px = float(item.get("close"))
                    if px > 0:
                        prices[c] = px
                except (TypeError, ValueError):
                    pass

    qs = market_facts.get("quant_screening") or {}
    if isinstance(qs, dict):
        for bucket in ("swing", "daytrade"):
            for item in qs.get(bucket) or []:
                if isinstance(item, dict) and item.get("code") and item.get("close") is not None:
                    c = str(item["code"]).strip()
                    if c not in prices:
                        try:
                            px = float(item["close"])
                            if px > 0:
                                prices[c] = px
                        except (TypeError, ValueError):
                            pass
    return prices


def _extract_mentioned_prices_for_code(markdown_report: str, code: str) -> list[float]:
    """從 Markdown 報告中擷取緊鄰特定股票代號之參考收盤報價。

    規則：
    1. 單行片段於遇到下一個不同 4 碼股票代號時截斷（避免跨代號污染），但保留日期（YYYY-MM-DD 等）。
    2. 優先擷取具明確參考價標籤（收盤價/最新價/參考價/股價/現價/昨收/close）之數值，
       但排除複合非收盤標籤（如停損參考價/停利參考價/目標參考價）。
    3. Markdown 表格列採用表頭感知解析（同時支援整數與小數價格），
       優先僅擷取收盤/參考價欄，否則跳過分數/停損/目標等非收盤欄位，並避免落入一般 `元` 備援掃描。
    4. 非表格且無明確參考價標籤時，備援檢查裸 `NT$` 或 `元` 數值，但排除非收盤交易價位前綴。
    """
    found: list[float] = []
    if not markdown_report:
        return found

    explicit_pat = re.compile(
        r"(?:收盤價?|最新價|參考價|股價|現價|昨收|close)\s*[:：約為\s]*(?:NT\$|\$)?\s*(\d+(?:\.\d+)?)",
        re.IGNORECASE,
    )
    explicit_compound_guard_pat = re.compile(
        r"(?:停損|止損|停利|目標|壓力|支撐|突破|跌破|區間|上限|門檻|成本|買進|賣出|進場|出場|站穩|回測|守住?|跌至)\s*$"
    )
    fallback_patterns = [
        re.compile(r"(?:NT\$)\s*(\d+(?:\.\d+)?)", re.IGNORECASE),
        re.compile(r"(\d+(?:\.\d+)?)\s*元"),
    ]
    non_close_prefix_pat = re.compile(
        r"(?:停損|止損|停利|目標|壓力|支撐|突破|跌破|區間|上限|門檻|成本|買進|賣出|進場|出場|站穩|回測|守住?|跌至|低於|高於|<=|>=|≤|≥|、|/|至|到|~|-)"
        r"\s*(?:參考)?(?:價|點|位|在|於|約|為|[:：])*\s*(?:NT\$|\$)?\s*$"
    )
    next_code_pat = re.compile(
        r"(?<!\d)(?<!NT\$)(?<!\$)([1-9]\d{3})(?!\d|\.\d|\s*(?:元|張|股|億|萬|點|%|年|[-/.]\d))"
    )
    price_label_before_num_pat = re.compile(
        r"(?:收盤價?|最新價|參考價|股價|現價|昨收|close|停損|止損|停利|目標|壓力|支撐|突破|跌破|站穩|回測|守住?|跌至|低於|高於|<=|>=|≤|≥)"
        r"\s*(?:參考)?(?:價|點|位|在|於|約|為|[:：])*\s*(?:NT\$|\$)?\s*$",
        re.IGNORECASE,
    )
    table_num_cell_pat = re.compile(r"^(?:NT\$|\$)?\s*(\d+(?:\.\d+)?)\s*元?$", re.IGNORECASE)
    table_close_cell_pat = re.compile(
        r"^(?:約\s*)?(?:NT\$|\$)?\s*(\d+(?:,\d{3})*(?:\.\d+)?)(?!\s*%)(?:\s*元)?"
        r"(?:\s*(?:[\(（][^\)\）]*[\)）]|[+-]\s*\d+(?:\.\d+)?\s*%))*\s*$",
        re.IGNORECASE,
    )
    table_divider_cell_pat = re.compile(r"^:?-{2,}:?$")
    code_header_pat = re.compile(r"(?:代號|代碼|code|symbol|ticker)", re.IGNORECASE)
    row_code_cell_pat = re.compile(r"^\s*[*`]*([1-9]\d{3})(?!\d|\.\d|[-/.]\d)\b")
    close_header_pat = re.compile(
        r"(?:收盤|最新價|參考價|股價|現價|昨收|價格|close|price)",
        re.IGNORECASE,
    )
    close_header_exclude_pat = re.compile(
        r"(?:停損|止損|停利|目標|壓力|支撐|進場|出場|買進|賣出|成本|上限|門檻|突破|跌破|"
        r"分數|評分|score|殖利率|本益比|淨值比|漲跌|報酬|成交|量|額|排名|rank|"
        r"stop|loss|target|entry|exit|support|resist|(?<![a-z])(?:sl|tp)(?![a-z]))",
        re.IGNORECASE,
    )
    non_price_header_pat = re.compile(
        r"(?:分數|評分|score|排名|rank|停損|止損|停利|目標|壓力|支撐|進場|出場|買進|賣出|成本|上限|門檻|突破|跌破|"
        r"本益比|殖利率|淨值比|漲跌|報酬|成交|量|額|%|"
        r"stop|loss|target|entry|exit|support|resist|(?<![a-z])(?:sl|tp)(?![a-z]))",
        re.IGNORECASE,
    )

    def _split_md_row(line: str) -> list[str]:
        s = line.strip().removeprefix("|").removesuffix("|")
        return [c.strip() for c in s.split("|")]

    def _is_divider_row(cells: list[str]) -> bool:
        non_empty = [c for c in cells if c]
        return len(non_empty) >= 2 and all(table_divider_cell_pat.match(c) for c in non_empty)

    lines = markdown_report.splitlines()

    for m in re.finditer(rf"(?<!\d){re.escape(code)}(?!\d)", markdown_report):
        # 取得包含該代號的完整行
        line_start = markdown_report.rfind("\n", 0, m.start()) + 1
        line_end = markdown_report.find("\n", m.end())
        if line_end < 0:
            line_end = len(markdown_report)
        full_line = markdown_report[line_start:line_end].rstrip("\r")

        # 擷取代號後方同一行最多 200 字元內的片段，並於下一個不同 4 碼代號前截斷
        snippet = markdown_report[m.end() : min(line_end, m.end() + 200)].rstrip("\r")
        for nc in next_code_pat.finditer(snippet):
            if nc.group(1) == code:
                continue
            before_nc = snippet[: nc.start()]
            if re.search(r"(?:NT\$|\$)\s*$", before_nc) or price_label_before_num_pat.search(before_nc):
                continue
            snippet = before_nc
            break

        # 收集同列明確參考價標籤（排除複合非收盤標籤如「停損參考價」）
        explicit_vals: list[float] = []
        for pm in explicit_pat.finditer(snippet):
            pre = snippet[max(0, pm.start() - 8) : pm.start()]
            if explicit_compound_guard_pat.search(pre):
                continue
            try:
                val = float(pm.group(1))
                if val > 0 and val not in explicit_vals:
                    explicit_vals.append(val)
            except ValueError:
                continue

        # 1. Markdown 表格列優先解析（防止備註欄之明確標籤遮蔽收盤價欄、並阻斷跨列備註污染）
        if "|" in full_line:
            row_cells = _split_md_row(full_line)
            if len(row_cells) >= 2:
                rel_offset = m.start() - line_start
                pipes_before = full_line[:rel_offset].count("|")
                code_col_idx = max(0, pipes_before - (1 if full_line.lstrip().startswith("|") else 0))

                # 向上尋找緊鄰之表格表頭列（跳過 |---|---| 分隔列）
                cur_line_idx = markdown_report.count("\n", 0, line_start)
                header_cells: list[str] | None = None
                k = cur_line_idx - 1
                top_pipe_idx: int | None = None
                while k >= 0 and "|" in lines[k]:
                    top_pipe_idx = k
                    cand_cells = _split_md_row(lines[k])
                    if _is_divider_row(cand_cells):
                        if k - 1 >= 0 and "|" in lines[k - 1]:
                            header_cells = _split_md_row(lines[k - 1])
                        break
                    k -= 1
                if header_cells is None and top_pipe_idx is not None and top_pipe_idx < cur_line_idx:
                    top_cells = _split_md_row(lines[top_pipe_idx])
                    if len(top_cells) == len(row_cells) and not any(
                        table_num_cell_pat.match(c.strip("*` ")) for c in top_cells if c
                    ):
                        header_cells = top_cells

                has_matching_header = bool(header_cells and len(header_cells) == len(row_cells))

                # 判斷此列是否屬於其他個股（例如在 2303 列的備註欄提及 2317），若是則跳過不歸屬
                is_other_stock_row = False
                if has_matching_header and header_cells is not None:
                    code_hdr_idxs = [idx for idx, h in enumerate(header_cells) if code_header_pat.search(h)]
                    if code_hdr_idxs and code_col_idx not in code_hdr_idxs:
                        for hdr_idx in code_hdr_idxs:
                            cm_other = re.search(r"(?<!\d)([1-9]\d{3})(?!\d|\.\d|[-/.]\d)", row_cells[hdr_idx])
                            if cm_other and cm_other.group(1) != code:
                                is_other_stock_row = True
                                break
                if not is_other_stock_row and code_col_idx > 0:
                    for earlier_idx in range(min(code_col_idx, len(row_cells))):
                        cm_earlier = row_code_cell_pat.match(row_cells[earlier_idx])
                        if cm_earlier and cm_earlier.group(1) != code:
                            is_other_stock_row = True
                            break
                if is_other_stock_row:
                    continue

                table_vals: list[float] = []
                structured_table_handled = False

                if has_matching_header and header_cells is not None:
                    close_cols = [
                        idx
                        for idx, h in enumerate(header_cells)
                        if idx != code_col_idx
                        and close_header_pat.search(h)
                        and not close_header_exclude_pat.search(h)
                    ]
                    if close_cols:
                        structured_table_handled = True
                        for idx in close_cols:
                            cell_clean = row_cells[idx].replace("*", "").replace("`", "").strip()
                            cm = table_close_cell_pat.match(cell_clean)
                            if cm:
                                try:
                                    val = float(cm.group(1).replace(",", ""))
                                    if val > 0 and val not in table_vals:
                                        table_vals.append(val)
                                except ValueError:
                                    continue
                    else:
                        # 無明確收盤表頭（例如未標註欄位名稱或僅含非收盤表頭）：跳過代碼欄與非價格表頭欄，取第一個數值欄
                        structured_table_handled = True
                        for idx in range(code_col_idx + 1, len(row_cells)):
                            if non_price_header_pat.search(header_cells[idx]):
                                continue
                            cell_clean = row_cells[idx].strip("*` ").strip()
                            cm = table_num_cell_pat.match(cell_clean)
                            if cm:
                                try:
                                    val = float(cm.group(1))
                                    if val > 0:
                                        table_vals.append(val)
                                        break
                                except ValueError:
                                    continue
                else:
                    # 無表頭表格列：跳過代碼欄，取第一個純數字/價格儲存格
                    for idx in range(code_col_idx + 1, len(row_cells)):
                        cell_clean = row_cells[idx].strip("*` ").strip()
                        cm = table_num_cell_pat.match(cell_clean)
                        if cm:
                            try:
                                val = float(cm.group(1))
                                if val > 0:
                                    table_vals.append(val)
                                    structured_table_handled = True
                                    break
                            except ValueError:
                                continue

                combined_table_vals = list(table_vals)
                for ev in explicit_vals:
                    if ev not in combined_table_vals:
                        combined_table_vals.append(ev)
                if combined_table_vals or structured_table_handled:
                    found.extend(combined_table_vals)
                    continue

        # 2. 非表格列優先採用明確參考價標籤
        if explicit_vals:
            found.extend(explicit_vals)
            continue

        # 3. 非表格且無明確參考價標籤時，執行備援擷取（排除非收盤關鍵字之 NT$/元）
        line_vals: list[float] = []
        for pat in fallback_patterns:
            for pm in pat.finditer(snippet):
                prefix = snippet[max(0, pm.start() - 16) : pm.start()]
                if non_close_prefix_pat.search(prefix):
                    continue
                try:
                    val = float(pm.group(1))
                    if val > 0 and val not in line_vals:
                        line_vals.append(val)
                except ValueError:
                    continue

        found.extend(line_vals)
    return found


def _extract_embedded_watchlist_json(markdown_report: str) -> dict[str, Any] | None:
    """從 Markdown 報告擷取內嵌觀察股 JSON 區塊（若存在）。"""
    import json

    for m in re.finditer(r"```json\s*(\{.*?\})\s*```", markdown_report or "", flags=re.DOTALL | re.IGNORECASE):
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict) and ("dedup_codes" in obj or "swing" in obj or "daytrade" in obj):
                return obj
        except json.JSONDecodeError:
            continue
    return None


def verify_watchlist_semantics(
    watchlist: dict[str, Any],
    market_facts: dict[str, Any],
    markdown_report: str,
    max_price: float = 300.0,
) -> dict[str, Any]:
    """驗證觀察股與報告語意完整性：官方價差 <= 2%、股價 <= 300、非處置/暫停當沖/金融/ETF、跨產物一致。"""
    from src.quant.screener import is_common_stock, is_financial_stock

    errors: list[str] = []
    warnings: list[str] = []
    price_checks: list[dict[str, Any]] = []

    wl = watchlist if isinstance(watchlist, dict) else {}

    def _extract_bucket(raw_items: Any) -> tuple[list[str], dict[str, list[float]]]:
        codes: list[str] = []
        item_closes: dict[str, list[float]] = {}
        if isinstance(raw_items, dict):
            raw_items = (
                raw_items.get("candidates")
                or raw_items.get("items")
                or raw_items.get("stocks")
                or raw_items.get("picks")
                or raw_items.get("codes")
                or []
            )
        for item in raw_items or []:
            if isinstance(item, dict):
                c = str(item.get("code") or item.get("stock_id") or "").strip()
                if not c:
                    continue
                codes.append(c)
                for px_key in ("close", "price", "official_close"):
                    raw_px = item.get(px_key)
                    if raw_px is not None and not isinstance(raw_px, bool):
                        try:
                            px = float(raw_px)
                            if px > 0:
                                item_closes.setdefault(c, []).append(px)
                                break
                        except (TypeError, ValueError):
                            pass
            else:
                c = str(item).strip()
                if c:
                    codes.append(c)
        return codes, item_closes

    swing, swing_closes = _extract_bucket(wl.get("swing"))
    daytrade, daytrade_closes = _extract_bucket(wl.get("daytrade"))
    broker, _ = _extract_bucket(wl.get("broker"))
    has_dedup_key = "dedup_codes" in wl
    dedup, _ = _extract_bucket(wl.get("dedup_codes"))

    wl_item_closes: dict[str, list[float]] = {}
    for src_map in (swing_closes, daytrade_closes):
        for c, vals in src_map.items():
            wl_item_closes.setdefault(c, []).extend(vals)

    # 彙整所有可用個股資訊對照表（MI_INDEX 優先，其次 stocks / mi_index_stocks / official_ohlc）
    stock_info_map: dict[str, dict[str, Any]] = {}
    mi_stocks = (market_facts.get("mi_index") or {}).get("stocks") or {}
    if isinstance(mi_stocks, dict):
        for c, info in mi_stocks.items():
            if isinstance(info, dict):
                stock_info_map[str(c).strip()] = info
    for key in ("stocks", "mi_index_stocks", "official_ohlc"):
        alt = market_facts.get(key)
        if isinstance(alt, dict):
            for c, info in alt.items():
                cs = str(c).strip()
                if cs not in stock_info_map and isinstance(info, dict):
                    stock_info_map[cs] = info
        elif isinstance(alt, list):
            for info in alt:
                if isinstance(info, dict):
                    cs = str(info.get("code") or info.get("stock_id") or "").strip()
                    if cs and cs not in stock_info_map:
                        stock_info_map[cs] = info

    def _industry_for(code: str) -> str:
        info = stock_info_map.get(code)
        if isinstance(info, dict):
            return str(info.get("industry_category") or "").strip()
        return ""

    # 1. 代號格式與普通股檢核
    buckets_to_check: list[tuple[str, list[str]]] = [
        ("swing", swing),
        ("daytrade", daytrade),
        ("broker", broker),
    ]
    if has_dedup_key:
        buckets_to_check.append(("dedup_codes", dedup))
    for bucket_name, codes in buckets_to_check:
        for c in codes:
            info = stock_info_map.get(c) or {}
            if info.get("is_common_stock") is False or not is_common_stock(c, _industry_for(c)):
                errors.append(f"非4碼普通股代號（排除ETF/TDR）：{bucket_name} 包含 {c}")

    # 2. dedup_codes 聯集與去重檢核（僅於 watchlist 明確提供 dedup_codes 時強制）
    if has_dedup_key:
        expected_union = set(swing) | set(daytrade) | set(broker)
        if len(dedup) != len(set(dedup)):
            errors.append("dedup_codes 含有重複代號")
        if set(dedup) != expected_union:
            errors.append(
                f"跨欄位不一致：dedup_codes={sorted(set(dedup))} 與 swing|daytrade|broker={sorted(expected_union)} 不符"
            )

    # 3. Markdown 內嵌 JSON 與 watchlist 跨產物一致性
    embedded = _extract_embedded_watchlist_json(markdown_report)
    if embedded is not None:
        compare_keys: list[tuple[str, list[str]]] = [("swing", swing), ("daytrade", daytrade)]
        if has_dedup_key:
            compare_keys.append(("dedup_codes", dedup))
        for key, actual_list in compare_keys:
            if key in embedded and isinstance(embedded[key], (list, dict)):
                emb_codes, _ = _extract_bucket(embedded[key])
                emb_set = set(emb_codes)
                if emb_set != set(actual_list):
                    errors.append(
                        f"跨產物不一致：Markdown 內嵌 JSON {key}={sorted(emb_set)} 與 watchlist.{key}={sorted(set(actual_list))} 不符"
                    )

    # 4. 金融股與 Swing/Daytrade 分離檢核
    active_picks = list(dict.fromkeys(swing + daytrade))
    for c in active_picks:
        info = stock_info_map.get(c) or {}
        if info.get("is_financial") is True or is_financial_stock(c, _industry_for(c)):
            errors.append(f"金融股違規：{c} 不得納入波段或當沖觀察清單")

    overlap = sorted(set(swing) & set(daytrade))
    if overlap:
        errors.append(f"Swing 與 Daytrade 名單重疊：{', '.join(overlap)}")

    # 5. 確認每檔 swing/daytrade 代號皆出現於 markdown_report
    for c in active_picks:
        if markdown_report and not re.search(rf"(?<!\d){re.escape(c)}(?!\d)", markdown_report):
            errors.append(f"跨產物不一致：觀察股 {c} 未出現於 Markdown 報告中")

    # 6. 處置股 (punish) 與暫停現股當沖 (TWTB4U) 檢核
    punish_codes: set[str] = set()
    raw_punish = market_facts.get("punish")
    if isinstance(raw_punish, dict):
        punish_codes.update(str(c).strip() for c in (raw_punish.get("active_codes") or []) if str(c).strip())
    elif isinstance(raw_punish, (list, set, tuple)):
        punish_codes.update(str(c).strip() for c in raw_punish if str(c).strip())
    punish_codes.update(str(c).strip() for c in (market_facts.get("punish_codes") or []) if str(c).strip())
    for c in active_picks:
        info = stock_info_map.get(c) or {}
        if c in punish_codes or bool(info.get("is_punish", False)):
            errors.append(f"處置股違規：{c} 為現行處置有價證券，禁止納入觀察清單")

    suspended_codes: set[str] = set()
    raw_twtb4u = market_facts.get("twtb4u")
    if isinstance(raw_twtb4u, dict):
        suspended_codes.update(str(c).strip() for c in (raw_twtb4u.get("suspended_codes") or []) if str(c).strip())
    elif isinstance(raw_twtb4u, (list, set, tuple)):
        suspended_codes.update(str(c).strip() for c in raw_twtb4u if str(c).strip())
    suspended_codes.update(
        str(c).strip() for c in (market_facts.get("daytrade_suspended_codes") or []) if str(c).strip()
    )
    for c in daytrade:
        info = stock_info_map.get(c) or {}
        if c in suspended_codes or bool(info.get("daytrade_suspended", False)):
            errors.append(f"當沖暫停違規：{c} 列於 TWTB4U 暫停現股當沖清單")

    # 7. 官方 MI_INDEX 收盤價上限 (<= max_price) 與 >2% 價格幻覺檢核
    official_prices = _extract_official_closes(market_facts)
    for c in active_picks:
        official_px = official_prices.get(c)
        if official_px is None:
            warnings.append(f"查無 {c} 官方 MI_INDEX 收盤價，跳過精確價差比對")
            continue

        if official_px > max_price:
            errors.append(f"價格上限違規：{c} 官方收盤價 {official_px:.2f} > {max_price:.2f}")

        mentioned = _extract_mentioned_prices_for_code(markdown_report, c)
        all_reported_prices = list(mentioned)
        for item_px in wl_item_closes.get(c, []):
            if item_px not in all_reported_prices:
                all_reported_prices.append(item_px)

        max_err_pct = 0.0
        for p in all_reported_prices:
            err_pct = abs(p - official_px) / official_px
            if err_pct > max_err_pct:
                max_err_pct = err_pct
            if err_pct > 0.02:
                errors.append(
                    f"價格幻覺/偏差超過2%：{c} 報告價 {p:.2f} vs 官方收盤 {official_px:.2f} (誤差 {err_pct * 100:.2f}%)"
                )

        price_checks.append(
            {
                "code": c,
                "official_close": round(official_px, 2),
                "mentioned_prices": mentioned,
                "max_error_pct": round(max_err_pct * 100.0, 2),
                "within_price_cap": official_px <= max_price,
            }
        )

    return {
        "passed": len(errors) == 0,
        "checked_codes": active_picks,
        "price_checks": price_checks,
        "errors": errors,
        "warnings": warnings,
    }
