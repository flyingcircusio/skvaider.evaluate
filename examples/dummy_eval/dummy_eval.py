"""Minimal customer program for the runner: no LLM, no network.

It "extracts" a date by converting DD.MM.YYYY to ISO format and compares the
result with the expected value. Case 4 has a wrong expected value (failure),
case 5 has unparseable input (error).
"""

import hashlib
import json
import os
import time
from pathlib import Path

CASES = [
    {"case_id": "rechnung-0001", "eingabe": "01.03.2026", "soll": "2026-03-01"},
    {"case_id": "rechnung-0002", "eingabe": "15.07.2025", "soll": "2025-07-15"},
    {"case_id": "rechnung-0003", "eingabe": "31.12.2024", "soll": "2024-12-31"},
    {"case_id": "rechnung-0004", "eingabe": "02.01.2026", "soll": "2026-02-01"},
    {"case_id": "rechnung-0005", "eingabe": "kein datum", "soll": "2026-01-01"},
]


def extract_date(text: str) -> str:
    day, month, year = text.split(".")
    return f"{year}-{month}-{day}"


def evaluate(case: dict) -> dict:
    started = time.perf_counter()
    result = {"schema_version": "1.0", "case_id": case["case_id"]}
    try:
        actual = extract_date(case["eingabe"])
    except ValueError as e:
        result.update(status="error", details={"fehler": str(e)})
    else:
        status = "success" if actual == case["soll"] else "failure"
        details = {"feld": "datum", "ist": actual, "soll": case["soll"]}
        result.update(status=status, details=details)
    result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
    result["tokens_in"] = len(case["eingabe"])
    result["tokens_out"] = 10
    return result


def main() -> None:
    output_dir = Path(os.environ["EVAL_OUTPUT_DIR"])
    testset = json.dumps(CASES, sort_keys=True).encode()

    with (output_dir / "results.jsonl").open("w", encoding="utf-8") as f:
        for case in CASES:
            f.write(json.dumps(evaluate(case)) + "\n")

    run_info = {
        "schema_version": "1.0",
        "testset_hash": "sha256:" + hashlib.sha256(testset).hexdigest(),
        "model": os.environ.get("LLM_MODEL"),
        "notes": f"Dummy-Lauf {os.environ['EVAL_RUN_ID']}",
    }
    (output_dir / "run.json").write_text(json.dumps(run_info), encoding="utf-8")
    print(f"{len(CASES)} Fälle geschrieben nach {output_dir}")


if __name__ == "__main__":
    main()
