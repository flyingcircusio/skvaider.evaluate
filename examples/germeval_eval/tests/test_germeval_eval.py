import json
from types import SimpleNamespace
from unittest.mock import Mock

from germeval_eval import germeval_eval
from openai import OpenAIError

TSV = (
    "# http://de.wikipedia.org/wiki/Beispiel [2010-01-11]\n"
    "1\tAngela\tB-PER\tO\n"
    "2\tMerkel\tI-PER\tO\n"
    "3\tbesucht\tO\tO\n"
    "4\tden\tO\tO\n"
    "5\tFC\tB-ORG\tO\n"
    "6\tKickers\tI-ORG\tO\n"
    "7\tDarmstadt\tI-ORG\tB-LOC\n"
    "8\t.\tO\tO\n"
    "\n"
    "# http://example.test [2010-01-11]\n"
    "1\tdeutsche\tB-LOCderiv\tO\n"
    "2\tFirmen\tO\tO\n"
    "\n"
)


def antwort(text, prompt_tokens=50, completion_tokens=10):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens, completion_tokens=completion_tokens
        ),
    )


def test_spans_keeps_base_types_and_drops_deriv():
    tokens = ["Die", "deutsche", "Bank", "in", "New", "York"]
    tags = ["O", "B-LOCderiv", "B-ORG", "O", "B-LOC", "I-LOC"]
    assert germeval_eval.spans(tokens, tags) == [
        {"text": "Bank", "type": "ORG"},
        {"text": "New York", "type": "LOC"},
    ]


def test_tsv_to_testset(tmp_path, monkeypatch):
    tsv = tmp_path / "NER-de-test.tsv"
    tsv.write_text(TSV, encoding="utf-8")
    monkeypatch.setenv("GERMEVAL_TSV", str(tsv))
    monkeypatch.setenv("GERMEVAL_SAMPLE", "2")
    ziel = tmp_path / "testset.jsonl"

    faelle = germeval_eval.lade_testfaelle(ziel)

    assert ziel.exists()
    assert faelle[0] == {
        "case_id": "germeval14-test-00000",
        "satz": "Angela Merkel besucht den FC Kickers Darmstadt .",
        "soll": [
            {"text": "Angela Merkel", "type": "PER"},
            {"text": "FC Kickers Darmstadt", "type": "ORG"},
        ],
    }
    assert faelle[1]["soll"] == []


def test_testset_is_downloaded_without_local_tsv(tmp_path, monkeypatch):
    monkeypatch.delenv("GERMEVAL_TSV", raising=False)
    monkeypatch.setenv("GERMEVAL_SAMPLE", "2")
    monkeypatch.setattr(germeval_eval, "lade_tsv", lambda: TSV)
    ziel = tmp_path / "testset.jsonl"

    faelle = germeval_eval.lade_testfaelle(ziel)

    assert [f["case_id"] for f in faelle] == [
        "germeval14-test-00000",
        "germeval14-test-00001",
    ]
    assert faelle[0]["soll"][0] == {"text": "Angela Merkel", "type": "PER"}


def test_parse_antwort_handles_think_and_code_fence():
    text = (
        "<think>hm</think>\n```json\n"
        '{"entities": [{"text": "Berlin", "type": "LOC"}]}\n```'
    )
    assert germeval_eval.parse_antwort(text) == [
        {"text": "Berlin", "type": "LOC"}
    ]


def test_vergleiche_ignores_spaces_and_case():
    soll = [{"text": "U.S.A .", "type": "LOC"}, {"text": "Bank", "type": "ORG"}]
    ist = [{"text": "U.S.A.", "type": "loc"}, {"text": "Merkel", "type": "PER"}]
    assert germeval_eval.vergleiche(soll, ist) == {"tp": 1, "fp": 1, "fn": 1}


def test_main_writes_contract(tmp_path, monkeypatch):
    testset = tmp_path / "testset.jsonl"
    faelle = [
        {
            "case_id": "a",
            "satz": "Angela Merkel lacht .",
            "soll": [{"text": "Angela Merkel", "type": "PER"}],
        },
        {
            "case_id": "b",
            "satz": "Er wohnt in Hannover .",
            "soll": [{"text": "Hannover", "type": "LOC"}],
        },
        {"case_id": "c", "satz": "Kein Name hier .", "soll": []},
    ]
    testset.write_text(
        "".join(json.dumps(f, ensure_ascii=False) + "\n" for f in faelle),
        encoding="utf-8",
    )
    client = Mock()
    client.chat.completions.create.side_effect = [
        antwort('{"entities": [{"text": "Angela Merkel", "type": "PER"}]}'),
        antwort('{"entities": [{"text": "Hannover", "type": "ORG"}]}'),
        OpenAIError("unavailable"),
    ]
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    monkeypatch.setattr(germeval_eval, "TESTSET", testset)
    monkeypatch.setattr("openai.OpenAI", Mock(return_value=client))
    monkeypatch.setenv("MODEL", "test-model")
    monkeypatch.setenv("BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("EVAL_OUTPUT_DIR", str(output_dir))
    monkeypatch.setattr("sys.argv", ["germeval_eval"])

    germeval_eval.main()

    zeilen = (output_dir / "results.jsonl").read_text("utf-8").splitlines()
    ergebnisse = [json.loads(z) for z in zeilen]
    run_info = json.loads((output_dir / "run.json").read_text("utf-8"))

    assert [e["status"] for e in ergebnisse] == ["success", "failure", "error"]
    assert (
        ergebnisse[1]["details"]["tp"],
        ergebnisse[1]["details"]["fp"],
        ergebnisse[1]["details"]["fn"],
    ) == (0, 1, 1)
    assert ergebnisse[0]["tokens_in"] == 50
    assert run_info["model"] == "test-model"
    assert run_info["testset_hash"].startswith("sha256:")
    assert "F1 0.500" in run_info["notes"]


def test_unparseable_answer_is_failure_not_error():
    client = Mock()
    client.chat.completions.create.return_value = antwort("Ich weiß es nicht.")
    fall = {
        "case_id": "x",
        "satz": "Berlin .",
        "soll": [{"text": "Berlin", "type": "LOC"}],
    }

    ergebnis = germeval_eval.bewerte(client, "m", fall)

    assert ergebnis["status"] == "failure"
    assert ergebnis["details"]["fn"] == 1
    assert "nicht auswertbar" in ergebnis["details"]["fehler"]


def test_truncated_answer_is_failure_with_reason():
    client = Mock()
    abgeschnitten = antwort("<think>hm, hm, hm")
    abgeschnitten.choices[0].finish_reason = "length"
    client.chat.completions.create.return_value = abgeschnitten
    fall = {
        "case_id": "x",
        "satz": "Berlin .",
        "soll": [{"text": "Berlin", "type": "LOC"}],
    }

    ergebnis = germeval_eval.bewerte(client, "m", fall, max_tokens=64)

    assert ergebnis["status"] == "failure"
    assert "nach 64 Tokens abgeschnitten" in ergebnis["details"]["fehler"]
    assert client.chat.completions.create.call_args.kwargs["max_tokens"] == 64


def test_client_limits_each_request(tmp_path, monkeypatch):
    testset = tmp_path / "testset.jsonl"
    testset.write_text('{"case_id": "a", "satz": "x", "soll": []}\n')
    client = Mock()
    client.chat.completions.create.return_value = antwort('{"entities": []}')
    openai_klasse = Mock(return_value=client)
    monkeypatch.setattr(germeval_eval, "TESTSET", testset)
    monkeypatch.setattr("openai.OpenAI", openai_klasse)
    monkeypatch.setenv("MODEL", "m")
    monkeypatch.setenv("BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("EVAL_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr("sys.argv", ["germeval_eval"])

    germeval_eval.main()

    kwargs = openai_klasse.call_args.kwargs
    assert kwargs["timeout"] == germeval_eval.TIMEOUT_S
    assert kwargs["max_retries"] == 0


def test_thinking_is_switched_off_only_on_request():
    client = Mock()
    client.chat.completions.create.return_value = antwort('{"entities": []}')
    fall = {"case_id": "x", "satz": "Kein Name .", "soll": []}

    germeval_eval.bewerte(client, "m", fall, denken=True)
    mit_denken = client.chat.completions.create.call_args.kwargs
    germeval_eval.bewerte(client, "m", fall, denken=False)
    ohne_denken = client.chat.completions.create.call_args.kwargs

    assert "reasoning_effort" not in mit_denken
    assert ohne_denken["reasoning_effort"] == "none"
