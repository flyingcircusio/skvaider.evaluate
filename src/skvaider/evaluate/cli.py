import argparse
import asyncio
import logging
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import cast

from pydantic import ValidationError
from sqlalchemy import create_engine

from . import models, runner
from . import web as web_module
from .config import Config
from .models import Run
from .repos import RepoError


class ConfigOptions:
    func: Callable
    config: Path
    evaluation: str

    def __contains__(self, key: str) -> bool: ...


# def tester(a = "ich bihn leer"):
#     def __repr__(self):
#         return a

#     def __callable__():
#         return "a"

# tester(a ="b")


def web(app_config: Config, args: ConfigOptions):
    web_module.main(app_config, args.config)


def db_upgrade(app_config: Config, args: ConfigOptions):
    models.upgrade(create_engine(app_config.database_url))
    print("Datenbank ist auf dem neuesten Stand.")


def check(app_config: Config, args: ConfigOptions):
    problems = asyncio.run(runner.check(app_config, args.evaluation))
    if problems:
        for problem in problems:
            print(f"FEHLER: {problem}")
        sys.exit(1)
    print(f"{args.evaluation}: Konfiguration, Manifest und uv sync in Ordnung.")


def run(app_config: Config, args: ConfigOptions):
    run_id = asyncio.run(runner.execute(app_config, args.evaluation))
    with runner.session_factory(app_config)() as session:
        stored = session.get_one(Run, run_id)
        print(format_run(stored))
        sys.exit(1 if stored.status == "error" else 0)


def format_run(run: Run) -> str:
    a = run.aggregate or {}
    lines = [
        (
            f"Lauf {run.id} ({run.evaluation.name}): {run.status}"
            f" in {run.duration_seconds or 0:.1f} s"
        ),
        (
            f"  Tests {a.get('total')} | success {a.get('success')}"
            f" | failure {a.get('failure')} | error {a.get('error')}"
        ),
        (
            f"  Latenz p50 {a.get('latency_p50_ms')} ms"
            f" | p95 {a.get('latency_p95_ms')} ms"
            f" | Tokens {a.get('tokens_in_total')} in"
            f" / {a.get('tokens_out_total')} out"
        ),
        f"  Modell {run.model} | testset {run.testset_hash}",
        f"  script {run.script_hash}",
    ]
    lines.extend(f"  FEHLER: {error}" for error in run.errors)
    return "\n".join(lines)


def main(default_config: str = "config.toml"):

    parser = argparse.ArgumentParser(
        prog="Skvaider Evaluate",
        description="Tools for evaluating AI models",
    )
    parser.add_argument("-c", "--config", default=default_config, type=Path)

    subparsers = parser.add_subparsers()
    subparsers.add_parser("web").set_defaults(func=web)
    subparsers.add_parser("serve", help="Dashboard starten").set_defaults(
        func=web
    )
    db = subparsers.add_parser("db").add_subparsers()
    db.add_parser("upgrade", help="Migrationen ausführen").set_defaults(
        func=db_upgrade
    )
    for name, func, text in [
        ("check", check, "Konfiguration und Kunden-Repo prüfen"),
        ("run", run, "Einen Lauf ausführen"),
    ]:
        command = subparsers.add_parser(name, help=text)
        command.add_argument("evaluation", help="Name aus runner.toml")
        command.set_defaults(func=func)

    args = cast(ConfigOptions, parser.parse_args())

    if "func" not in args:
        parser.print_usage()
        sys.exit(1)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("alembic").setLevel(logging.WARNING)
    try:
        config_data = tomllib.load(args.config.open("rb"))
        app_config = Config.model_validate(config_data)
        args.func(app_config, args)
    except KeyError as e:
        sys.exit(f"FEHLER: {e.args[0]}")
    except (OSError, RepoError, ValidationError, tomllib.TOMLDecodeError) as e:
        sys.exit(f"FEHLER: {e}")


def runner_main():
    main(default_config="runner.toml")


if __name__ == "__main__":
    runner_main()
