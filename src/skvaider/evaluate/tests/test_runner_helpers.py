"""Unit tests for runner behavior that do not require the external uv CLI."""

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from skvaider.evaluate import runner
from skvaider.evaluate.config import Config
from skvaider.evaluate.contract import Manifest
from skvaider.evaluate.models import Run
from skvaider.evaluate.tests.test_runner import customer_repo, make_config


def add_pyproject(project: Path) -> None:
    """Give a test repo its own Python project, as ``uv sync`` expects."""
    (project / "pyproject.toml").write_text(
        '[project]\nname = "sample"\nversion = "0"\n', encoding="utf-8"
    )


def test_base_env_filters_unapproved_variables(monkeypatch):
    monkeypatch.setenv("PATH", "/runner/bin")
    monkeypatch.setenv("UV_INDEX_URL", "https://example.test/simple")
    monkeypatch.setenv("RUNNER_PRIVATE_VALUE", "not-forwarded")

    env = runner.base_env()

    assert env["PATH"] == "/runner/bin"
    assert env["UV_INDEX_URL"] == "https://example.test/simple"
    assert "RUNNER_PRIVATE_VALUE" not in env


def test_build_env_adds_only_named_secrets_and_run_metadata(
    tmp_path: Path, monkeypatch
):
    manifest = Manifest.model_validate(
        {
            "eval": {"name": "sample", "entrypoint": "python sample.py"},
            "env": {"MODEL": "test-model"},
            "secrets": {"names": ["RUNNER_ALLOWED_SECRET"]},
        }
    )
    monkeypatch.setenv("RUNNER_ALLOWED_SECRET", "allowed")
    monkeypatch.setenv("RUNNER_PRIVATE_SECRET", "withheld")

    env = runner.build_env(manifest, 17, tmp_path)

    assert env["MODEL"] == "test-model"
    assert env["RUNNER_ALLOWED_SECRET"] == "allowed"
    assert "RUNNER_PRIVATE_SECRET" not in env
    assert env["EVAL_RUN_ID"] == "17"
    assert env["EVAL_OUTPUT_DIR"] == str(tmp_path)


def test_build_env_maps_secret_from_runner_name(tmp_path: Path, monkeypatch):
    manifest = Manifest.model_validate(
        {
            "eval": {"name": "sample", "entrypoint": "python sample.py"},
            "secrets": {
                "names": ["OPENAI_API_KEY"],
                "from": {"OPENAI_API_KEY": "RUNNER_SOURCE_SECRET"},
            },
        }
    )
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("RUNNER_SOURCE_SECRET", "mapped")

    assert runner.missing_secrets(manifest) == []
    env = runner.build_env(manifest, 1, tmp_path)

    assert env["OPENAI_API_KEY"] == "mapped"
    assert "RUNNER_SOURCE_SECRET" not in env


def test_missing_mapped_secret_reports_runner_name(monkeypatch):
    manifest = Manifest.model_validate(
        {
            "eval": {"name": "sample", "entrypoint": "python sample.py"},
            "secrets": {
                "names": ["OPENAI_API_KEY"],
                "from": {"OPENAI_API_KEY": "RUNNER_SOURCE_SECRET"},
            },
        }
    )
    monkeypatch.setenv("OPENAI_API_KEY", "present-but-irrelevant")
    monkeypatch.delenv("RUNNER_SOURCE_SECRET", raising=False)

    assert runner.missing_secrets(manifest) == [
        "RUNNER_SOURCE_SECRET (für OPENAI_API_KEY)"
    ]


def test_uv_command_uses_executable_and_splits_entrypoint(monkeypatch):
    monkeypatch.setattr(runner.shutil, "which", lambda _: "/tools/uv")

    project = Path("/project with spaces")
    command = runner.uv_command(project, "python -c 'print(1)'")

    assert command == [
        "/tools/uv",
        "run",
        "--project",
        str(project),
        "python",
        "-c",
        "print(1)",
    ]


def test_files_hash_ignores_runtime_directories(tmp_path: Path):
    source = tmp_path / "main.py"
    source.write_text("answer = 42\n", encoding="utf-8")
    initial = runner.files_hash(tmp_path)

    for directory in (".git", ".venv", "__pycache__"):
        ignored_file = tmp_path / directory / "ignored.txt"
        ignored_file.parent.mkdir()
        ignored_file.write_text("changing runtime data", encoding="utf-8")

    assert runner.files_hash(tmp_path) == initial

    source.write_text("answer = 43\n", encoding="utf-8")
    assert runner.files_hash(tmp_path) != initial


@pytest.mark.parametrize(
    ("status", "expected"), [("", "git:abc"), (" M x", "git:abc-dirty")]
)
def test_script_hash_uses_git_revision_and_dirty_state(
    tmp_path: Path, monkeypatch, status: str, expected: str
):
    async def fake_git(repo: Path, *args: str) -> str:
        if args == ("rev-parse", "--show-toplevel"):
            return str(repo)
        if args == ("rev-parse", "HEAD"):
            return "abc"
        if args == ("status", "--porcelain"):
            return status
        raise AssertionError(f"Unexpected git command: {args}")

    monkeypatch.setattr(runner, "git", fake_git)

    assert asyncio.run(runner.script_hash(tmp_path)) == expected


def test_collect_reports_missing_contract_files(tmp_path: Path):
    results, run_info, errors = runner.collect(tmp_path)

    assert results == []
    assert run_info is None
    assert errors == [
        "results.jsonl fehlt im Laufverzeichnis.",
        "run.json fehlt im Laufverzeichnis.",
    ]


def test_collect_keeps_results_when_run_info_is_invalid(tmp_path: Path):
    results_path = tmp_path / "results.jsonl"
    results_path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "case_id": "case-1",
                "status": "success",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "run.json").write_text(
        '{"schema_version":"2.0"}', encoding="utf-8"
    )

    results, run_info, errors = runner.collect(tmp_path)

    assert [result.case_id for result in results] == ["case-1"]
    assert run_info is None
    assert len(errors) == 1
    assert errors[0].startswith("run.json ist ungültig:")


def test_run_process_captures_output_and_exit_code(tmp_path: Path):
    log_path = tmp_path / "runner.log"

    exit_code = asyncio.run(
        runner.run_process(
            [sys.executable, "-c", "print('runner output')"],
            cwd=tmp_path,
            env=os.environ.copy(),
            log_path=log_path,
            timeout=10,
        )
    )

    assert exit_code == 0
    assert "runner output" in log_path.read_text(encoding="utf-8")


@pytest.mark.timeout(10)
def test_run_process_kills_process_after_timeout(tmp_path: Path):
    exit_code = asyncio.run(
        runner.run_process(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            cwd=tmp_path,
            env=os.environ.copy(),
            log_path=tmp_path / "runner.log",
            timeout=0.2,
        )
    )

    assert exit_code is None


@pytest.mark.parametrize(
    ("exit_code", "expected_status", "expected_error"),
    [
        (0, "completed", None),
        (4, "error", "Kundenprogramm endete mit Exit-Code 4."),
    ],
)
def test_execute_persists_results_without_uv(
    tmp_path: Path,
    monkeypatch,
    exit_code: int,
    expected_status: str,
    expected_error: str | None,
):
    repo = customer_repo(
        tmp_path,
        '[eval]\nname = "sample"\nentrypoint = "python -m sample"\n',
    )
    config = make_config(tmp_path, sample=repo)
    calls = []

    async def fake_run_process(args, cwd, env, log_path, timeout):
        calls.append((args, cwd, env, timeout))
        output_dir = Path(env["EVAL_OUTPUT_DIR"])
        (output_dir / "results.jsonl").write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "case_id": "case-1",
                    "status": "success",
                    "tokens_in": 3,
                }
            )
            + "\n",
            encoding="utf-8",
        )
        (output_dir / "run.json").write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "testset_hash": "sha256:testset",
                    "model": "test-model",
                }
            ),
            encoding="utf-8",
        )
        log_path.write_text("fake customer output", encoding="utf-8")
        return exit_code

    monkeypatch.setattr(runner, "run_process", fake_run_process)

    run_id = asyncio.run(runner.execute(config, "sample"))
    with runner.session_factory(config)() as session:
        stored = session.get_one(Run, run_id)
        _ = stored.case_results

    assert stored.status == expected_status
    assert stored.exit_code == exit_code
    assert stored.model == "test-model"
    assert stored.testset_hash == "sha256:testset"
    assert stored.aggregate is not None
    assert stored.aggregate["tokens_in_total"] == 3
    assert [result.case_id for result in stored.case_results] == ["case-1"]
    assert stored.errors == ([expected_error] if expected_error else [])
    assert len(calls) == 1
    assert calls[0][1] == repo.resolve()
    assert calls[0][0][-3:] == ["python", "-m", "sample"]


def test_execute_records_startup_errors_and_missing_contract(
    tmp_path: Path, monkeypatch
):
    repo = customer_repo(
        tmp_path,
        '[eval]\nname = "sample"\nentrypoint = "python -m sample"\n',
    )
    config = make_config(tmp_path, sample=repo)

    async def fail_to_start(args, cwd, env, log_path, timeout):
        assert args[-3:] == ["python", "-m", "sample"]
        assert cwd == repo.resolve()
        assert log_path.parent == Path(env["EVAL_OUTPUT_DIR"])
        assert timeout > 0
        raise FileNotFoundError("uv was not found")

    monkeypatch.setattr(runner, "run_process", fail_to_start)

    run_id = asyncio.run(runner.execute(config, "sample"))
    with runner.session_factory(config)() as session:
        stored = session.get_one(Run, run_id)

    assert stored.status == "error"
    assert stored.exit_code == -1
    assert stored.errors == [
        "Kundenprogramm konnte nicht starten: uv was not found",
        "results.jsonl fehlt im Laufverzeichnis.",
        "run.json fehlt im Laufverzeichnis.",
    ]


@pytest.mark.parametrize(
    ("returncode", "output", "expected"),
    [
        (0, b"", []),
        (
            1,
            b"resolver failed",
            ["uv sync im Kunden-Repo fehlgeschlagen:\nresolver failed"],
        ),
    ],
)
def test_check_reports_uv_sync_result(
    tmp_path: Path,
    monkeypatch,
    returncode: int,
    output: bytes,
    expected: list[str],
):
    repo = customer_repo(
        tmp_path,
        '[eval]\nname = "sample"\nentrypoint = "python -m sample"\n',
    )
    add_pyproject(repo)
    config = make_config(tmp_path, sample=repo)
    calls = []

    class Process:
        returncode: int

        async def communicate(self):
            return output, None

    async def fake_create_subprocess_exec(*args, **kwargs):
        calls.append((args, kwargs))
        process = Process()
        process.returncode = returncode
        return process

    monkeypatch.setattr(
        runner.asyncio, "create_subprocess_exec", fake_create_subprocess_exec
    )
    monkeypatch.setattr(runner.shutil, "which", lambda _: "/tools/uv")
    monkeypatch.setenv("RUNNER_PRIVATE_VALUE", "not-forwarded")

    problems = asyncio.run(runner.check(config, "sample"))

    assert problems == expected
    assert calls[0][0] == (
        "/tools/uv",
        "sync",
        "--project",
        str(repo.resolve()),
    )
    assert "RUNNER_PRIVATE_VALUE" not in calls[0][1]["env"]


def test_check_reports_missing_secrets_even_if_sync_succeeds(
    tmp_path: Path, monkeypatch
):
    monkeypatch.delenv("RUNNER_TEST_SECRET", raising=False)
    repo = customer_repo(
        tmp_path,
        '[eval]\nname = "sample"\nentrypoint = "python -m sample"\n'
        '[secrets]\nnames = ["RUNNER_TEST_SECRET"]\n',
    )
    add_pyproject(repo)
    config = make_config(tmp_path, sample=repo)

    class Process:
        returncode: int = 0

        async def communicate(self):
            return b"", None

    async def fake_create_subprocess_exec(*args, **kwargs):
        assert args[1:] == (
            "sync",
            "--project",
            str(repo.resolve()),
        )
        assert "RUNNER_TEST_SECRET" not in kwargs["env"]
        return Process()

    monkeypatch.setattr(
        runner.asyncio, "create_subprocess_exec", fake_create_subprocess_exec
    )

    assert asyncio.run(runner.check(config, "sample")) == [
        "Fehlende Secrets: RUNNER_TEST_SECRET"
    ]


def test_base_env_withholds_uv_settings_that_redirect_the_project(
    monkeypatch,
):
    monkeypatch.setenv("UV_CACHE_DIR", "/cache")
    monkeypatch.setenv("UV_PROJECT", "/runner")
    monkeypatch.setenv("UV_PROJECT_ENVIRONMENT", "/runner/.venv")

    env = runner.base_env()

    assert env["UV_CACHE_DIR"] == "/cache"
    assert "UV_PROJECT" not in env
    assert "UV_PROJECT_ENVIRONMENT" not in env


def test_duplicate_evaluation_names_are_rejected(tmp_path: Path):
    with pytest.raises(ValidationError, match="mehrfach eingetragen: a"):
        Config.model_validate(
            {
                "directory": tmp_path,
                "server": {"host": "127.0.0.1", "port": 8000},
                "evaluations": [
                    {"name": "a", "path": tmp_path},
                    {"name": "b", "path": tmp_path},
                    {"name": "a", "path": tmp_path},
                ],
            }
        )


def test_evaluation_uses_its_own_repo_unless_a_project_is_named(
    tmp_path: Path,
):
    config = Config.model_validate(
        {
            "directory": tmp_path,
            "server": {"host": "127.0.0.1", "port": 8000},
            "evaluations": [
                {"name": "own", "path": tmp_path / "own"},
                {
                    "name": "shared",
                    "path": tmp_path / "shared",
                    "python_project": tmp_path,
                },
            ],
        }
    )

    assert config.evaluation("own").project == tmp_path / "own"
    assert config.evaluation("shared").project == tmp_path


def test_execute_and_check_use_a_named_shared_project(
    tmp_path: Path, monkeypatch
):
    repo = customer_repo(
        tmp_path,
        '[eval]\nname = "sample"\nentrypoint = "python -m sample"\n',
    )
    shared = tmp_path / "shared"
    shared.mkdir()
    add_pyproject(shared)
    config = Config.model_validate(
        {
            "directory": tmp_path,
            "server": {"host": "127.0.0.1", "port": 8000},
            "evaluations": [
                {"name": "sample", "path": repo, "python_project": shared}
            ],
        }
    )
    commands = []

    async def fake_run_process(args, cwd, env, log_path, timeout):
        commands.append((args, cwd))
        return 0

    class Process:
        returncode = 0

        async def communicate(self):
            return b"", None

    async def fake_create_subprocess_exec(*args, **kwargs):
        commands.append((list(args), None))
        return Process()

    monkeypatch.setattr(runner, "run_process", fake_run_process)
    monkeypatch.setattr(
        runner.asyncio, "create_subprocess_exec", fake_create_subprocess_exec
    )
    monkeypatch.setattr(runner.shutil, "which", lambda _: "uv")

    asyncio.run(runner.execute(config, "sample"))
    asyncio.run(runner.check(config, "sample"))

    run_args, run_cwd = commands[0]
    sync_args, _ = commands[-1]
    assert run_args[:4] == ["uv", "run", "--project", str(shared.resolve())]
    assert run_cwd == repo.resolve()
    assert sync_args == ["uv", "sync", "--project", str(shared.resolve())]
