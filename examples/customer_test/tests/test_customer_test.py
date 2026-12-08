import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import UUID

import customer_test.main as app
import requests
from customer_test.ai_connection import AI_Requester, AIResult
from customer_test.api_data import API_Data
from customer_test.data_preperation import ID, LoadData, Task
from customer_test.data_storage import output_dir
from customer_test.scorer import Scorer


def make_task(task_id: int, expected_response: str) -> Task:
    return Task(
        id=task_id,
        system_prompt="Answer briefly",
        user_prompt=f"Task {task_id}",
        expected_response=expected_response,
    )


class APIDataTests(unittest.TestCase):
    def test_reads_model_and_url_from_environment(self) -> None:
        with patch.dict(
            "os.environ",
            {
                "CUSTOMER_TEST_MODEL": "test-model",
                "CUSTOMER_TEST_URL": "https://example.test/api",
            },
            clear=True,
        ):
            api_data = API_Data.from_environment()

        self.assertEqual(api_data.model, "test-model")
        self.assertEqual(api_data.url, "https://example.test/api")

    def test_reports_missing_required_environment_variables(self) -> None:
        with (
            patch.dict("os.environ", {}, clear=True),
            self.assertRaisesRegex(
                ValueError,
                "CUSTOMER_TEST_MODEL, CUSTOMER_TEST_URL",
            ),
        ):
            API_Data.from_environment()


class IDTests(unittest.TestCase):
    def test_run_ids_sort_by_creation_time_and_have_unique_suffixes(
        self,
    ) -> None:
        timestamps: list[datetime] = []
        timestamps.append(datetime(2026, 12, 1, 17, 0, 0, tzinfo=UTC))
        timestamps.append(datetime(2026, 12, 1, 17, 0, 1, tzinfo=UTC))
        unique_ids: list[UUID] = []
        unique_ids.append(UUID("00000000-0000-0000-0000-000000000001"))
        unique_ids.append(UUID("00000000-0000-0000-0000-000000000002"))

        with (
            patch("customer_test.data_preperation.datetime") as datetime_mock,
            patch(
                "customer_test.data_preperation.uuid4",
                side_effect=unique_ids,
            ),
        ):
            datetime_mock.now.side_effect = timestamps
            run_ids: list[str] = []
            run_ids.append(ID.create_run_id())
            run_ids.append(ID.create_run_id())

        self.assertEqual(run_ids, sorted(run_ids))
        self.assertTrue(run_ids[0].startswith("2026-12-01T17-00-00.000000Z_"))
        self.assertTrue(run_ids[1].startswith("2026-12-01T17-00-01.000000Z_"))
        self.assertNotEqual(run_ids[0], run_ids[1])


class LoadDataTests(unittest.TestCase):
    def test_loads_task_rows_from_csv(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            csv_path = Path(directory) / "tasks.csv"
            csv_path.write_text(
                "id,system_prompt,user_prompt,expected_response\n"
                "1,Answer briefly,Capital of Germany?,Berlin\n",
                encoding="utf-8",
            )

            tasks = LoadData.from_csv(csv_path)

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0].expected_response, "Berlin")

    def test_rejects_invalid_rows_instead_of_skipping_them(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            csv_path = Path(directory) / "invalid.csv"
            csv_path.write_text(
                "id,system_prompt,user_prompt,expected_response\n"
                "not-an-id,Answer briefly,Question?,Answer\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "Row 2"):
                LoadData.from_csv(csv_path)


class AIRequesterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.requester = AI_Requester(
            [make_task(1, "answer")],
            API_Data(model="test-model", url="https://example.test/api"),
        )

    def test_returns_response_metadata_and_uses_request_timeout(self) -> None:
        response = Mock()
        response.json.return_value = {
            "response": "answer",
            "prompt_eval_count": 12,
            "eval_count": 4,
        }

        with (
            patch(
                "customer_test.ai_connection.requests.post",
                return_value=response,
            ) as post,
            patch(
                "customer_test.ai_connection.perf_counter",
                side_effect=[1.0, 1.025],
            ),
        ):
            result = self.requester.request(0)

        if result.response is None:
            self.fail("Expected a JSON response")
        self.assertEqual(result.response["response"], "answer")
        self.assertEqual(result.latency_ms, 25)
        self.assertEqual(result.tokens_in, 12)
        self.assertEqual(result.tokens_out, 4)
        self.assertIsNone(result.error)
        self.assertEqual(
            post.call_args.kwargs["timeout"],
            AI_Requester.REQUEST_TIMEOUT_SECONDS,
        )

    def test_converts_timeout_to_a_task_error(self) -> None:
        with (
            patch(
                "customer_test.ai_connection.requests.post",
                side_effect=requests.Timeout("request timed out"),
            ),
            patch(
                "customer_test.ai_connection.perf_counter",
                side_effect=[1.0, 31.0],
            ),
        ):
            result = self.requester.request(0)

        self.assertIsNone(result.response)
        self.assertEqual(result.latency_ms, 30_000)
        self.assertIsNone(result.tokens_in)
        self.assertIsNone(result.tokens_out)
        if result.error is None:
            self.fail("Expected a timeout error")
        self.assertIn("Timeout", result.error)


class PayloadTests(unittest.TestCase):
    def test_payload_matches_ollama_generate_api(self) -> None:
        task = Task(
            id=1,
            system_prompt="Answer briefly",
            user_prompt="Capital of Germany?",
            expected_response="Berlin",
        )
        requester = AI_Requester(
            [task],
            API_Data(model="test-model", url="https://example.test/api"),
        )

        self.assertEqual(
            requester.create_payload(0),
            {
                "model": "test-model",
                "system": "Answer briefly",
                "prompt": "Capital of Germany?",
                "stream": False,
                "think": False,
            },
        )


class ScorerTests(unittest.TestCase):
    def test_uses_runner_status_meaning(self) -> None:
        task = make_task(1, "Berlin")
        scorer = Scorer([task])

        self.assertEqual(
            scorer.status_for_task(task, {"response": "Berlin"}), "success"
        )
        self.assertEqual(
            scorer.status_for_task(task, {"response": "Paris"}), "failure"
        )
        self.assertEqual(scorer.status_for_task(task, {}), "error")


class OutputDirTests(unittest.TestCase):
    def test_uses_eval_output_dir_from_runner(self) -> None:
        with patch.dict("os.environ", {"EVAL_OUTPUT_DIR": "/runner/run/7"}):
            self.assertEqual(output_dir("run-id"), Path("/runner/run/7"))

    def test_falls_back_to_results_folder_per_run(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            directory = output_dir("run-id")

        self.assertEqual(directory.parent.name, "results")
        self.assertEqual(directory.name, "run-id")


class MainTests(unittest.TestCase):
    def test_writes_runner_contract_even_if_a_request_fails(self) -> None:
        tasks = [
            make_task(1, "correct"),
            make_task(2, "expected"),
            make_task(3, "unavailable"),
        ]
        ai_results = [
            AIResult(
                response={"response": "correct"},
                latency_ms=10,
                tokens_in=5,
                tokens_out=2,
            ),
            AIResult(
                response={"response": "wrong"},
                latency_ms=20,
                tokens_in=6,
                tokens_out=3,
            ),
            AIResult(
                response=None,
                latency_ms=30,
                tokens_in=None,
                tokens_out=None,
                error="Timeout: request timed out",
            ),
        ]
        fake_requester = Mock()
        fake_requester.request.side_effect = ai_results

        with tempfile.TemporaryDirectory() as directory:
            results_dir = Path(directory)
            testset_path = (
                Path(app.__file__).resolve().parents[1]
                / "test_set"
                / "test1.csv"
            )
            with (
                patch.dict("os.environ", {"EVAL_OUTPUT_DIR": directory}),
                patch.object(app.LoadData, "from_csv", return_value=tasks),
                patch.object(
                    app.API_Data,
                    "from_environment",
                    return_value=API_Data(
                        model="test-model",
                        url="https://example.test/api",
                    ),
                ),
                patch.object(app, "AI_Requester", return_value=fake_requester),
            ):
                app.main()

            lines = (
                (results_dir / "results.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            )
            task_rows = [json.loads(line) for line in lines]
            run_info = json.loads(
                (results_dir / "run.json").read_text(encoding="utf-8")
            )

        self.assertEqual(
            [row["status"] for row in task_rows],
            ["success", "failure", "error"],
        )
        self.assertEqual([row["case_id"] for row in task_rows], ["1", "2", "3"])
        self.assertTrue(
            all(row["schema_version"] == "1.0" for row in task_rows)
        )
        self.assertEqual(task_rows[0]["latency_ms"], 10)
        self.assertEqual(task_rows[0]["tokens_in"], 5)
        self.assertEqual(task_rows[0]["tokens_out"], 2)
        self.assertEqual(
            task_rows[1]["details"], {"expected": "expected", "actual": "wrong"}
        )
        self.assertIn("Timeout", task_rows[2]["details"]["error"])
        self.assertEqual(run_info["schema_version"], "1.0")
        self.assertEqual(run_info["model"], "test-model")
        self.assertEqual(run_info["testset_hash"], app.file_hash(testset_path))
        self.assertEqual(fake_requester.request.call_count, len(tasks))


if __name__ == "__main__":
    unittest.main()
