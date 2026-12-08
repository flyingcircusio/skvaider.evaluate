import json
from types import SimpleNamespace
from unittest.mock import Mock

from fragen_eval import fragen_eval
from openai import OpenAIError


def test_main_writes_results_and_skips_manual_cases(tmp_path, monkeypatch):
    testset = tmp_path / "testdaten.csv"
    testset.write_text(
        "id;grundtyp;frage;sollantwort\n"
        "1;Fakt;Was ist 2+2?;4\n"
        "2;Generierung;Schreibe einen Text;Ein Text\n",
        encoding="utf-8",
    )
    output_dir = tmp_path / "output"
    completion = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="  4  "))],
        usage=SimpleNamespace(prompt_tokens=5, completion_tokens=1),
    )
    client = Mock()
    client.chat.completions.create.return_value = completion
    openai_client = Mock(return_value=client)

    monkeypatch.setattr(fragen_eval, "TESTSET", testset)
    monkeypatch.setattr(fragen_eval, "OpenAI", openai_client)
    monkeypatch.setenv("MODEL", "test-model")
    monkeypatch.setenv("BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("EVAL_OUTPUT_DIR", str(output_dir))
    output_dir.mkdir()

    fragen_eval.main()

    result_lines = (
        (output_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()
    )
    run_info = json.loads((output_dir / "run.json").read_text("utf-8"))
    result = json.loads(result_lines[0])

    assert len(result_lines) == 1
    assert result["case_id"] == "frage-1"
    assert result["status"] == "success"
    assert result["tokens_in"] == 5
    assert result["tokens_out"] == 1
    assert run_info["testset_hash"].startswith("sha256:")
    assert "IDs 2" in run_info["notes"]
    client.chat.completions.create.assert_called_once()


def test_bewerte_marks_openai_errors_as_case_errors():
    client = Mock()
    client.chat.completions.create.side_effect = OpenAIError("unavailable")

    result = fragen_eval.bewerte(
        client,
        "test-model",
        {
            "id": "1",
            "grundtyp": "Fakt",
            "frage": "Was ist 2+2?",
            "sollantwort": "4",
        },
    )

    assert result["status"] == "error"
    assert result["details"]["frage"] == "Was ist 2+2?"
    assert "unavailable" in result["details"]["fehler"]
