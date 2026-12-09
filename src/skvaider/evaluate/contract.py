"""Manifest (eval.toml) and result contract between customer program and runner.

Everything that crosses the boundary to a customer repository is validated
here with Pydantic. See docs/runner-prototyp.md for the customer-facing
description.
"""

import math
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

SCHEMA_VERSION = "1.0"
MANIFEST_FILE = "eval.toml"
RESULTS_FILE = "results.jsonl"
RUN_INFO_FILE = "run.json"


class Strict(BaseModel):
    # Typos in a manifest or contract file should fail loudly.
    model_config = ConfigDict(extra="forbid")


class EvalSection(Strict):
    name: str
    description: str = ""
    entrypoint: str
    timeout_seconds: int = Field(default=600, gt=0)


class SecretsSection(Strict):
    # Names the customer program reads from its environment.
    names: list[str] = []
    # Optional: program name -> name in the runner's environment, for when
    # the operator stores a secret under a different name. Unmapped names are
    # read under their own name.
    from_: dict[str, str] = Field(default={}, alias="from")

    @model_validator(mode="after")
    def _from_refers_to_names(self) -> SecretsSection:
        unknown = sorted(set(self.from_) - set(self.names))
        if unknown:
            raise ValueError(
                "secrets.from nennt Secrets, die nicht in secrets.names stehen: "
                + ", ".join(unknown)
            )
        return self

    def source(self, name: str) -> str:
        """Name under which the runner finds the secret ``name``."""
        return self.from_.get(name, name)


class Manifest(Strict):
    eval: EvalSection
    env: dict[str, str] = {}
    secrets: SecretsSection = SecretsSection()

    @classmethod
    def load(cls, repo: Path, filename: str = MANIFEST_FILE) -> Manifest:
        with (repo / filename).open("rb") as f:
            return cls.model_validate(tomllib.load(f))


class CaseResultLine(Strict):
    schema_version: Literal["1.0"]
    case_id: str = Field(min_length=1)
    status: Literal["success", "failure", "error"]
    latency_ms: float | None = Field(default=None, ge=0)
    tokens_in: int | None = Field(default=None, ge=0)
    tokens_out: int | None = Field(default=None, ge=0)
    details: dict[str, Any] = {}


class RunInfo(Strict):
    schema_version: Literal["1.0"]
    testset_hash: str | None = None
    model: str | None = None
    notes: str | None = None


class Aggregate(BaseModel):
    """The run summary. This is the only data meant to leave the runner."""

    total: int
    success: int
    failure: int
    error: int
    latency_p50_ms: float | None
    latency_p95_ms: float | None
    tokens_in_total: int
    tokens_out_total: int
    testset_hash: str | None
    script_hash: str | None
    model: str | None


def read_results(path: Path) -> tuple[list[CaseResultLine], list[str]]:
    """Return the valid lines and an error message for every invalid one."""
    results: list[CaseResultLine] = []
    errors: list[str] = []
    lines = path.read_text(encoding="utf-8").splitlines()
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            results.append(CaseResultLine.model_validate_json(line))
        except ValidationError as e:
            errors.append(f"{RESULTS_FILE} Zeile {number}: {_describe(e)}")
    return results, errors


def read_run_info(path: Path) -> RunInfo:
    return RunInfo.model_validate_json(path.read_text(encoding="utf-8"))


def _describe(error: ValidationError) -> str:
    parts = []
    for detail in error.errors():
        location = ".".join(str(part) for part in detail["loc"])
        parts.append(
            f"{location}: {detail['msg']}" if location else detail["msg"]
        )
    return "; ".join(parts)


def percentile(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile; None for an empty list."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100 * len(ordered)))
    return ordered[rank - 1]


def aggregate(
    results: list[CaseResultLine],
    run_info: RunInfo | None,
    script_hash: str | None,
) -> Aggregate:
    latencies = [r.latency_ms for r in results if r.latency_ms is not None]
    statuses = [r.status for r in results]
    return Aggregate(
        total=len(results),
        success=statuses.count("success"),
        failure=statuses.count("failure"),
        error=statuses.count("error"),
        latency_p50_ms=percentile(latencies, 50),
        latency_p95_ms=percentile(latencies, 95),
        tokens_in_total=sum(r.tokens_in or 0 for r in results),
        tokens_out_total=sum(r.tokens_out or 0 for r in results),
        testset_hash=run_info.testset_hash if run_info else None,
        script_hash=script_hash,
        model=run_info.model if run_info else None,
    )
