from datetime import datetime

from skvaider.evaluate.config import Config
from skvaider.evaluate.models import CaseResult, Evaluation, Run
from skvaider.evaluate.runner import session_factory


def test_run_and_case_results_persist_through_model_relationships(tmp_path):
    config = Config.model_validate(
        {
            "directory": tmp_path,
            "server": {"host": "127.0.0.1", "port": 8000},
        }
    )
    factory = session_factory(config)
    started_at = datetime.fromisoformat("2026-01-01T12:00:00")

    with factory() as session:
        run = Run(
            evaluation=Evaluation(
                name="sample",
                path=str(tmp_path / "repo"),
                manifest={"eval": {"name": "sample"}},
            ),
            started_at=started_at,
            finished_at=datetime.fromisoformat("2026-01-01T12:01:00"),
            status="completed",
            exit_code=0,
            aggregate={"total": 1, "success": 1},
            errors=[],
            case_results=[
                CaseResult(
                    case_id="case-1",
                    status="success",
                    latency_ms=12.5,
                    tokens_in=4,
                    tokens_out=2,
                    details={"expected": "answer"},
                )
            ],
        )
        session.add(run)
        session.commit()
        run_id = run.id

    with factory() as session:
        stored = session.get_one(Run, run_id)
        assert stored.evaluation.name == "sample"
        assert stored.aggregate == {"total": 1, "success": 1}
        assert len(stored.case_results) == 1
        assert stored.case_results[0].details == {"expected": "answer"}
