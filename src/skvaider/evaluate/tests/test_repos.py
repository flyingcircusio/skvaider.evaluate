"""Evaluations registered as Git repo + ref, like GitHub/Forgejo actions.

The tests use local repositories via file:// URLs, so they need git but no
network.
"""

import asyncio
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from skvaider.evaluate import repos, runner
from skvaider.evaluate.config import Config
from skvaider.evaluate.models import Evaluation, Run
from skvaider.evaluate.repos import RepoError, Workspace

EXAMPLES = Path(__file__).parents[4] / "examples"

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None, reason="git ist nicht installiert"
)


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "tag.gpgsign=false",
            *args,
        ],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit(origin: Path, message: str) -> str:
    git(origin, "add", "-A")
    git(origin, "commit", "-q", "-m", message)
    return git(origin, "rev-parse", "HEAD")


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    """A customer repo with the dummy evaluation under evals/dummy."""
    origin = tmp_path / "origin"
    shutil.copytree(
        EXAMPLES / "dummy_eval",
        origin / "evals" / "dummy",
        ignore=shutil.ignore_patterns(".venv", "__pycache__"),
    )
    git(tmp_path, "init", "-q", "-b", "main", str(origin))
    commit(origin, "erste Version")
    return origin


def make_config(tmp_path: Path, **entry: Any) -> Config:
    allowed_repos = entry.pop("allowed_repos", [])
    return Config.model_validate(
        {
            "directory": tmp_path / "var",
            "server": {"host": "127.0.0.1", "port": 8000},
            "allowed_repos": allowed_repos,
            "evaluations": [{"name": "dummy", **entry}],
        }
    )


def prepare(config: Config) -> Workspace:
    entry = config.evaluation("dummy")
    return asyncio.run(repos.prepare(config, entry, runner.base_env()))


def test_ref_pins_branch_tag_or_commit(tmp_path: Path, origin: Path):
    first = git(origin, "rev-parse", "HEAD")
    git(origin, "tag", "v1")
    (origin / "evals" / "dummy" / "NEU.txt").write_text("neu")
    second = commit(origin, "zweite Version")
    url = origin.as_uri()

    for ref, expected in [("main", second), ("v1", first), (first[:10], first)]:
        config = make_config(tmp_path, repo=url, ref=ref, subdir="evals/dummy")
        workspace = prepare(config)

        assert workspace.commit == expected
        assert workspace.repo == config.repos_dir.resolve() / "dummy" / (
            "evals/dummy"
        )
        assert workspace.project == workspace.repo
        assert (workspace.repo / "NEU.txt").exists() == (expected == second)


def test_moved_branch_is_fetched_on_the_next_run(tmp_path: Path, origin: Path):
    config = make_config(tmp_path, repo=origin.as_uri(), ref="main")
    first = prepare(config).commit

    (origin / "NEU.txt").write_text("neu")
    second = commit(origin, "zweite Version")

    assert first != second
    assert prepare(config).commit == second


def test_checkout_discards_local_changes_but_keeps_the_venv(
    tmp_path: Path, origin: Path
):
    config = make_config(
        tmp_path, repo=origin.as_uri(), ref="main", subdir="evals/dummy"
    )
    repo = prepare(config).repo
    manifest = (repo / "eval.toml").read_text()
    (repo / "eval.toml").write_text("manipuliert")
    (repo / "fremd.py").write_text("import os")
    (repo / ".venv").mkdir()
    (repo / ".venv" / "marker").write_text("bleibt")

    prepare(config)

    assert (repo / "eval.toml").read_text() == manifest
    assert not (repo / "fremd.py").exists()
    assert (repo / ".venv" / "marker").exists()


def test_files_keep_their_bytes_despite_autocrlf(
    tmp_path: Path, origin: Path, monkeypatch
):
    # Like Git for Windows, whose system config sets core.autocrlf=true.
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text("[core]\n\tautocrlf = true\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    data = origin / "evals" / "dummy" / "daten.jsonl"
    data.write_bytes(b'{"a": 1}\n{"b": 2}\n')
    commit(origin, "Testdaten")
    config = make_config(
        tmp_path, repo=origin.as_uri(), ref="main", subdir="evals/dummy"
    )
    repo = prepare(config).repo
    assert (repo / "daten.jsonl").read_bytes() == data.read_bytes()

    # A checkout from before the fix holds converted files.
    checkout = config.repos_dir / "dummy"
    git(checkout, "config", "--local", "--unset", "core.autocrlf")
    (repo / "daten.jsonl").write_bytes(b'{"a": 1}\r\n{"b": 2}\r\n')

    prepare(config)

    assert (repo / "daten.jsonl").read_bytes() == data.read_bytes()


def test_check_reports_unknown_ref(tmp_path: Path, origin: Path):
    config = make_config(tmp_path, repo=origin.as_uri(), ref="gibt-es-nicht")

    problems = asyncio.run(runner.check(config, "dummy"))

    assert len(problems) == 1
    assert "'gibt-es-nicht' gibt es in" in problems[0]


def test_missing_subdir_is_an_error(tmp_path: Path, origin: Path):
    config = make_config(
        tmp_path, repo=origin.as_uri(), ref="main", subdir="fehlt"
    )

    with pytest.raises(RepoError, match="subdir 'fehlt'"):
        prepare(config)


def test_unreachable_repo_only_falls_back_to_a_full_commit_hash(
    tmp_path: Path, origin: Path
):
    url = origin.as_uri()
    sha = git(origin, "rev-parse", "HEAD")
    assert prepare(make_config(tmp_path, repo=url, ref=sha)).commit == sha
    origin.rename(tmp_path / "weg")

    # A full hash cannot change, so the existing checkout is still valid.
    assert prepare(make_config(tmp_path, repo=url, ref=sha)).commit == sha
    # A branch could have moved on the server: no silent stale run.
    with pytest.raises(RepoError, match="git fetch fehlgeschlagen"):
        prepare(make_config(tmp_path, repo=url, ref="main"))


def test_foreign_directory_is_not_overwritten(tmp_path: Path, origin: Path):
    config = make_config(tmp_path, repo=origin.as_uri(), ref="main")
    target = config.repos_dir / "dummy"
    target.mkdir(parents=True)
    (target / "wichtig.txt").write_text("nicht löschen")

    with pytest.raises(RepoError, match="nicht leer, aber kein Git-Repo"):
        prepare(config)
    assert (target / "wichtig.txt").exists()


def test_missing_git_is_reported(tmp_path: Path, origin: Path, monkeypatch):
    monkeypatch.setattr(repos.shutil, "which", lambda name: None)
    config = make_config(tmp_path, repo=origin.as_uri(), ref="main")

    with pytest.raises(RepoError, match="git ist nicht installiert"):
        prepare(config)


def test_repo_evaluation_end_to_end(tmp_path: Path, origin: Path):
    sha = git(origin, "rev-parse", "HEAD")
    config = make_config(
        tmp_path, repo=origin.as_uri(), ref="main", subdir="evals/dummy"
    )

    run_id = asyncio.run(runner.execute(config, "dummy"))

    with runner.session_factory(config)() as session:
        run = session.get_one(Run, run_id)
        evaluation = session.get_one(Evaluation, run.evaluation_id)
        assert run.status == "completed", run.errors
        assert run.script_hash == f"git:{sha}"
        assert run.aggregate is not None
        assert run.aggregate["script_hash"] == f"git:{sha}"
        assert run.aggregate["total"] == 5
        assert evaluation.path == config.evaluation("dummy").source


def test_git_runs_non_interactively_with_network_settings(monkeypatch):
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy:3128")
    monkeypatch.setenv("RUNNER_PRIVATE_VALUE", "geheim")

    env = repos.git_env(runner.base_env())

    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GCM_INTERACTIVE"] == "never"
    assert env["SSH_AUTH_SOCK"] == "/tmp/agent"
    assert env["HTTPS_PROXY"] == "http://proxy:3128"
    assert "RUNNER_PRIVATE_VALUE" not in env


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({}, "genau eines von path oder repo"),
        (
            {"path": "x", "repo": "https://h/r.git", "ref": "v1"},
            "genau eines von path oder repo",
        ),
        ({"repo": "https://h/r.git"}, "repo braucht ein ref"),
        ({"path": "x", "ref": "v1"}, "nur zusammen mit repo"),
        ({"repo": "http://h/r.git", "ref": "v1"}, "erlaubt sind https://"),
        ({"repo": "git://h/r.git", "ref": "v1"}, "erlaubt sind https://"),
        ({"repo": "ext::sh -c id", "ref": "v1"}, "erlaubt sind https://"),
        ({"repo": "https://u:token@h/r.git", "ref": "v1"}, "Zugangsdaten"),
        ({"repo": "https://h/r.git", "ref": "--upload-pack=x"}, "ungültig"),
        (
            {"repo": "https://h/r.git", "ref": "v1", "subdir": "../x"},
            "relativer Pfad",
        ),
        (
            {"repo": "https://h/r.git", "ref": "v1", "python_project": "."},
            "python_project gibt es nur",
        ),
        (
            {"name": "a/b", "repo": "https://h/r.git", "ref": "v1"},
            "Namen mit repo",
        ),
    ],
)
def test_invalid_registrations_are_rejected(
    tmp_path: Path, entry: dict[str, str], message: str
):
    with pytest.raises(ValidationError, match=message):
        Config.model_validate(
            {
                "directory": tmp_path,
                "server": {"host": "127.0.0.1", "port": 8000},
                "evaluations": [{"name": "dummy", **entry}],
            }
        )


@pytest.mark.parametrize(
    "url",
    [
        "https://git.example.com/evals/a.git",
        "ssh://git@git.example.com/evals/a.git",
        "git@git.example.com:evals/a.git",
        "file:///srv/evals/a.git",
    ],
)
def test_supported_repo_urls(tmp_path: Path, url: str):
    entry = make_config(tmp_path, repo=url, ref="v1").evaluation("dummy")

    assert entry.source == f"{url}@v1"


def test_allowed_repos_restrict_the_sources(tmp_path: Path):
    allowed = ["https://git.example.com/evals/"]
    make_config(
        tmp_path,
        repo="https://git.example.com/evals/a.git",
        ref="v1",
        allowed_repos=allowed,
    )

    with pytest.raises(ValidationError, match="nicht in allowed_repos"):
        make_config(
            tmp_path,
            repo="https://github.com/fremd/a.git",
            ref="v1",
            allowed_repos=allowed,
        )
