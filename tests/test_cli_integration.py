"""Offline integration tests for analyzer prompt injection and main CLI pipeline."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from src import main as main_mod
from src.ai.analyzer import build_prompt_payload


def _write_minimal_9x16_pdf(path: Path) -> None:
    """Create a valid 1-page 9:16 (450x800 pt) minimal PDF for offline verification."""
    pdf_bytes = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 450 800] >> endobj\n"
        b"xref\n0 4\n0000000000 65535 f \n0000000009 00000 n \n0000000058 00000 n \n0000000115 00000 n \n"
        b"trailer << /Size 4 /Root 1 0 R >>\nstartxref\n184\n%%EOF\n"
    )
    path.write_bytes(pdf_bytes)


def test_build_prompt_payload_injects_locked_candidates_and_honest_daytrade_rules():
    facts = {
        "target_date": "2026-11-27",
        "quant_screening": {
            "swing_strategy_id": "sw_sector_flow_20d_k5",
            "swing": [{"code": "2317", "name": "鴻海", "close": 200.0}],
            "daytrade_deploy_recommendation": "watchlist_only_no_auto_trade",
            "daytrade": [],
        },
    }
    prompt = build_prompt_payload("2026-11-27", facts, {"found": False}, {"status": "ok"})
    assert "locked_deterministic_candidates" in prompt
    assert "sw_sector_flow_20d_k5" in prompt
    assert "verify_watchlist_semantics" in prompt
    assert "-81.17%" in prompt


def test_cli_sample_dry_run_end_to_end_offline(tmp_path: Path):
    reports_dir = tmp_path / "reports"
    scratch_dir = tmp_path / ".tmp"

    def fake_render(card: dict, output_pdf: Path, preview_png: Path) -> dict:
        output_pdf.parent.mkdir(parents=True, exist_ok=True)
        _write_minimal_9x16_pdf(output_pdf)
        img = Image.new("RGB", (450, 800), color=(20, 24, 38))
        img.save(preview_png)
        return {
            "pdf_path": str(output_pdf),
            "preview_png_path": str(preview_png),
            "compact_level": 0,
            "dom_overflow_px": 0,
        }

    with (
        patch.object(main_mod, "REPORTS_DIR", reports_dir),
        patch.object(main_mod, "SCRATCH_DIR", scratch_dir),
        patch.object(main_mod, "render_mobile_pdf", side_effect=fake_render),
        patch.object(main_mod, "load_previous_postmarket_review", return_value={"found": False, "notice": "offline"}),
        patch.object(main_mod, "read_shared_strategy_sheets", return_value={"status": "offline", "sheet_id": "test"}),
        patch.object(sys, "argv", ["src.main", "--date", "2026-11-27", "--sample", "--dry-run"]),
    ):
        rc = main_mod.main()

    assert rc == 0
    out_dir = reports_dir / "2026-11-27"
    assert (out_dir / "台股盤前簡報_2026-11-27.md").exists()
    assert (out_dir / "台股盤前簡報_2026-11-27_手機版.pdf").exists()
    assert (out_dir / "watchlist_2026-11-27.json").exists()
    assert (out_dir / "market_facts_2026-11-27.json").exists()

    latest = json.loads((reports_dir / "latest.json").read_text(encoding="utf-8"))
    assert latest["verified"]["passed"] is True
    assert latest["semantic_verified"]["passed"] is True


def test_cli_aborts_when_semantic_verification_fails(tmp_path: Path):
    reports_dir = tmp_path / "reports"
    scratch_dir = tmp_path / ".tmp"

    def fake_render(card: dict, output_pdf: Path, preview_png: Path) -> dict:
        output_pdf.parent.mkdir(parents=True, exist_ok=True)
        _write_minimal_9x16_pdf(output_pdf)
        Image.new("RGB", (450, 800), color=(20, 24, 38)).save(preview_png)
        return {"dom_overflow_px": 0}

    bad_analysis = {
        "markdown_report": "- 2408 南亞科 收盤價：320 元\n",
        "mobile_card": {"date": "2026-11-27", "title": "台股盤前簡報"},
        "watchlist": {"date": "2026-11-27", "swing": ["2408"], "daytrade": [], "broker": [], "dedup_codes": ["2408"]},
    }
    bad_facts = {
        "target_date": "2026-11-27",
        "mi_index": {"stocks": {"2408": {"code": "2408", "close": 320.0}}},
    }

    with (
        patch.object(main_mod, "REPORTS_DIR", reports_dir),
        patch.object(main_mod, "SCRATCH_DIR", scratch_dir),
        patch.object(main_mod, "render_mobile_pdf", side_effect=fake_render),
        patch.object(main_mod, "load_previous_postmarket_review", return_value={"found": False}),
        patch.object(main_mod, "read_shared_strategy_sheets", return_value={"status": "offline"}),
        patch.object(main_mod, "collect_all_premarket_facts", return_value=bad_facts),
        patch.object(main_mod, "generate_premarket_analysis", return_value=bad_analysis),
        patch.object(sys, "argv", ["src.main", "--date", "2026-11-27", "--dry-run"]),
    ):
        rc = main_mod.main()

    assert rc == 1
    assert not (reports_dir / "latest.json").exists()
