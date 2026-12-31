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


def test_build_prompt_payload_includes_disjoint_rule_and_validation_feedback():
    facts = {"target_date": "2026-12-08"}
    prompt = build_prompt_payload(
        "2026-12-08",
        facts,
        {"found": False},
        {"status": "ok"},
        validation_feedback=["[語意驗證] Swing 與 Daytrade 名單重疊：1229, 2597"],
    )
    assert "嚴格互斥" in prompt
    assert "前次產出驗收失敗修正指令" in prompt
    assert "Swing 與 Daytrade 名單重疊：1229, 2597" in prompt


def test_cli_retries_with_feedback_and_succeeds_after_semantic_overlap(tmp_path: Path):
    reports_dir = tmp_path / "reports"
    scratch_dir = tmp_path / ".tmp"

    def fake_render(card: dict, output_pdf: Path, preview_png: Path) -> dict:
        output_pdf.parent.mkdir(parents=True, exist_ok=True)
        _write_minimal_9x16_pdf(output_pdf)
        Image.new("RGB", (450, 800), color=(20, 24, 38)).save(preview_png)
        return {"dom_overflow_px": 0}

    overlap_analysis = {
        "markdown_report": "- 1229 聯華 收盤價：40.7 元\n",
        "mobile_card": {"date": "2026-12-08", "title": "台股盤前簡報"},
        "watchlist": {
            "date": "2026-12-08",
            "swing": ["1229"],
            "daytrade": ["1229"],
            "broker": [],
            "dedup_codes": ["1229"],
        },
    }
    fixed_analysis = {
        "markdown_report": "- 1229 聯華 收盤價：40.7 元\n",
        "mobile_card": {"date": "2026-12-08", "title": "台股盤前簡報"},
        "watchlist": {
            "date": "2026-12-08",
            "swing": ["1229"],
            "daytrade": [],
            "broker": [],
            "dedup_codes": ["1229"],
        },
    }
    facts = {
        "target_date": "2026-12-08",
        "mi_index": {"stocks": {"1229": {"code": "1229", "close": 40.7}}},
    }

    with (
        patch.object(main_mod, "REPORTS_DIR", reports_dir),
        patch.object(main_mod, "SCRATCH_DIR", scratch_dir),
        patch.object(main_mod, "render_mobile_pdf", side_effect=fake_render),
        patch.object(main_mod, "load_previous_postmarket_review", return_value={"found": False}),
        patch.object(main_mod, "read_shared_strategy_sheets", return_value={"status": "offline"}),
        patch.object(main_mod, "collect_all_premarket_facts", return_value=facts),
        patch.object(
            main_mod,
            "generate_premarket_analysis",
            side_effect=[overlap_analysis, fixed_analysis],
        ) as mock_gen,
        patch.object(main_mod, "send_telegram_error_alert") as mock_alert,
        patch.object(sys, "argv", ["src.main", "--date", "2026-12-08", "--dry-run"]),
    ):
        rc = main_mod.main()

    assert rc == 0
    assert mock_gen.call_count == 2
    second_call_kwargs = mock_gen.call_args_list[1].kwargs
    assert "validation_feedback" in second_call_kwargs
    assert any("名單重疊" in item for item in second_call_kwargs["validation_feedback"])
    mock_alert.assert_not_called()
    assert (reports_dir / "latest.json").exists()


def test_cli_sends_telegram_error_alert_when_retries_exhausted(tmp_path: Path):
    reports_dir = tmp_path / "reports"
    scratch_dir = tmp_path / ".tmp"

    def fake_render(card: dict, output_pdf: Path, preview_png: Path) -> dict:
        output_pdf.parent.mkdir(parents=True, exist_ok=True)
        _write_minimal_9x16_pdf(output_pdf)
        Image.new("RGB", (450, 800), color=(20, 24, 38)).save(preview_png)
        return {"dom_overflow_px": 0}

    bad_analysis = {
        "markdown_report": "- 1229 聯華 收盤價：40.7 元\n",
        "mobile_card": {"date": "2026-12-08", "title": "台股盤前簡報"},
        "watchlist": {
            "date": "2026-12-08",
            "swing": ["1229"],
            "daytrade": ["1229"],
            "broker": [],
            "dedup_codes": ["1229"],
        },
    }
    facts = {
        "target_date": "2026-12-08",
        "mi_index": {"stocks": {"1229": {"code": "1229", "close": 40.7}}},
    }

    with (
        patch.object(main_mod, "REPORTS_DIR", reports_dir),
        patch.object(main_mod, "SCRATCH_DIR", scratch_dir),
        patch.object(main_mod, "render_mobile_pdf", side_effect=fake_render),
        patch.object(main_mod, "load_previous_postmarket_review", return_value={"found": False}),
        patch.object(main_mod, "read_shared_strategy_sheets", return_value={"status": "offline"}),
        patch.object(main_mod, "collect_all_premarket_facts", return_value=facts),
        patch.object(main_mod, "generate_premarket_analysis", return_value=bad_analysis) as mock_gen,
        patch.object(
            main_mod,
            "send_telegram_error_alert",
            return_value={"sent": True, "message_id": 101},
        ) as mock_alert,
        patch.object(sys, "argv", ["src.main", "--date", "2026-12-08"]),
    ):
        rc = main_mod.main()

    assert rc == 1
    assert mock_gen.call_count == main_mod.MAX_ANALYSIS_ATTEMPTS
    mock_alert.assert_called_once()
    assert mock_alert.call_args.kwargs["stage"] == "觀察股語意驗證"
    assert "名單重疊" in mock_alert.call_args.kwargs["reason"]


def test_cli_sends_telegram_error_alert_on_unexpected_exception(tmp_path: Path):
    reports_dir = tmp_path / "reports"
    scratch_dir = tmp_path / ".tmp"

    with (
        patch.object(main_mod, "REPORTS_DIR", reports_dir),
        patch.object(main_mod, "SCRATCH_DIR", scratch_dir),
        patch.object(main_mod, "load_previous_postmarket_review", return_value={"found": False}),
        patch.object(main_mod, "read_shared_strategy_sheets", return_value={"status": "offline"}),
        patch.object(main_mod, "collect_all_premarket_facts", return_value={"target_date": "2026-12-08"}),
        patch.object(
            main_mod,
            "generate_premarket_analysis",
            side_effect=RuntimeError("所有 Gemini 模型均呼叫或解析失敗：HTTP 503"),
        ),
        patch.object(
            main_mod,
            "send_telegram_error_alert",
            return_value={"sent": True, "message_id": 102},
        ) as mock_alert,
        patch.object(sys, "argv", ["src.main", "--date", "2026-12-08"]),
    ):
        rc = main_mod.main()

    assert rc == 1
    mock_alert.assert_called_once()
    assert mock_alert.call_args.kwargs["stage"] == "排程執行例外"
    assert "HTTP 503" in mock_alert.call_args.kwargs["reason"]


def test_send_telegram_error_alert_formats_message():
    from src.config import load_settings
    from src.notifiers import telegram as tg_mod

    settings = load_settings()
    settings_with_tg = type(settings)(
        **{
            **settings.__dict__,
            "telegram_bot_token": "dummy-token",
            "telegram_chat_id": "123456",
        }
    )

    with patch.object(tg_mod, "_post_json", return_value={"ok": True, "result": {"message_id": 99}}) as mock_post:
        res = tg_mod.send_telegram_error_alert(
            settings=settings_with_tg,
            target_date="2026-12-08",
            stage="觀察股語意驗證",
            reason="Swing 與 Daytrade 名單重疊：1229",
            run_url="https://github.com/jaykao1115/twse-premarket-brief/actions/runs/47954422294",
        )

    assert res == {"sent": True, "message_id": 99}
    sent_payload = mock_post.call_args[0][1]
    assert sent_payload["chat_id"] == "123456"
    assert "2026-12-08" in sent_payload["text"]
    assert "觀察股語意驗證" in sent_payload["text"]
    assert "Swing 與 Daytrade 名單重疊" in sent_payload["text"]
    assert "47954422294" in sent_payload["text"]


def test_analyzer_timeout_and_daily_premarket_workflow_contracts():
    import subprocess
    from src.ai import analyzer as analyzer_mod

    assert analyzer_mod.GEMINI_HTTP_TIMEOUT_SECONDS == 120

    repo_root = Path(__file__).resolve().parent.parent
    wf_path = repo_root / ".github" / "workflows" / "daily-premarket.yml"
    proc = subprocess.run(
        [
            "ruby",
            "-ryaml",
            "-rjson",
            "-e",
            "puts JSON.generate(YAML.safe_load(File.read(ARGV[0]), aliases: true))",
            str(wf_path),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    wf = json.loads(proc.stdout)
    on_block = wf.get("on") or wf.get(True) or wf.get("true")
    assert [s["cron"] for s in on_block["schedule"]] == ["47 23 * * 0-4"]
    assert "skip_if_exists" in on_block["workflow_dispatch"]["inputs"]
    assert wf["concurrency"] == {"group": "premarket-brief-main", "cancel-in-progress": False}

    raw = wf_path.read_text(encoding="utf-8")
    assert "+refs/heads/main:refs/remotes/origin/main" in raw
    assert "git rev-parse --verify origin/main" in raw
    assert "origin/main:${REL}" in raw
    assert "git pull --rebase --autostash origin main" in raw


def test_daily_premarket_dedup_does_not_fallback_to_stale_local_after_origin_delete(tmp_path: Path):
    import os
    import subprocess

    repo_root = Path(__file__).resolve().parent.parent
    wf_path = repo_root / ".github" / "workflows" / "daily-premarket.yml"
    wf_json = subprocess.check_output(
        [
            "ruby",
            "-ryaml",
            "-rjson",
            "-e",
            "puts JSON.generate(YAML.safe_load(File.read(ARGV[0]), aliases: true))",
            str(wf_path),
        ],
        text=True,
    )
    wf = json.loads(wf_json)
    dedup_script = next(
        s["run"] for s in wf["jobs"]["run-premarket-brief"]["steps"] if s.get("id") == "dedup"
    )

    bare = tmp_path / "origin.git"
    work = tmp_path / "work"
    runner = tmp_path / "runner"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["git", "clone", str(bare), str(work)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["git", "-C", str(work), "config", "user.name", "test"], check=True)
    subprocess.run(["git", "-C", str(work), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(work), "checkout", "-b", "main"], check=True, stderr=subprocess.DEVNULL)

    (work / "reports" / "2026-12-31").mkdir(parents=True)
    (work / "reports" / "2026-12-31" / "watchlist_2026-12-31.json").write_text("{}", encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "add", "."], check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-m", "seed"], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["git", "-C", str(work), "push", "-u", "origin", "main"], check=True, stderr=subprocess.DEVNULL)

    subprocess.run(
        ["git", "clone", "--depth=1", "-b", "main", str(bare), str(runner)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    def run_dedup(tag: str) -> str:
        gh_out = tmp_path / f"gh_out_{tag}.txt"
        gh_out.write_text("", encoding="utf-8")
        env = os.environ.copy()
        env.update(
            {
                "GITHUB_OUTPUT": str(gh_out),
                "EVENT_NAME": "schedule",
                "TARGET_DATE_INPUT": "2026-12-31",
                "SKIP_IF_EXISTS_INPUT": "false",
                "FORCE_RUN_INPUT": "false",
                "SAMPLE_MODE_INPUT": "false",
            }
        )
        proc = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", dedup_script],
            cwd=str(runner),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"dedup failed: {proc.stdout}\n{proc.stderr}"
        out = dict(
            line.split("=", 1) for line in gh_out.read_text(encoding="utf-8").splitlines() if "=" in line
        )
        return out["skip"]

    assert run_dedup("present") == "true"

    # Delete on origin/main after checkout -> runner still has stale local file, must NOT skip
    subprocess.run(["git", "-C", str(work), "rm", "-r", "reports/2026-12-31"], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["git", "-C", str(work), "commit", "-m", "delete"], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["git", "-C", str(work), "push", "origin", "main"], check=True, stderr=subprocess.DEVNULL)
    assert (runner / "reports" / "2026-12-31" / "watchlist_2026-12-31.json").exists()
    assert run_dedup("deleted_on_origin") == "false"



