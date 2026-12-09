import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from skvaider.evaluate.contract import (
    CaseResultLine,
    Manifest,
    RunInfo,
    aggregate,
    percentile,
    read_results,
)


def line(**fields) -> CaseResultLine:
    return CaseResultLine.model_validate(
        {"schema_version": "1.0", "case_id": "c", "status": "success"} | fields
    )


def test_minimal_result_line_is_valid():
    result = line()
    assert result.latency_ms is None
    assert result.details == {}


@pytest.mark.parametrize(
    "fields",
    [
        {"status": "kaputt"},
        {"case_id": ""},
        {"schema_version": "2.0"},
        {"latency_ms": -1},
        {"unbekannt": 1},
    ],
)
def test_invalid_result_line_is_rejected(fields):
    with pytest.raises(ValidationError):
        line(**fields)


def test_read_results_keeps_valid_lines_and_reports_invalid_ones(
    tmp_path: Path,
):
    path = tmp_path / "results.jsonl"
    good = {"schema_version": "1.0", "case_id": "a", "status": "success"}
    path.write_text(
        json.dumps(good)
        + "\n\n"
        + '{"schema_version": "1.0", "status": "success"}\n'
        + "kein json\n",
        encoding="utf-8",
    )

    results, errors = read_results(path)

    assert [r.case_id for r in results] == ["a"]
    assert len(errors) == 2
    assert errors[0].startswith("results.jsonl Zeile 3: case_id")
    assert errors[1].startswith("results.jsonl Zeile 4:")


def test_manifest_defaults_and_typo_detection(tmp_path: Path):
    (tmp_path / "eval.toml").write_text(
        '[eval]\nname = "x"\nentrypoint = "python -m x"\n', encoding="utf-8"
    )
    manifest = Manifest.load(tmp_path)
    assert manifest.eval.timeout_seconds == 600
    assert manifest.secrets.names == []

    (tmp_path / "eval.toml").write_text(
        '[eval]\nname = "x"\nentrypoint = "y"\ntimeout = 5\n',
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        Manifest.load(tmp_path)


def test_percentile_nearest_rank():
    values = [float(v) for v in range(1, 101)]
    assert percentile(values, 50) == 50
    assert percentile(values, 95) == 95
    assert percentile([7.0], 95) == 7
    assert percentile([], 50) is None


def test_aggregate_counts_latencies_and_tokens():
    results = [
        line(status="success", latency_ms=100, tokens_in=10, tokens_out=1),
        line(status="success", latency_ms=300, tokens_in=20),
        line(status="failure", latency_ms=200),
        line(status="error"),
    ]
    info = RunInfo(schema_version="1.0", testset_hash="sha256:t", model="m")

    result = aggregate(results, info, "abc")

    assert (result.total, result.success, result.failure, result.error) == (
        4,
        2,
        1,
        1,
    )
    assert result.latency_p50_ms == 200
    assert result.latency_p95_ms == 300
    assert (result.tokens_in_total, result.tokens_out_total) == (30, 1)
    assert (result.testset_hash, result.script_hash, result.model) == (
        "sha256:t",
        "abc",
        "m",
    )


def test_aggregate_without_run_info_or_results():
    result = aggregate([], None, None)
    assert result.total == 0
    assert result.latency_p50_ms is None
    assert result.model is None


def test_manifest_secrets_from_maps_program_name_to_runner_name(tmp_path: Path):
    (tmp_path / "eval.toml").write_text(
        '[eval]\nname = "x"\nentrypoint = "y"\n'
        '[secrets]\nnames = ["OPENAI_API_KEY", "OTHER"]\n'
        'from = { OPENAI_API_KEY = "FCIO_AI_SECRET" }\n',
        encoding="utf-8",
    )
    secrets = Manifest.load(tmp_path).secrets

    assert secrets.source("OPENAI_API_KEY") == "FCIO_AI_SECRET"
    assert secrets.source("OTHER") == "OTHER"


def test_manifest_secrets_from_must_refer_to_named_secrets(tmp_path: Path):
    (tmp_path / "eval.toml").write_text(
        '[eval]\nname = "x"\nentrypoint = "y"\n'
        '[secrets]\nnames = ["OPENAI_API_KEY"]\n'
        'from = { OPENAI_KEY = "FCIO_AI_SECRET" }\n',
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="OPENAI_KEY"):
        Manifest.load(tmp_path)
