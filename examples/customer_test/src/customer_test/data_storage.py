import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

# Version of the runner result contract (docs/runner-prototyp.md).
SCHEMA_VERSION: Literal["1.0"] = "1.0"
RESULTS_FILE = "results.jsonl"
RUN_INFO_FILE = "run.json"
OUTPUT_DIR_VARIABLE = "EVAL_OUTPUT_DIR"


class Schema(BaseModel):
    schema_version: Literal["1.0"] = SCHEMA_VERSION
    case_id: str
    status: Literal["success", "failure", "error"]
    latency_ms: int | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    details: dict[str, Any] = {}


class RunSchema(BaseModel):
    schema_version: Literal["1.0"] = SCHEMA_VERSION
    testset_hash: str | None = None
    model: str | None = None
    notes: str | None = None


def output_dir(run_id: str) -> Path:
    """Directory for the result files of one run.

    The runner passes it as EVAL_OUTPUT_DIR. Without the runner, each run
    gets its own folder below results/ in this project.
    """
    configured = os.environ.get(OUTPUT_DIR_VARIABLE, "").strip()
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parents[2] / "results" / run_id


class ResultSaver:
    def __init__(
        self,
        results_dir: Path,
        case_id: str,
        status: Literal["success", "failure", "error"],
        latency_ms: int | None = None,
        tokens_in: int | None = None,
        tokens_out: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.result = Schema(
            case_id=case_id,
            status=status,
            latency_ms=latency_ms,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            details=details or {},
        )
        self.results_dir = results_dir

    def save(self) -> Path:
        """Append the result as one JSON line to results.jsonl."""
        self.results_dir.mkdir(parents=True, exist_ok=True)
        jsonl_path = self.results_dir / RESULTS_FILE
        with jsonl_path.open("a", encoding="utf-8") as jsonl_file:
            jsonl_file.write(self.result.model_dump_json() + "\n")

        return jsonl_path


class RunResultSaver:
    def __init__(
        self,
        results_dir: Path,
        testset_hash: str | None = None,
        model: str | None = None,
        notes: str | None = None,
    ) -> None:
        self.result = RunSchema(
            testset_hash=testset_hash, model=model, notes=notes
        )
        self.results_dir = results_dir

    def save(self) -> Path:
        """Write run.json with the metadata of the whole run."""
        self.results_dir.mkdir(parents=True, exist_ok=True)
        json_path = self.results_dir / RUN_INFO_FILE
        json_path.write_text(
            self.result.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )

        return json_path
