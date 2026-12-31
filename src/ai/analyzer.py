"""呼叫 Gemini API 依據原始盤前規範產出完整 Markdown、手機版 9:16 結構化卡片與觀察股 JSON。"""

from __future__ import annotations

import json
import re
import ssl
import time
import urllib.error
import urllib.request
from typing import Any

from src.config import DISCLAIMER_TEXT, PROMPT_PATH, Settings, V6_RISK_GUARDRAILS


def _extract_json_block(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("模型回傳空白文字")

    candidates: list[str] = []

    fence_match = re.match(
        r"^```(?:json)?\s*\n?(.*)\n?\s*```$",
        cleaned,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if fence_match:
        candidates.append(fence_match.group(1).strip())

    # 直接嘗試原文，避免 responseMimeType=application/json 時誤抓 markdown_report 內嵌的 ```json 區塊
    candidates.append(cleaned)

    m = re.search(r"```json\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if m:
        candidates.append(m.group(1).strip())

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        candidates.append(cleaned[start : end + 1].strip())

    last_err: Exception | None = None
    seen: set[str] = set()
    for cand in candidates:
        if not cand or cand in seen:
            continue
        seen.add(cand)
        # 修正模型於 Markdown 字串內未雙重跳脫的單斜線（例如 \$、\_、\(）
        sanitized = re.sub(r'\\(?!["\\/bfnrtu])', r"\\\\", cand)
        attempts = (cand,) if sanitized == cand else (cand, sanitized)
        for attempt_str in attempts:
            try:
                parsed = json.loads(attempt_str, strict=False)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError as exc:
                last_err = exc
                if "Extra data" in str(exc):
                    try:
                        decoder = json.JSONDecoder(strict=False)
                        obj, _ = decoder.raw_decode(attempt_str.lstrip())
                        if isinstance(obj, dict):
                            return obj
                    except json.JSONDecodeError:
                        pass

    if last_err is not None:
        raise last_err
    raise ValueError("無法從模型回應解析出合法 JSON 物件")


def _compact_market_facts_for_prompt(facts: dict[str, Any]) -> dict[str, Any]:
    """精簡傳入 Gemini Prompt 的市場事實：移除全市場 stocks/by_code 龐大字典，保留摘要欄位與候選觀察股明細。"""
    if not isinstance(facts, dict):
        return {}

    focus_codes: set[str] = {"2330"}
    qs = facts.get("quant_screening")
    if isinstance(qs, dict):
        for bucket in ("swing", "daytrade"):
            for item in qs.get(bucket) or []:
                if isinstance(item, dict) and item.get("code"):
                    focus_codes.add(str(item["code"]).strip())

    t86 = facts.get("twse_t86_latest")
    if isinstance(t86, dict):
        for bucket in ("top_buy_10", "top_sell_10"):
            for item in t86.get(bucket) or []:
                if isinstance(item, dict) and item.get("code"):
                    focus_codes.add(str(item["code"]).strip())

    compact: dict[str, Any] = {}
    bulky_keys = {
        "mi_index": ("stocks", "watchlist_stocks"),
        "twse_t86_latest": ("by_code", "watchlist_by_code"),
        "mi_margn": ("by_code", "watchlist_by_code"),
        "bwibbu": ("by_code", "watchlist_by_code"),
        "twtb4u": ("by_code", "watchlist_by_code"),
    }

    for k, v in facts.items():
        if k == "quant_screening":
            # 已於頂層 locked_deterministic_candidates 獨立提供，避免重複序列化
            continue
        if k in bulky_keys and isinstance(v, dict):
            raw_map_key, compact_map_key = bulky_keys[k]
            section = {sk: sv for sk, sv in v.items() if sk != raw_map_key}
            raw_map = v.get(raw_map_key)
            if isinstance(raw_map, dict):
                section[f"{raw_map_key}_total_count"] = len(raw_map)
                focused = {c: raw_map[c] for c in sorted(focus_codes) if c in raw_map}
                if focused:
                    section[compact_map_key] = focused
            compact[k] = section
        else:
            compact[k] = v

    return compact


def build_prompt_payload(
    target_date: str,
    facts: dict[str, Any],
    prev_review: dict[str, Any],
    sheets: dict[str, Any],
    validation_feedback: list[str] | None = None,
) -> str:
    base_prompt = PROMPT_PATH.read_text(encoding="utf-8")
    context = {
        "target_date_taipei": target_date,
        "v6_non_overridable_guardrails": V6_RISK_GUARDRAILS,
        "previous_postmarket_review": {
            "found": prev_review.get("found"),
            "review_date": prev_review.get("review_date"),
            "notice": prev_review.get("notice"),
            "content_excerpt": (prev_review.get("content") or "")[:6000],
        },
        "shared_google_sheet": sheets,
        "locked_deterministic_candidates": facts.get("quant_screening"),
        "collected_market_facts": _compact_market_facts_for_prompt(facts),
    }

    output_contract = f"""
【自動化系統輸出格式要求】
請嚴格遵守上方完整盤前規範，並回傳**單一合法 JSON 物件**（以 ```json ... ``` 包裹），包含下列欄位：
【硬性事實鎖定與反幻覺規範（系統將以 verify_watchlist_semantics 自動驗收，違規即中止交付）】
1. 若 `locked_deterministic_candidates` 含有候選股，`watchlist.swing` 與 `watchlist.daytrade` 必須嚴格取自該確定性量化候選清單，並直接引用官方 `MI_INDEX` T-1 收盤價（任何報告價與官方收盤價誤差超過 2%、或官方收盤價 > 300 元、或納入處置股/金融股/ETF/暫停當沖股皆會被系統退件）。
2. `daytrade` 候選股僅供「高流動性觀察名單／模擬追蹤（watchlist_only / paper-trade）」，必須誠實揭露實證 Locked OOS 淨年化報酬為 -81.17%（受 0.15% 當沖證交稅、手續費與滑價影響），禁止包裝為自動當沖獲利策略。
3. `watchlist.dedup_codes` 必須精確等於 `swing + daytrade + broker` 之去重聯集，且與 `markdown_report` 文末內嵌 JSON 完全一致。
4. `watchlist.swing` 與 `watchlist.daytrade` 名單必須**嚴格互斥**（不得有任何重疊代號）；若量化候選清單中的 `daytrade` 標的為空或不敷使用，`daytrade` 應保留空陣列 `[]` 或僅列未出現在 `swing` 之獨立標的，嚴禁將 `swing` 股票複製到 `daytrade`。

{{
  "markdown_report": "完整繁體中文 Markdown 報告（對應 台股盤前簡報_{target_date}.md，文末須含盤前可評分預測欄位、標準觀察股 JSON 與「{DISCLAIMER_TEXT}」）",
  "mobile_card": {{
    "date": "{target_date}",
    "title": "台股盤前簡報",
    "bias_label": "例如：開高震盪 / 偏多整理 / 偏空防禦（不可使用必漲或買進指令）",
    "bias_tone": "bull | bear | neutral",
    "market_regime": "正常 | 恐慌 | 修復候選 | 資料不足",
    "regime_note": "18字以內簡短說明",
    "three_catalysts": [
      {{"tag": "催化1", "text": "28字以內（明確區分三大催化劑，不與五則新聞混淆）"}},
      {{"tag": "催化2", "text": "28字以內"}},
      {{"tag": "催化3", "text": "28字以內"}}
    ],
    "key_signals": [
      {{"label": "臺指夜盤", "value": "數值/漲跌或無法確認", "tone": "up|down|flat"}},
      {{"label": "費半/SOX", "value": "數值/漲跌或無法確認", "tone": "up|down|flat"}},
      {{"label": "台積電ADR", "value": "數值/漲跌或無法確認", "tone": "up|down|flat"}},
      {{"label": "美債/台幣", "value": "數值或無法確認", "tone": "up|down|flat"}}
    ],
    "strategy_summary": "45字以內，納入 v6 風控重點（若無有效模型預測目標須明示整張AI當沖等待有效模型預測目標）",
    "swing_5": [
      {{"code": "4碼代號", "name": "名稱", "note": "16字以內核心催化/關卡"}}
    ],
    "daytrade_5": [
      {{"code": "4碼代號", "name": "名稱", "dir": "偏多|偏空|雙向觀察", "note": "16字以內開盤觀察重點（僅供觀察）"}}
    ],
    "primary_risk": "35字以內今日首要風險",
    "prev_review_adoption": [
      "28字以內：前次盤後檢討／策略採納重點1",
      "28字以內：前次盤後檢討／策略採納重點2"
    ],
    "sources_note": "TWSE / TAIFEX / Yahoo Finance / FinMind / 公開新聞；{DISCLAIMER_TEXT}"
  }},
  "watchlist": {{
    "date": "{target_date}",
    "swing": ["最多5檔4碼普通股代號"],
    "daytrade": ["最多3檔4碼普通股代號（僅供觀察名單，嚴禁與 swing 重疊）"],
    "broker": ["可核實之玩股網主力4碼普通股代號，無法確認則空陣列"],
    "dedup_codes": ["去重後最多20檔4碼普通股"]
  }},
  "telegram_summary": "給 Telegram 推播的精簡重點摘要（600字以內，含今日日期、市場狀態、三大催化劑、關注名單與免責聲明）",
  "ai_discussion_reply": null
}}
註：若「AI討論」中有尚未獲答且與今日策略相關之 Claude 問題，才填入 ai_discussion_reply: {{"reply_to_id": "...", "content": "...", "status": "已回覆 或 待Claude回覆"}}；否則設為 null。
"""
    feedback_section = ""
    if validation_feedback:
        bullets = "\n".join(f"- {err}" for err in validation_feedback)
        feedback_section = (
            "\n\n【前次產出驗收失敗修正指令（務必全數修正，否則系統將再次退件）】\n"
            f"{bullets}\n"
            "請逐項修正上述錯誤，並確保 `watchlist`、`markdown_report` 文末內嵌 JSON 與 `mobile_card` 完全一致且嚴格遵守所有硬性護欄。\n"
        )

    return (
        f"{base_prompt}\n\n"
        f"=== 今日 ({target_date}) 系統蒐集之已確認事實與背景資料 (JSON) ===\n"
        f"{json.dumps(context, ensure_ascii=False, indent=2)}\n\n"
        f"{output_contract}"
        f"{feedback_section}"
    )


GEMINI_HTTP_TIMEOUT_SECONDS = 120


def _call_gemini_once(
    api_key: str,
    model_name: str,
    prompt_text: str,
    use_grounding: bool,
) -> dict[str, Any]:
    endpoint = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model_name}:generateContent?key={api_key}"
    )
    gen_cfg: dict[str, Any] = {
        "temperature": 0.2,
        "maxOutputTokens": 65536,
    }
    if not use_grounding:
        gen_cfg["responseMimeType"] = "application/json"

    body: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": prompt_text}]}],
        "generationConfig": gen_cfg,
    }
    if use_grounding:
        body["tools"] = [{"google_search": {}}]

    req = urllib.request.Request(
        endpoint,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=GEMINI_HTTP_TIMEOUT_SECONDS, context=ctx) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _parse_gemini_response(payload: dict[str, Any], label: str) -> dict[str, Any]:
    candidates = payload.get("candidates") or []
    if not candidates:
        raise ValueError(
            f"Gemini API 無回傳候選內容：{json.dumps(payload, ensure_ascii=False)[:400]}"
        )

    candidate = candidates[0] if isinstance(candidates[0], dict) else {}
    finish_reason = candidate.get("finishReason", "UNKNOWN")
    usage = payload.get("usageMetadata") or {}
    usage_note = ""
    if isinstance(usage, dict) and usage:
        cand_tokens = usage.get("candidatesTokenCount")
        thought_tokens = usage.get("thoughtsTokenCount")
        usage_note = f" (candidatesTokens={cand_tokens}, thoughtsTokens={thought_tokens})"
    print(f"  ℹ️ [{label}] finishReason={finish_reason}{usage_note}")

    parts = (candidate.get("content") or {}).get("parts") or []
    text_parts = [
        part.get("text", "")
        for part in parts
        if isinstance(part, dict)
        and part.get("thought") is not True
        and isinstance(part.get("text"), str)
    ]
    full_text = "\n".join(text_parts).strip()
    if not full_text:
        raise ValueError(
            f"模型回傳空白內容（排除思考段落後為空，finishReason={finish_reason}, parts={len(parts)}）"
        )

    result = _extract_json_block(full_text)
    if not result.get("markdown_report") or not isinstance(result.get("mobile_card"), dict):
        raise ValueError(
            f"JSON 缺少必要欄位 markdown_report 或 mobile_card（keys={list(result.keys())}, finishReason={finish_reason}）"
        )
    return result


def generate_premarket_analysis(
    settings: Settings,
    target_date: str,
    facts: dict[str, Any],
    prev_review: dict[str, Any],
    sheets: dict[str, Any],
    validation_feedback: list[str] | None = None,
) -> dict[str, Any]:
    """透過 Gemini REST API 執行盤前深度分析，支援多模型自動備援與搜尋配額降級。"""
    if not settings.gemini_api_key:
        raise RuntimeError("缺少 GEMINI_API_KEY，無法呼叫 Gemini API（若僅做本地測試請加 --sample）")

    prompt_text = build_prompt_payload(
        target_date,
        facts,
        prev_review,
        sheets,
        validation_feedback=validation_feedback,
    )
    models = settings.gemini_models or (settings.gemini_model,)
    grounding_modes = [True, False] if settings.gemini_use_search_grounding else [False]

    errors_log: list[str] = []
    result: dict[str, Any] | None = None
    used_model = ""

    for model_name in models:
        skip_model = False
        for use_grounding in grounding_modes:
            mode_label = "with_search" if use_grounding else "no_search"
            for attempt in (1, 2):
                try:
                    print(f"  -> 呼叫 Gemini 模型：{model_name} ({mode_label}, 第 {attempt} 次嘗試)...")
                    payload = _call_gemini_once(
                        settings.gemini_api_key, model_name, prompt_text, use_grounding
                    )
                    result = _parse_gemini_response(payload, f"{model_name}/{mode_label}")
                    used_model = f"{model_name} ({mode_label})"
                    break
                except urllib.error.HTTPError as exc:
                    err_body = exc.read().decode("utf-8", errors="replace")
                    msg = f"[{model_name}/{mode_label} #{attempt}] HTTP {exc.code}: {err_body[:1200]}"
                    print(f"  ⚠️ {msg}")
                    errors_log.append(msg)
                    if exc.code == 404:
                        # 模型不存在，直接跳下一個模型
                        skip_model = True
                        break
                    if exc.code in (429, 503) and attempt == 1:
                        # 短暫等待後重試一次；若仍限流則切換模式或下一組備援模型
                        time.sleep(8)
                        continue
                    break
                except (ValueError, json.JSONDecodeError) as exc:
                    if attempt == 1:
                        msg = f"[{model_name}/{mode_label} #{attempt}] 回應解析失敗，重試同一模型：{exc}"
                        print(f"  ⚠️ {msg}")
                        errors_log.append(msg)
                        continue
                    msg = f"[{model_name}/{mode_label} #{attempt}] 回應解析失敗，切換下一個備援模型重試：{exc}"
                    print(f"  ⚠️ {msg}")
                    errors_log.append(msg)
                    break
                except Exception as exc:
                    msg = f"[{model_name}/{mode_label} #{attempt}] {exc}"
                    print(f"  ⚠️ {msg}")
                    errors_log.append(msg)
                    break
            if result is not None or skip_model:
                break
        if result is not None:
            break

    if result is None:
        raise RuntimeError(
            "所有 Gemini 模型均呼叫或解析失敗：\n" + "\n---\n".join(errors_log)
        )

    print(f"  ✅ Gemini 回應並解析成功，使用模型：{used_model}")

    # 確保免責聲明存在
    md = str(result.get("markdown_report", "")).strip()
    if DISCLAIMER_TEXT not in md:
        md = f"{md}\n\n---\n> {DISCLAIMER_TEXT}\n"
        result["markdown_report"] = md
    return result


def build_verification_sample(
    target_date: str,
    facts: dict[str, Any],
    prev_review: dict[str, Any],
    sheets: dict[str, Any],
) -> dict[str, Any]:
    """本地架構驗證專用範本（不偽造即時行情，所有未抓取數據誠實標註無法確認）。"""
    prev_notice = prev_review.get("notice") or f"已載入 {prev_review.get('review_date')} 盤後檢討"
    md = f"""# 台股盤前簡報（{target_date}）

> **模式說明**：本檔案為 `--sample` 系統驗證模式產出，供確認 Markdown 結構、單頁直式 9:16 手機版 PDF 排版與機械檢查流程使用；正式每日排程將由 Gemini API 結合即時跨市場資料生成。

## 1. 前一交易日檢討回饋
- 狀態：{prev_notice}（截至 {facts.get('collected_at_taipei')}）
- 三層描述口徑：指數方向＋市場廣度＋主導類股（待連線官方收盤資料填入）。

## 2. Claude 策略回饋與採納（v6 風控基準）
- 共用試算表狀態：{sheets.get('status', '無法確認')}（ID: `{sheets.get('sheet_id')}`）
- 嚴守 v6 風控：10 萬起始模擬帳本、一般交易雙邊 30 萬、整張 AI 當沖等待有效模型預測目標、零股 12:00–13:00 進場（停損 3%／停利 6%／風險 0.7%／最多 3 檔／最多 3 交易日）、日內虧損 1.5% 與連續 2 筆停損停買。

## 3. 五則重要新聞（編號 1 至 5）
1. 【系統驗證占位】正式排程將自動填入具直接連結與發布時間之 5 則盤前新聞。
2. 【系統驗證占位】每則皆附正負面傳導路徑與開盤可驗證條件。
3. 【系統驗證占位】嚴格區分「已確認事實」與「分析判斷」。
4. 【系統驗證占位】禁止以搜尋結果頁取代原始來源連結。
5. 【系統驗證占位】避免同一催化事件重複加權。

## 4. 紅隊反向檢核摘要
- 已確認所有未取得報價皆標註「無法確認」，不推論未證實供應鏈，不提前假設盤中成交。

## 5. 盤前可評分預測欄位與當日盤前觀察股清單
```json
{{
  "date": "{target_date}",
  "swing": [],
  "daytrade": [],
  "broker": [],
  "dedup_codes": []
}}
```

---
{DISCLAIMER_TEXT}
"""
    return {
        "markdown_report": md,
        "mobile_card": {
            "date": target_date,
            "title": "台股盤前簡報",
            "bias_label": "資料不足／系統驗證模式",
            "bias_tone": "neutral",
            "market_regime": "資料不足",
            "regime_note": "正式排程將接入即時跨市場報價",
            "three_catalysts": [
                {"tag": "催化1", "text": "美股科技與費半收盤對電子權值開盤傳導（待即時抓取）"},
                {"tag": "催化2", "text": "臺指夜盤與台積電 ADR 溢折價開盤驗證（待即時抓取）"},
                {"tag": "催化3", "text": "前日三大法人籌碼延續性與 5/20 日均量比較"},
            ],
            "key_signals": [
                {"label": "臺指夜盤", "value": "無法確認", "tone": "flat"},
                {"label": "費半 SOX", "value": "無法確認", "tone": "flat"},
                {"label": "台積電ADR", "value": "無法確認", "tone": "flat"},
                {"label": "USD/TWD", "value": "無法確認", "tone": "flat"},
            ],
            "strategy_summary": "嚴守 v6 風控：整張AI當沖等待有效模型預測目標；零股 12:00-13:00 控管 3%/6% 與單筆 0.7% 風險。",
            "swing_5": [
                {"code": "----", "name": "待正式排程填入1", "note": "波段關注股（30萬研究規模）"},
                {"code": "----", "name": "待正式排程填入2", "note": "附夜盤相符點與開盤驗證"},
                {"code": "----", "name": "待正式排程填入3", "note": "區分觸及/突破/站穩/失效"},
                {"code": "----", "name": "待正式排程填入4", "note": "嚴格排除未確認資料"},
                {"code": "----", "name": "待正式排程填入5", "note": "標明最新價與截至時點"},
            ],
            "daytrade_5": [
                {"code": "----", "name": "待正式排程填入1", "dir": "待確認", "note": "開盤10-15分量價與VWAP"},
                {"code": "----", "name": "待正式排程填入2", "dir": "待確認", "note": "優先股價<=300元高流動股"},
                {"code": "----", "name": "待正式排程填入3", "dir": "待確認", "note": "排除處置與注意交易股"},
                {"code": "----", "name": "待正式排程填入4", "dir": "待確認", "note": "明列不追價與停損失效條件"},
                {"code": "----", "name": "待正式排程填入5", "dir": "待確認", "note": "開盤區間突破後再行驗證"},
            ],
            "primary_risk": "系統驗證樣本：若美股與夜盤訊號背離或開盤量能低於 5 日均量，須防假突破與震盪拉回。",
            "prev_review_adoption": [
                "採三層大盤描述口徑（指數方向＋市場廣度＋主導類股）",
                "未確認之玩股網主力欄位一律標註無法確認、不納入統計",
            ],
            "sources_note": f"TWSE / TAIFEX / Yahoo Finance（驗證模式）；{DISCLAIMER_TEXT}",
        },
        "watchlist": {
            "date": target_date,
            "swing": [],
            "daytrade": [],
            "broker": [],
            "dedup_codes": [],
        },
        "telegram_summary": (
            f"📊 台股盤前簡報（{target_date}）\n"
            f"狀態：系統驗證模式（正式排程將於每日 08:00 TST 執行）\n"
            f"策略：嚴守 v6 風控，整張AI當沖等待有效模型預測目標。\n"
            f"⚠️ {DISCLAIMER_TEXT}"
        ),
        "ai_discussion_reply": None,
    }
