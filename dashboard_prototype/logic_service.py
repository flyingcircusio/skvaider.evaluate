import math
import sqlite3
from pathlib import Path

from sqlalchemy import MetaData, Table, create_engine, inspect, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

DB_PATH = Path(__file__).resolve().parent / "ergebnisse.sqlite"
TABLE = "ergebnisse"
NO_TESTSET = "ohne-testset"
EMPTY_ERRORS = ("", "0", "none", "null", "[]", "{}")


def _num(value):
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def _passed(value):
    if value is None or str(value).strip() == "":
        return None
    return str(value).strip().lower() in ("1", "true", "ja", "ok", "bestanden")


def _has_error(value):
    return value is not None and str(value).strip().lower() not in EMPTY_ERRORS


def _percentile(sorted_values, p):
    if not sorted_values:
        return None
    return sorted_values[max(0, math.ceil(p * len(sorted_values)) - 1)]


def _id_key(value):
    number = _num(value)
    return (0, number, "") if number is not None else (1, 0, str(value))


def _case(row):
    error = row.get("fehler")
    failed = _has_error(error)
    pruefung = row.get("prüfung", row.get("pruefung"))
    passed = _passed(pruefung)
    if failed:
        status = "error"
    elif passed is None:
        status = "unknown"
    else:
        status = "success" if passed else "failure"
    tokens = _num(row.get("token_verbrauch"))
    return {
        "id": row.get("id"),
        "run_id": row.get("run_id"),
        "grundtyp": row.get("grundtyp"),
        "frage": row.get("frage"),
        "sollantwort": row.get("sollantwort"),
        "istantwort": row.get("istantwort"),
        "pruefung": pruefung,
        "status": status,
        "laufzeit_ms": _num(row.get("laufzeit_ms")),
        "token_verbrauch": None if tokens is None else int(tokens),
        "fehler": error if failed else None,
        "ausgefuehrt_am": row.get("ausgefuehrt_am") or row.get("ausgeführt_am"),
        "testset_hash": row.get("testset_hash"),
    }


def _summary(run_id, cases):
    latencies = sorted(
        c["laufzeit_ms"] for c in cases if c["laufzeit_ms"] is not None
    )
    count = lambda s: sum(1 for c in cases if c["status"] == s)
    total = len(cases)
    success = count("success")
    stamps = sorted(
        str(c["ausgefuehrt_am"]) for c in cases if c["ausgefuehrt_am"]
    )
    hashes = [c["testset_hash"] for c in cases if c["testset_hash"]]
    testset = hashes[0] if hashes else None
    return {
        "id": run_id,
        "evaluation_id": testset or NO_TESTSET,
        "evaluation": f"Testset {str(testset)[:8]}"
        if testset
        else "Testset ohne Hash",
        "status": "error" if count("error") else "completed",
        "started_at": stamps[0] if stamps else None,
        "finished_at": stamps[-1] if stamps else None,
        "duration_seconds": round(sum(latencies) / 1000, 2)
        if latencies
        else None,
        "testset_hash": testset,
        "errors": sorted({str(c["fehler"]) for c in cases if c["fehler"]})[:20],
        "aggregate": {
            "total": total,
            "success": success,
            "failure": count("failure"),
            "error": count("error"),
            "unknown": count("unknown"),
            "pass_rate": round(success / total, 4) if total else None,
            "latency_avg_ms": round(sum(latencies) / len(latencies), 2)
            if latencies
            else None,
            "latency_p50_ms": _percentile(latencies, 0.5),
            "latency_p95_ms": _percentile(latencies, 0.95),
            "tokens_total": sum(c["token_verbrauch"] or 0 for c in cases),
        },
    }


class EvaluationLogicService:
    def __init__(self, db_path=DB_PATH):
        path = Path(db_path).resolve()
        if not path.exists():
            raise FileNotFoundError(f"Datenbank nicht gefunden: {path}")
        uri = path.as_uri() + "?mode=ro"
        self.engine = create_engine(
            "sqlite://",
            creator=lambda: sqlite3.connect(
                uri, uri=True, check_same_thread=False
            ),
            poolclass=NullPool,
        )
        try:
            if not inspect(self.engine).has_table(TABLE):
                raise RuntimeError(f"Tabelle {TABLE} nicht gefunden")
            self.table = Table(TABLE, MetaData(), autoload_with=self.engine)
        except SQLAlchemyError as err:
            raise RuntimeError(f"Datenbank nicht lesbar: {err}") from err
        if "run_id" not in self.table.c:
            raise RuntimeError("Spalte run_id fehlt")

    def _rows(self, run_id=None):
        stmt = select(self.table)
        if run_id is not None:
            stmt = stmt.where(self.table.c.run_id == str(run_id))
        try:
            with self.engine.connect() as conn:
                return [dict(row) for row in conn.execute(stmt).mappings()]
        except SQLAlchemyError as err:
            raise RuntimeError(f"Tabelle {TABLE} nicht lesbar: {err}") from err

    def list_runs(self, evaluation=None):
        grouped = {}
        for row in self._rows():
            grouped.setdefault(row.get("run_id"), []).append(_case(row))
        runs = [_summary(run_id, cases) for run_id, cases in grouped.items()]
        if evaluation not in (None, "", "alle"):
            wanted = str(evaluation)
            runs = [
                r
                for r in runs
                if r["evaluation_id"] == wanted
                or str(r["testset_hash"] or "").startswith(wanted)
            ]
            if not runs:
                raise KeyError(f"Evaluation {evaluation} nicht gefunden")
        return sorted(
            runs,
            key=lambda r: (r["started_at"] or "", str(r["id"])),
            reverse=True,
        )

    def list_evaluations(self):
        groups = {}
        for run in self.list_runs():
            groups.setdefault(run["evaluation_id"], []).append(run)
        result = []
        for key, runs in groups.items():
            last = runs[0]
            result.append(
                {
                    "id": key,
                    "name": last["evaluation"],
                    "testset_hash": last["testset_hash"],
                    "run_count": len(runs),
                    "case_count": sum(r["aggregate"]["total"] for r in runs),
                    "last_run": {
                        "id": last["id"],
                        "status": last["status"],
                        "started_at": last["started_at"],
                    },
                }
            )
        return sorted(result, key=lambda e: e["name"])

    def get_run(self, run_id):
        rows = self._rows(run_id)
        if not rows:
            raise KeyError(f"Run {run_id} nicht gefunden")
        cases = sorted((_case(r) for r in rows), key=lambda c: _id_key(c["id"]))
        run = _summary(rows[0].get("run_id"), cases)
        run["case_results"] = cases
        return run
