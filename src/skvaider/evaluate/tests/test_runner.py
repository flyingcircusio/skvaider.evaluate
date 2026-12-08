"""End-to-end tests: real ``uv run`` of the example customer repos.

They need ``uv`` on PATH but no network, as the examples have no
dependencies.
"""

import asyncio
import json
from pathlib import Path

import pytest

from skvaider.evaluate.config import Config
from skvaider.evaluate.models import Run
from skvaider.evaluate.runner import check, execute, session_factory

EXAMPLES = Path(__file__).parents[4] / "examples"


def make_config(tmp_path: Path, **repos: Path) -> Config:
    return Config.model_validate(
        {
            "directory": tmp_path,
            "server": {"host": "127.0.0.1", "port": 8000},
            "evaluations": [
                {"name": name, "path": path} for name, path in repos.items()
            ],
        }
    )


def run_once(config: Config, name: str) -> Run:
    run_id = asyncio.run(execute(config, name))
    with session_factory(config)() as session:
        run = session.get_one(Run, run_id)
        _ = run.case_results  # load before the session closes
        return run


def customer_repo(tmp_path: Path, eval_toml: str) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "eval.toml").write_text(eval_toml, encoding="utf-8")
    return repo


def test_dummy_eval_end_to_end(tmp_path: Path):
    config = make_config(tmp_path, dummy=EXAMPLES / "dummy_eval")

    run = run_once(config, "dummy")

    assert run.status == "completed", run.errors
    assert run.exit_code == 0
    assert run.errors == []
    assert run.model == "dummy-model"
    assert run.testset_hash and run.testset_hash.startswith("sha256:")
    assert run.script_hash and run.script_hash.startswith("files:sha256:")
    assert run.aggregate is not None
    assert (
        run.aggregate["total"],
        run.aggregate["success"],
        run.aggregate["failure"],
        run.aggregate["error"],
    ) == (5, 3, 1, 1)
    assert len(run.case_results) == 5
    failure = next(r for r in run.case_results if r.status == "failure")
    assert failure.details["soll"] == "2026-02-01"

    run_dir = tmp_path / "runs" / str(run.id)
    on_disk = json.loads((run_dir / "aggregate.json").read_text("utf-8"))
    assert on_disk == run.aggregate
    assert "5 F" in (run_dir / "runner.log").read_text("utf-8", "replace")


def test_broken_eval_is_an_error_run_but_keeps_valid_results(tmp_path: Path):
    config = make_config(tmp_path, broken=EXAMPLES / "broken_eval")

    run = run_once(config, "broken")

    assert run.status == "error"
    assert run.exit_code == 1
    assert run.errors[0] == "Kundenprogramm endete mit Exit-Code 1."
    assert run.errors[1].startswith("results.jsonl Zeile 2: status")
    assert run.errors[2] == "run.json fehlt im Laufverzeichnis."
    assert [r.case_id for r in run.case_results] == ["ok-1"]


def test_missing_secret_prevents_start(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("RUNNER_TEST_SECRET", raising=False)
    repo = customer_repo(
        tmp_path,
        '[eval]\nname = "s"\nentrypoint = "python -c pass"\n'
        '[secrets]\nnames = ["RUNNER_TEST_SECRET"]\n',
    )

    run = run_once(make_config(tmp_path, s=repo), "s")

    assert run.status == "error"
    assert run.exit_code is None
    assert run.errors[0] == "Fehlende Secrets: RUNNER_TEST_SECRET"


def test_only_manifest_env_and_named_secrets_reach_the_program(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("RUNNER_TEST_SECRET", "geheim")
    monkeypatch.setenv("RUNNER_TEST_OTHER", "nicht-weitergeben")
    script = (
        "import json, os, pathlib; "
        "pathlib.Path(os.environ['EVAL_OUTPUT_DIR'], 'env.json')"
        ".write_text(json.dumps(dict(os.environ)))"
    )
    repo = customer_repo(
        tmp_path,
        f'[eval]\nname = "e"\nentrypoint = "python -c \\"{script}\\""\n'
        '[env]\nLLM_MODEL = "m"\n'
        '[secrets]\nnames = ["RUNNER_TEST_SECRET"]\n',
    )

    run = run_once(make_config(tmp_path, e=repo), "e")

    env = json.loads((tmp_path / "runs" / str(run.id) / "env.json").read_text())
    assert env["EVAL_RUN_ID"] == str(run.id)
    assert env["LLM_MODEL"] == "m"
    assert env["RUNNER_TEST_SECRET"] == "geheim"
    assert "RUNNER_TEST_OTHER" not in env


def test_pythonpath_loads_module_from_eval_repo_src(tmp_path: Path):
    repo = customer_repo(
        tmp_path,
        '[eval]\nname = "src"\nentrypoint = "python -m customer_app"\n'
        '[env]\nPYTHONPATH = "src"\n',
    )
    source_dir = repo / "src"
    source_dir.mkdir()
    (source_dir / "customer_app.py").write_text(
        "import json, os\n"
        "from pathlib import Path\n"
        "output = Path(os.environ['EVAL_OUTPUT_DIR'])\n"
        "(output / 'results.jsonl').write_text("
        "json.dumps({'schema_version': '1.0', 'case_id': '1', "
        "'status': 'success'}) + '\\n', encoding='utf-8')\n"
        "(output / 'run.json').write_text("
        "json.dumps({'schema_version': '1.0', 'model': 'src-test'}), "
        "encoding='utf-8')\n",
        encoding="utf-8",
    )

    run = run_once(make_config(tmp_path, src=repo), "src")

    assert run.status == "completed", run.errors
    assert run.exit_code == 0
    assert run.model == "src-test"


@pytest.mark.timeout(30)
def test_timeout_kills_the_program(tmp_path: Path):
    repo = customer_repo(
        tmp_path,
        '[eval]\nname = "t"\ntimeout_seconds = 2\n'
        "entrypoint = \"python -c 'import time; time.sleep(20)'\"\n",
    )

    run = run_once(make_config(tmp_path, t=repo), "t")

    assert run.status == "error"
    assert run.exit_code is None
    assert run.errors[0] == "Timeout nach 2 s, Prozess abgebrochen."
    assert run.duration_seconds is not None and run.duration_seconds < 10


def test_check_reports_missing_secrets_and_syncs(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("RUNNER_TEST_SECRET", raising=False)
    repo = customer_repo(
        tmp_path,
        '[eval]\nname = "s"\nentrypoint = "python -c pass"\n'
        '[secrets]\nnames = ["RUNNER_TEST_SECRET"]\n',
    )
    config = make_config(tmp_path, s=repo, dummy=EXAMPLES / "dummy_eval")

    assert asyncio.run(check(config, "dummy")) == []
    assert asyncio.run(check(config, "s")) == [
        "Fehlende Secrets: RUNNER_TEST_SECRET"
    ]


def test_alternative_manifest_file_in_same_repo(tmp_path: Path):
    repo = customer_repo(
        tmp_path, '[eval]\nname = "standard"\nentrypoint = "python -c pass"\n'
    )
    (repo / "eval.zwei.toml").write_text(
        '[eval]\nname = "zwei"\nentrypoint = "python -c pass"\n'
        '[env]\nMODEL = "anderes-modell"\n',
        encoding="utf-8",
    )
    config = Config.model_validate(
        {
            "directory": tmp_path,
            "server": {"host": "127.0.0.1", "port": 8000},
            "evaluations": [
                {"name": "a", "path": repo},
                {"name": "b", "path": repo, "manifest": "eval.zwei.toml"},
            ],
        }
    )

    run_a = run_once(config, "a")
    run_b = run_once(config, "b")

    with session_factory(config)() as session:
        a = session.get_one(Run, run_a.id).evaluation.manifest
        b = session.get_one(Run, run_b.id).evaluation.manifest
    assert a["eval"]["name"] == "standard"
    assert b["eval"]["name"] == "zwei"
    assert b["env"] == {"MODEL": "anderes-modell"}
