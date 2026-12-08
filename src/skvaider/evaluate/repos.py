"""Fetch registered evaluation repos and pin them to a commit.

This mirrors ``uses: org/repo@ref`` from GitHub/Forgejo actions: the runner
clones the repo itself into ``<directory>/repos/<name>``, resolves the ref
to a commit at the start of every run and checks out exactly that commit.
The commit then identifies the code of the run (``script_hash``).

Customer environments are often locked down, so git runs non-interactively
(no password prompts that would hang a daemon), with a timeout, and with the
runner user's own Git/SSH setup: credentials never live in ``runner.toml``.
"""

import asyncio
import logging
import os
import re
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from .config import Config, EvaluationEntry

log = logging.getLogger(__name__)

# Variables git needs to reach a repo from a restricted network: SSH agent
# and SSH command, proxies, custom CA bundles and the user's Git config.
GIT_PASSTHROUGH_ENV = (
    "SSH_AUTH_SOCK",
    "GIT_SSH",
    "GIT_SSH_COMMAND",
    "GIT_CONFIG_GLOBAL",
    "GIT_SSL_CAINFO",
    "XDG_CONFIG_HOME",
)
FULL_COMMIT = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
SHORT_COMMIT = re.compile(r"^[0-9a-f]{7,64}$")


class RepoError(Exception):
    """The evaluation's code could not be provided; message is for users."""


@dataclass(frozen=True)
class Workspace:
    """Where the code of one evaluation lies for this run."""

    # Directory with the manifest; the program's working directory.
    repo: Path
    # Python project whose environment runs the program.
    project: Path
    # Pinned commit, for evaluations registered with ``repo``.
    commit: str | None = None


def git_env(base: dict[str, str]) -> dict[str, str]:
    env = dict(base)
    env.update(
        {k: os.environ[k] for k in GIT_PASSTHROUGH_ENV if k in os.environ}
    )
    # Never wait for input: a prompt would block the runner until timeout.
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    return env


async def run_git(
    *args: str, env: dict[str, str], timeout: float, cwd: Path | None = None
) -> str:
    """Run git and return stdout; raise RepoError with git's message."""
    # Name the subcommand in messages, not the "-C <dir>" in front of it.
    command = args[2] if args[:1] == ("-C",) else args[0]
    git = shutil.which("git")
    if git is None:
        raise RepoError(
            "git ist nicht installiert oder nicht im PATH des Runners."
        )
    process = await asyncio.create_subprocess_exec(
        git,
        *args,
        cwd=cwd,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(timeout):
            stdout, stderr = await process.communicate()
    except TimeoutError:
        process.kill()
        await process.wait()
        raise RepoError(
            f"git {command} nach {timeout:g} s abgebrochen (Timeout). "
            "Netzwerk, Proxy oder Firewall prüfen."
        ) from None
    if process.returncode != 0:
        message = stderr.decode(errors="replace").strip()
        raise RepoError(f"git {command} fehlgeschlagen: {message}")
    return stdout.decode(errors="replace").strip()


async def resolve(
    checkout: Path, ref: str, env: dict[str, str], timeout: float
) -> str | None:
    """Commit for ``ref``: branch before tag before commit hash."""
    candidates = [f"refs/remotes/origin/{ref}", f"refs/tags/{ref}"]
    if SHORT_COMMIT.match(ref):
        candidates.append(ref)
    for candidate in candidates:
        try:
            return await run_git(
                "-C",
                str(checkout),
                "rev-parse",
                "--verify",
                "--quiet",
                "--end-of-options",
                f"{candidate}^{{commit}}",
                env=env,
                timeout=timeout,
            )
        except RepoError:
            continue
    return None


async def keep_bytes(git: Callable[..., Awaitable[str]]) -> None:
    """Check files out byte for byte, as they are in the repo.

    Git for Windows converts line endings by default (``core.autocrlf``).
    The customer program would then hash a different testset depending on
    the runner's platform, and runs would no longer be comparable. The
    repo-local setting overrides the system and user configuration.
    """
    try:
        if await git("config", "--local", "--get", "core.autocrlf") == "false":
            return
    except RepoError:
        pass  # not set yet
    await git("config", "--local", "core.autocrlf", "false")
    # Older checkouts may hold converted files: empty the index, so the
    # following checkout writes every file anew.
    await git("read-tree", "--empty")


async def checkout(
    config: Config, entry: EvaluationEntry, base_env: dict[str, str]
) -> tuple[Path, str]:
    """Bring ``<repos_dir>/<name>`` to the commit of ``entry.ref``.

    Returns the checkout directory and the pinned commit.
    """
    assert entry.repo is not None and entry.ref is not None
    env = git_env(base_env)
    timeout = config.git_timeout_seconds
    target = config.repos_dir.resolve() / entry.name

    async def git(*args: str) -> str:
        return await run_git("-C", str(target), *args, env=env, timeout=timeout)

    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise RepoError(
            f"Checkout-Verzeichnis {target} nicht anlegbar: {e}. "
            "Schreibrechte des Runner-Benutzers prüfen."
        ) from None
    if not (target / ".git").exists():
        if any(target.iterdir()):
            raise RepoError(
                f"{target} ist nicht leer, aber kein Git-Repo. "
                "Verzeichnis prüfen und ggf. löschen."
            )
        await git("init", "--quiet")
        await git("remote", "add", "origin", entry.repo)
    else:
        # runner.toml may point to a new URL since the last run.
        await git("remote", "set-url", "origin", entry.repo)
    await keep_bytes(git)

    try:
        await git(
            "fetch",
            "--quiet",
            "--prune",
            "--tags",
            "--force",
            "origin",
            "+refs/heads/*:refs/remotes/origin/*",
        )
        fetch_error = None
    except RepoError as e:
        fetch_error = e

    commit = await resolve(target, entry.ref, env, timeout)
    if commit is None and fetch_error is None and SHORT_COMMIT.match(entry.ref):
        # Commits outside any branch (e.g. of a merge request) need their
        # own fetch, if the server allows it.
        try:
            await git("fetch", "--quiet", "origin", entry.ref)
            commit = await resolve(target, entry.ref, env, timeout)
        except RepoError:
            pass

    if fetch_error is not None:
        # Without a connection only a full commit hash is still reliable:
        # branches and tags could have moved on the server.
        if commit is None or not FULL_COMMIT.match(entry.ref):
            raise fetch_error
        log.warning(
            "%s: Repo nicht erreichbar, nutze vorhandenen Commit %s.",
            entry.name,
            commit,
        )
    if commit is None:
        raise RepoError(
            f"ref {entry.ref!r} gibt es in {entry.repo} nicht "
            "(weder Branch noch Tag noch Commit)."
        )

    await git("checkout", "--quiet", "--force", "--detach", commit)
    # Drop leftovers and local edits so the code matches the commit; the
    # Python environments (.venv) stay to avoid a full reinstall per run.
    await git("clean", "-ffdxq", "-e", ".venv")
    return target, commit


async def prepare(
    config: Config, entry: EvaluationEntry, base_env: dict[str, str]
) -> Workspace:
    """Provide the code of ``entry`` for a run or a check."""
    if entry.path is not None:
        return Workspace(entry.path.resolve(), entry.project.resolve())

    target, commit = await checkout(config, entry, base_env)
    repo = (target / entry.subdir).resolve() if entry.subdir else target
    if not repo.is_relative_to(target) or not repo.is_dir():
        raise RepoError(
            f"subdir {entry.subdir!r} gibt es in Commit {commit} nicht."
        )
    return Workspace(repo, repo, commit)
