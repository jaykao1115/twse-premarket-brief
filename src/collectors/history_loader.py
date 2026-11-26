"""回溯最近一個實際開盤日的「台股盤後檢討」Markdown 報告。"""

from __future__ import annotations

import ssl
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from src.config import PROJECT_ROOT, Settings


def load_previous_postmarket_review(settings: Settings, target_date: str) -> dict[str, Any]:
    """依序嘗試：本地鄰近專案 -> GitHub Raw URL -> 回報無法取得。"""
    target_dt = datetime.strptime(target_date, "%Y-%m-%d")

    # 往回搜尋最多 10 個日曆日，找到最近一個實際開盤日的盤後檢討
    sibling_reports = PROJECT_ROOT.parent / "twse-postmarket-brief" / "reports"
    for offset in range(1, 11):
        cand_date = (target_dt - timedelta(days=offset)).strftime("%Y-%m-%d")
        filename = f"台股盤後檢討_{cand_date}.md"

        # 1. 本地同機鄰近專案目錄
        local_path = sibling_reports / cand_date / filename
        if local_path.exists() and local_path.stat().st_size > 0:
            return {
                "found": True,
                "review_date": cand_date,
                "source": f"local:{local_path}",
                "content": local_path.read_text(encoding="utf-8"),
            }

        # 2. GitHub Raw Archive URL（跨 Repo 排程連動）
        if settings.postmarket_archive_base_url:
            url = f"{settings.postmarket_archive_base_url}/{cand_date}/{urllib.request.quote(filename)}"
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "twse-premarket-brief/1.0"})
                ctx = ssl.create_default_context()
                with urllib.request.urlopen(req, timeout=12, context=ctx) as resp:
                    if resp.status == 200:
                        text = resp.read().decode("utf-8", errors="replace")
                        if text.strip():
                            return {
                                "found": True,
                                "review_date": cand_date,
                                "source": url,
                                "content": text,
                            }
            except Exception:
                continue

    return {
        "found": False,
        "review_date": None,
        "source": None,
        "content": "",
        "notice": "前一交易日盤後檢討資料無法取得",
    }
