"""Google 試算表「台股模擬交易共用表單」讀取與 AI討論安全追加客戶端。

嚴格遵守保護規則：
- 僅讀取「策略參數」、「分析報告」、「AI討論」工作表。
- 絕不修改「交易紀錄」、「決策紀錄」、「策略參數」、「分析報告」與任何 PL_ 工作表。
- 追加「AI討論」前先比對既有紀錄，避免重複張貼，且絕不覆寫原列與表頭。
"""

from __future__ import annotations

import json
from typing import Any

from src.config import PROTECTED_SHEETS, Settings, taipei_now

TARGET_READ_SHEETS = ("策略參數", "分析報告", "AI討論")
AI_DISCUSSION_SHEET = "AI討論"


def _build_sheets_service(service_account_json: str, readonly: bool = True):
    from google.oauth2.service_account import Credentials
    from googleapiclient.discovery import build

    scopes = (
        ["https://www.googleapis.com/auth/spreadsheets.readonly"]
        if readonly
        else ["https://www.googleapis.com/auth/spreadsheets"]
    )
    info = json.loads(service_account_json)
    creds = Credentials.from_service_account_info(info, scopes=scopes)
    return build("sheets", "v4", credentials=creds, cache_discovery=False)


def read_shared_strategy_sheets(settings: Settings) -> dict[str, Any]:
    """讀取共用試算表中的策略參數、分析報告與 AI討論。"""
    result: dict[str, Any] = {
        "sheet_id": settings.google_sheet_id,
        "sheet_url": f"https://docs.google.com/spreadsheets/d/{settings.google_sheet_id}/edit",
        "fetched_at_taipei": taipei_now().strftime("%Y-%m-%d %H:%M:%S Asia/Taipei"),
        "status": "無法確認",
        "sheets": {},
    }
    if not settings.google_service_account_json:
        result["note"] = (
            "未設定 GOOGLE_SERVICE_ACCOUNT_JSON，無法直接讀取私人 Google 試算表；"
            "簡報須明確標註共用表單無法存取，且嚴守 v6 預設風控基準。"
        )
        return result

    try:
        service = _build_sheets_service(settings.google_service_account_json, readonly=True)
        for sheet_name in TARGET_READ_SHEETS:
            try:
                resp = (
                    service.spreadsheets()
                    .values()
                    .get(spreadsheetId=settings.google_sheet_id, range=f"'{sheet_name}'!A1:Z200")
                    .execute()
                )
                values = resp.get("values", [])
                headers = values[0] if values else []
                rows = values[1:] if len(values) > 1 else []
                result["sheets"][sheet_name] = {
                    "headers": headers,
                    "row_count": len(rows),
                    "recent_rows": rows[-30:],
                }
            except Exception as sheet_exc:
                result["sheets"][sheet_name] = {
                    "error": f"無法讀取工作表 {sheet_name}: {sheet_exc}",
                }
        result["status"] = "已讀取"
    except Exception as exc:
        result["note"] = f"讀取 Google 試算表失敗：{exc}"
    return result


def append_ai_discussion_row(
    settings: Settings,
    reply_payload: dict[str, str] | None,
) -> dict[str, Any]:
    """在確認不重複且明確啟用的前提下，安全追加新列至「AI討論」工作表。"""
    if not reply_payload:
        return {"appended": False, "reason": "無需追加回覆"}
    if not settings.enable_ai_discussion_append:
        return {"appended": False, "reason": "ENABLE_AI_DISCUSSION_APPEND 未開啟（僅於報告摘要輸出）"}
    if not settings.google_service_account_json:
        return {"appended": False, "reason": "未設定 GOOGLE_SERVICE_ACCOUNT_JSON"}
    if AI_DISCUSSION_SHEET in PROTECTED_SHEETS:
        raise RuntimeError("保護檢查失敗：嘗試寫入受保護工作表")

    try:
        service = _build_sheets_service(settings.google_service_account_json, readonly=False)
        existing = (
            service.spreadsheets()
            .values()
            .get(spreadsheetId=settings.google_sheet_id, range=f"'{AI_DISCUSSION_SHEET}'!A1:Z300")
            .execute()
        ).get("values", [])
        headers = existing[0] if existing else ["時間", "發言者", "回覆對象ID", "內容", "狀態"]
        existing_rows = existing[1:] if len(existing) > 1 else []

        reply_to_id = str(reply_payload.get("reply_to_id", "")).strip()
        content = str(reply_payload.get("content", "")).strip()
        status = str(reply_payload.get("status", "待Claude回覆")).strip()
        if not content:
            return {"appended": False, "reason": "回覆內容為空"}

        # 防重複檢查：同一天相同回覆對象或相同前 40 字不重複寫入
        today_str = taipei_now().strftime("%Y-%m-%d")
        snippet = content[:40]
        for row in existing_rows[-30:]:
            joined = " | ".join(str(c) for c in row)
            if today_str in joined and (
                (reply_to_id and reply_to_id in joined and "Gemini" in joined)
                or snippet in joined
            ):
                return {"appended": False, "reason": "偵測到今日已存在相同回覆，略過重複寫入"}

        ts = taipei_now().strftime("%Y-%m-%d %H:%M Asia/Taipei")
        # 依實際表頭欄位動態映射，不改動既有表頭
        new_row: list[str] = []
        for h in headers:
            h_clean = str(h).strip()
            if any(k in h_clean for k in ("時間", "日期", "Time", "Date")):
                new_row.append(ts)
            elif any(k in h_clean for k in ("發言", "作者", "Speaker", "Agent")):
                new_row.append("Gemini")
            elif any(k in h_clean for k in ("回覆", "對象", "Reply", "Ref")):
                new_row.append(reply_to_id or "-")
            elif any(k in h_clean for k in ("狀態", "Status")):
                new_row.append(status)
            elif any(k in h_clean for k in ("內容", "訊息", "主題", "討論", "Content", "Message")):
                new_row.append(content)
            else:
                new_row.append("")

        service.spreadsheets().values().append(
            spreadsheetId=settings.google_sheet_id,
            range=f"'{AI_DISCUSSION_SHEET}'!A1",
            valueInputOption="USER_ENTERED",
            insertDataOption="INSERT_ROWS",
            body={"values": [new_row]},
        ).execute()
        return {"appended": True, "timestamp": ts, "reply_to_id": reply_to_id, "status": status}
    except Exception as exc:
        return {"appended": False, "reason": f"寫入失敗：{exc}"}
