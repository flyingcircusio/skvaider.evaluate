"""Deliberately broken customer program to exercise the runner's error paths.

Writes one valid and one invalid result line, no run.json, and exits with 1.
"""

import json
import os
import sys
from pathlib import Path

output_dir = Path(os.environ["EVAL_OUTPUT_DIR"])
valid = {"schema_version": "1.0", "case_id": "ok-1", "status": "success"}
invalid = {
    "schema_version": "1.0",
    "case_id": "kaputt-1",
    "status": "vielleicht",
}
with (output_dir / "results.jsonl").open("w", encoding="utf-8") as f:
    f.write(json.dumps(valid) + "\n")
    f.write(json.dumps(invalid) + "\n")

print("Absichtlicher Abbruch", file=sys.stderr)
sys.exit(1)
