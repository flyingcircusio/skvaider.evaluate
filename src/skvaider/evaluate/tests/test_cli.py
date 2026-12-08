import sys
from datetime import datetime
from pathlib import Path

import pytest

from skvaider.evaluate import cli
from skvaider.evaluate.models import Evaluation, Run


def test_main_loads_config_and_dispatches_check(tmp_path: Path, monkeypatch):
    config_path = tmp_path / "runner.toml"
    config_path.write_text(
        'directory = "var"\n'
        "[server]\nhost = '127.0.0.1'\nport = 8506\n"
        "[[evaluations]]\nname = 'sample'\npath = 'repo'\n",
        encoding="utf-8",
    )
    calls = []

    def fake_check(config, args):
        calls.append((config, args.evaluation))

    monkeypatch.setattr(cli, "check", fake_check)
    monkeypatch.setattr(
        sys,
        "argv",
        ["runner", "-c", str(config_path), "check", "sample"],
    )

    cli.main()

    assert calls[0][0].server.host == "127.0.0.1"
    assert calls[0][0].evaluations[0].name == "sample"
    assert calls[0][1] == "sample"


def test_main_reports_invalid_toml(tmp_path: Path, monkeypatch):
    config_path = tmp_path / "runner.toml"
    config_path.write_text("[server\n", encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        ["runner", "-c", str(config_path), "check", "sample"],
    )

    with pytest.raises(SystemExit, match="FEHLER:"):
        cli.main()


def test_format_run_includes_summary_and_errors():
    run = Run(
        id=7,
        evaluation=Evaluation(
            name="sample",
            path="repo",
            manifest={},
        ),
        started_at=datetime.fromisoformat("2026-01-01T12:00:00"),
        finished_at=datetime.fromisoformat("2026-01-01T12:00:02"),
        status="error",
        exit_code=1,
        aggregate={
            "total": 2,
            "success": 1,
            "failure": 1,
            "error": 0,
            "latency_p50_ms": 10,
            "latency_p95_ms": 20,
            "tokens_in_total": 3,
            "tokens_out_total": 4,
        },
        model="test-model",
        testset_hash="testset",
        script_hash="script",
        errors=["Kundenprogramm endete mit Exit-Code 1."],
    )

    text = cli.format_run(run)

    assert "Lauf 7 (sample): error in 2.0 s" in text
    assert "Tests 2 | success 1 | failure 1 | error 0" in text
    assert "Modell test-model | testset testset" in text
    assert "FEHLER: Kundenprogramm endete mit Exit-Code 1." in text
