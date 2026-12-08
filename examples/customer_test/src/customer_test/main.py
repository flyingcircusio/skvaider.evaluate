import hashlib
import logging
from pathlib import Path
from typing import Any

from customer_test.ai_connection import AI_Requester, AIResult
from customer_test.api_data import API_Data
from customer_test.data_preperation import ID, LoadData, Task
from customer_test.data_storage import ResultSaver, RunResultSaver, output_dir
from customer_test.scorer import Scorer

logger = logging.getLogger(__name__)


def file_hash(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def result_details(task: Task, ai_result: AIResult) -> dict[str, Any]:
    """Details for one result line; the contract requires a JSON object."""
    if ai_result.error is not None:
        return {"error": ai_result.error, "response": ai_result.response}
    response = ai_result.response
    actual = response.get("response") if isinstance(response, dict) else None
    return {"expected": task.expected_response, "actual": actual}


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    csv_path = Path(__file__).resolve().parents[1] / "test_set" / "test1.csv"
    task_list = LoadData.from_csv(csv_path)
    api_data = API_Data.from_environment()
    ai_request = AI_Requester(task_list, api_data)
    scorer = Scorer(task_list)

    run_id = ID.create_run_id()
    results_dir = output_dir(run_id)
    result_path = results_dir / "results.jsonl"

    for index, task in enumerate(task_list):
        ai_result = ai_request.request(index)
        status = (
            "error"
            if ai_result.error is not None
            else scorer.status_for_task(task, ai_result.response)
        )

        result_saver = ResultSaver(
            results_dir=results_dir,
            case_id=str(task.id),
            status=status,
            latency_ms=ai_result.latency_ms,
            tokens_in=ai_result.tokens_in,
            tokens_out=ai_result.tokens_out,
            details=result_details(task, ai_result),
        )
        try:
            result_path = result_saver.save()
        except OSError as error:
            raise RuntimeError(
                f"Could not save task result for run {run_id} "
                f"to {result_path}: {error}"
            ) from error

    run_saver = RunResultSaver(
        results_dir=results_dir,
        testset_hash=file_hash(csv_path),
        model=api_data.model,
        notes=f"customer_test run {run_id}",
    )
    try:
        run_info_path = run_saver.save()
    except OSError as error:
        raise RuntimeError(
            f"Could not save run info for run {run_id} "
            f"to {results_dir}: {error}"
        ) from error

    logger.info("Task results: %s", result_path)
    logger.info("Run info: %s", run_info_path)
