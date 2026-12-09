"""Run a customer evaluation program and store its results.

The runner knows nothing about the customer's domain. It provides the code
(a local directory, or a Git repo pinned to a commit, see ``repos``) and
starts the program from the manifest as a separate process (``uv run``) in
the customer repo, with the repo's own Python environment unless the
registration names another project. It hands over parameters via environment variables only, then reads
and validates the result contract.
"""

import asyncio
import hashlib
import logging
import os
import shlex
import shutil
import signal
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from . import models
from .config import Config
from .contract import (
    RESULTS_FILE,
    RUN_INFO_FILE,
    Aggregate,
    CaseResultLine,
    Manifest,
    RunInfo,
    aggregate,
    read_results,
    read_run_info,
)
from .models import CaseResult, Evaluation, Run
from .repos import RepoError, Workspace, prepare

log = logging.getLogger(__name__)

LOG_FILE = "runner.log"
AGGREGATE_FILE = "aggregate.json"

# Technical variables the customer program (and uv) need to work. Everything
# else from the runner's environment is withheld on purpose, so that only the
# secrets named in the manifest reach the customer program.
PASSTHROUGH_ENV = (
    "PATH",
    "HOME",
    "USERPROFILE",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "COMSPEC",
    "PATHEXT",
    "APPDATA",
    "LOCALAPPDATA",
    "TEMP",
    "TMP",
    "TMPDIR",
    "LANG",
    "LC_ALL",
    # Networks of customers often allow outgoing traffic only via a proxy,
    # sometimes with an own CA; uv sync and LLM calls need both.
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
)
# UV_* settings (index, cache, link mode, ...) are passed through, except
# those that point uv at a different project or environment: they would make
# the customer program run in, and modify, the runner's own environment.
WITHHELD_UV_ENV = ("UV_PROJECT", "UV_PROJECT_ENVIRONMENT")
HASH_SKIP_DIRS = {".git", ".venv", "__pycache__"}


def session_factory(config: Config) -> sessionmaker[Session]:
    # No pool: connections close with their session, nothing lingers.
    engine = create_engine(config.database_url, poolclass=NullPool)
    models.upgrade(engine)
    return sessionmaker(engine, expire_on_commit=False)


def utcnow() -> datetime:
    """Naive UTC timestamp, as SQLite stores it anyway."""
    return datetime.now(UTC).replace(tzinfo=None)


def missing_secrets(manifest: Manifest) -> list[str]:
    secrets = manifest.secrets
    missing = []
    for name in secrets.names:
        source = secrets.source(name)
        if source not in os.environ:
            missing.append(
                source if source == name else f"{source} (für {name})"
            )
    return missing


def base_env() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if key in PASSTHROUGH_ENV
        or (key.startswith("UV_") and key not in WITHHELD_UV_ENV)
    }


def build_env(manifest: Manifest, run_id: int, run_dir: Path) -> dict[str, str]:
    env = base_env()
    env.update(manifest.env)
    for name in manifest.secrets.names:
        env[name] = os.environ[manifest.secrets.source(name)]
    env["EVAL_RUN_ID"] = str(run_id)
    env["EVAL_OUTPUT_DIR"] = str(run_dir)
    return env


async def run_process(
    args: list[str],
    cwd: Path,
    env: dict[str, str],
    log_path: Path,
    timeout: float,
) -> int | None:
    """Run ``args`` with stdout/stderr in ``log_path``.

    Returns the exit code, or None if the process was killed after
    ``timeout`` seconds.
    """
    with log_path.open("wb") as log_file:
        process = await asyncio.create_subprocess_exec(
            *args,
            cwd=cwd,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=log_file,
            stderr=asyncio.subprocess.STDOUT,
            # Own process group, so a timeout also kills uv's child process.
            start_new_session=sys.platform != "win32",
        )
        try:
            async with asyncio.timeout(timeout):
                return await process.wait()
        except TimeoutError:
            await kill_tree(process)
            return None


async def kill_tree(process: asyncio.subprocess.Process) -> None:
    """Kill the process including the children uv started."""
    if sys.platform != "win32":
        os.killpg(process.pid, signal.SIGKILL)
    else:
        killer = await asyncio.create_subprocess_exec(
            "taskkill",
            "/F",
            "/T",
            "/PID",
            str(process.pid),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await killer.wait()
    await process.wait()


async def git(repo: Path, *args: str) -> str | None:
    try:
        process = await asyncio.create_subprocess_exec(
            "git",
            "-C",
            str(repo),
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except FileNotFoundError:
        return None
    stdout, _ = await process.communicate()
    if process.returncode != 0:
        return None
    return stdout.decode().strip()


async def script_hash(repo: Path) -> str:
    """Git commit if ``repo`` is its own Git repository, else a file hash."""
    toplevel = await git(repo, "rev-parse", "--show-toplevel")
    if toplevel and Path(toplevel).resolve() == repo.resolve():
        commit = await git(repo, "rev-parse", "HEAD")
        if commit:
            dirty = await git(repo, "status", "--porcelain")
            return f"git:{commit}" + ("-dirty" if dirty else "")
    return files_hash(repo)


async def code_hash(workspace: Workspace) -> str:
    """The pinned commit for repo evaluations, else ``script_hash``."""
    if workspace.commit is not None:
        return f"git:{workspace.commit}"
    return await script_hash(workspace.repo)


def files_hash(repo: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(repo.rglob("*")):
        relative = path.relative_to(repo)
        if HASH_SKIP_DIRS.intersection(relative.parts) or not path.is_file():
            continue
        digest.update(relative.as_posix().encode() + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return f"files:sha256:{digest.hexdigest()}"


def collect(
    run_dir: Path,
) -> tuple[list[CaseResultLine], RunInfo | None, list[str]]:
    """Read the result contract; never raises for customer mistakes."""
    errors: list[str] = []
    results: list[CaseResultLine] = []
    run_info = None

    results_path = run_dir / RESULTS_FILE
    if results_path.exists():
        results, errors = read_results(results_path)
    else:
        errors.append(f"{RESULTS_FILE} fehlt im Laufverzeichnis.")

    info_path = run_dir / RUN_INFO_FILE
    if not info_path.exists():
        errors.append(f"{RUN_INFO_FILE} fehlt im Laufverzeichnis.")
        return results, run_info, errors
    try:
        run_info = read_run_info(info_path)
    except ValueError as e:
        errors.append(f"{RUN_INFO_FILE} ist ungültig: {e}")
    return results, run_info, errors


def write_aggregate(run_dir: Path, summary: Aggregate) -> None:
    """Write the aggregate next to the run's results.

    This is the single hand-over point for the aggregate. A later transfer
    to a central service would start here; single results and expected
    values stay local and never leave the runner.
    """
    (run_dir / AGGREGATE_FILE).write_text(
        summary.model_dump_json(indent=2), encoding="utf-8"
    )


def register(session: Session, name: str, source: str, manifest: Manifest):
    evaluation = session.scalar(
        select(Evaluation).where(Evaluation.name == name)
    )
    if evaluation is None:
        evaluation = Evaluation(name=name)
        session.add(evaluation)
    evaluation.path = source
    evaluation.manifest = manifest.model_dump()
    return evaluation


def uv_command(project: Path, entrypoint: str) -> list[str]:
    uv = shutil.which("uv") or "uv"
    return [uv, "run", "--project", str(project), *shlex.split(entrypoint)]


async def execute(config: Config, name: str) -> int:
    """Run evaluation ``name`` once and return the id of the stored run."""
    entry = config.evaluation(name)
    workspace = await prepare(config, entry, base_env())
    repo, project = workspace.repo, workspace.project
    manifest = Manifest.load(repo, entry.manifest)
    factory = session_factory(config)
    source = str(repo) if entry.repo is None else entry.source

    with factory() as session:
        run = Run(
            evaluation=register(session, name, source, manifest),
            started_at=utcnow(),
            status="running",
            errors=[],
        )
        session.add(run)
        session.commit()

    run_dir = config.effective_runs_dir.resolve() / str(run.id)
    run_dir.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []

    exit_code = None
    missing = missing_secrets(manifest)
    if missing:
        errors.append("Fehlende Secrets: " + ", ".join(missing))
    else:
        log.info("Starte %s (Lauf %s) in %s", name, run.id, repo)
        try:
            exit_code = await run_process(
                uv_command(project, manifest.eval.entrypoint),
                cwd=repo,
                env=build_env(manifest, run.id, run_dir),
                log_path=run_dir / LOG_FILE,
                timeout=manifest.eval.timeout_seconds,
            )
        except OSError as e:
            exit_code = -1
            errors.append(f"Kundenprogramm konnte nicht starten: {e}")
        if exit_code is None:
            errors.append(
                f"Timeout nach {manifest.eval.timeout_seconds} s, "
                "Prozess abgebrochen."
            )
        elif exit_code > 0:
            errors.append(f"Kundenprogramm endete mit Exit-Code {exit_code}.")

    results, run_info, contract_errors = collect(run_dir)
    errors.extend(contract_errors)
    summary = aggregate(results, run_info, await code_hash(workspace))
    write_aggregate(run_dir, summary)

    with factory() as session:
        run = session.merge(run)
        run.finished_at = utcnow()
        run.status = "error" if errors else "completed"
        run.exit_code = exit_code
        run.errors = errors
        run.aggregate = summary.model_dump()
        run.testset_hash = summary.testset_hash
        run.script_hash = summary.script_hash
        run.model = summary.model
        for result in results:
            run.case_results.append(
                CaseResult(**result.model_dump(exclude={"schema_version"}))
            )
        session.commit()
    return run.id


async def check(config: Config, name: str) -> list[str]:
    """Return the problems that would prevent a run of ``name``."""
    entry = config.evaluation(name)
    try:
        workspace = await prepare(config, entry, base_env())
    except RepoError as e:
        return [str(e)]
    manifest = Manifest.load(workspace.repo, entry.manifest)
    problems: list[str] = []
    missing = missing_secrets(manifest)
    if missing:
        problems.append("Fehlende Secrets: " + ", ".join(missing))
    project = workspace.project
    if not (project / "pyproject.toml").exists():
        # A repo without pyproject.toml has nothing to install; ``uv run``
        # then starts the entrypoint with a plain Python interpreter.
        return problems
    process = await asyncio.create_subprocess_exec(
        shutil.which("uv") or "uv",
        "sync",
        "--project",
        str(project),
        env=base_env(),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    output, _ = await process.communicate()
    if process.returncode != 0:
        text = output.decode(errors="replace").strip()
        problems.append(f"uv sync im Kunden-Repo fehlgeschlagen:\n{text}")
    return problems
