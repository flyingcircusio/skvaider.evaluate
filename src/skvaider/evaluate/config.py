import re
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator, model_validator

# Transports a runner may fetch customer code over. Plain http:// and git://
# are unauthenticated and unencrypted: anyone in between could swap the code
# the runner executes. Local repositories use file://.
REPO_SCHEMES = ("https", "ssh", "file")
# scp-like SSH syntax, e.g. git@github.com:org/repo.git
SCP_LIKE = re.compile(r"^[\w.+-]+@[\w.-]+:(?!//)")
# Checkout directories are named after the evaluation.
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class Config(BaseModel):
    server: ServerConfig
    directory: Path
    # Base directory for run output; defaults to <directory>/runs.
    runs_dir: Path | None = None
    # Optional allowlist: if set, every ``repo`` must start with one of
    # these prefixes, e.g. "https://git.example.com/evals/".
    allowed_repos: list[str] = []
    # Upper limit for one git operation (fetch, checkout, ...).
    git_timeout_seconds: int = Field(default=300, gt=0)
    evaluations: list[EvaluationEntry] = []

    @model_validator(mode="after")
    def _names_are_unique(self) -> Config:
        names = [entry.name for entry in self.evaluations]
        twice = sorted({name for name in names if names.count(name) > 1})
        if twice:
            raise ValueError(
                "Evaluationen mehrfach eingetragen: " + ", ".join(twice)
            )
        return self

    @model_validator(mode="after")
    def _repos_are_allowed(self) -> Config:
        if not self.allowed_repos:
            return self
        for entry in self.evaluations:
            if entry.repo and not entry.repo.startswith(
                tuple(self.allowed_repos)
            ):
                raise ValueError(
                    f"Evaluation {entry.name!r}: Repository {entry.repo} "
                    "ist nicht in allowed_repos freigegeben."
                )
        return self

    @property
    def database_url(self) -> str:
        return f"sqlite+pysqlite:///{self.directory!s}/evaluate.sqlite3"

    @property
    def effective_runs_dir(self) -> Path:
        return self.runs_dir or self.directory / "runs"

    @property
    def repos_dir(self) -> Path:
        """Where the runner keeps its checkouts of registered repos."""
        return self.directory / "repos"

    def evaluation(self, name: str) -> EvaluationEntry:
        for entry in self.evaluations:
            if entry.name == name:
                return entry
        raise KeyError(f"Evaluation {name!r} ist nicht in der Konfiguration.")


class ServerConfig(BaseModel):
    host: str
    port: int


class EvaluationEntry(BaseModel):
    """One registered evaluation.

    The code comes either from a local directory (``path``, for development)
    or, like a GitHub/Forgejo action, from a Git repository pinned to a ref
    (``repo`` + ``ref``, optionally ``subdir`` inside it). The runner clones
    such a repo itself and records the resolved commit with every run.
    """

    name: str
    path: Path | None = None
    repo: str | None = None
    # Branch, tag or commit; resolved to a commit at the start of every run.
    ref: str | None = None
    # Directory inside the repo that holds the manifest.
    subdir: str | None = None
    # Manifest file inside the repo; lets one repo hold several variants.
    manifest: str = "eval.toml"
    # Python project whose environment runs the program. By default the
    # customer repo itself, so every repo brings its own pyproject.toml and
    # uv.lock and stays separate from the runner and from other repos. Set
    # it only for programs that deliberately share another project's
    # environment.
    python_project: Path | None = None

    @field_validator("repo")
    @classmethod
    def _check_repo(cls, repo: str | None) -> str | None:
        if repo is None:
            return None
        if SCP_LIKE.match(repo):
            return repo
        parts = urlsplit(repo)
        if parts.scheme not in REPO_SCHEMES:
            raise ValueError(
                f"repo {repo!r}: erlaubt sind https://, ssh://, "
                "git@host:pfad und file://."
            )
        if parts.password is not None:
            raise ValueError(
                "repo darf keine Zugangsdaten enthalten. Private Repos über "
                "SSH-Schlüssel oder den Git-Credential-Helper des "
                "Runner-Benutzers anbinden."
            )
        return repo

    @field_validator("ref")
    @classmethod
    def _check_ref(cls, ref: str | None) -> str | None:
        # A leading dash would reach git as an option.
        if ref is not None and (not ref.strip() or ref.startswith("-")):
            raise ValueError(f"ref {ref!r} ist ungültig.")
        return ref

    @field_validator("subdir")
    @classmethod
    def _check_subdir(cls, subdir: str | None) -> str | None:
        if subdir is None:
            return None
        parts = PurePosixPath(subdir.replace("\\", "/")).parts
        if not parts or parts[0] == "/" or ".." in parts or ":" in subdir:
            raise ValueError(
                f"subdir {subdir!r} muss ein relativer Pfad im Repo sein."
            )
        return "/".join(parts)

    @model_validator(mode="after")
    def _one_source(self) -> EvaluationEntry:
        if (self.path is None) == (self.repo is None):
            raise ValueError(
                f"Evaluation {self.name!r}: genau eines von path oder repo "
                "angeben."
            )
        if self.repo is None:
            if self.ref is not None or self.subdir is not None:
                raise ValueError(
                    f"Evaluation {self.name!r}: ref und subdir gibt es nur "
                    "zusammen mit repo."
                )
            return self
        if self.ref is None:
            raise ValueError(
                f"Evaluation {self.name!r}: repo braucht ein ref "
                "(Branch, Tag oder Commit)."
            )
        if self.python_project is not None:
            raise ValueError(
                f"Evaluation {self.name!r}: python_project gibt es nur "
                "zusammen mit path."
            )
        if not SAFE_NAME.match(self.name):
            raise ValueError(
                f"Evaluation {self.name!r}: Namen mit repo dürfen nur "
                "Buchstaben, Ziffern, '.', '_' und '-' enthalten."
            )
        return self

    @property
    def source(self) -> str:
        """Human-readable origin of the code, for the dashboard."""
        if self.repo is None:
            return str(self.path)
        text = f"{self.repo}@{self.ref}"
        return f"{text} ({self.subdir})" if self.subdir else text

    @property
    def project(self) -> Path:
        """Python project of a ``path`` evaluation."""
        project = self.python_project or self.path
        if project is None:
            raise ValueError(
                f"Evaluation {self.name!r} kommt aus einem Repo; ihr Projekt "
                "steht erst nach dem Checkout fest."
            )
        return project
