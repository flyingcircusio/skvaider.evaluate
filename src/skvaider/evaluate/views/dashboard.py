import json
import subprocess
import sys

from pyramid.httpexceptions import HTTPNotFound
from pyramid.view import view_config
from sqlalchemy import select

from ..config import Config
from ..models import Evaluation, Run
from ..runner import LOG_FILE

TEMPLATES = "skvaider.evaluate:templates/"


def app_config(request) -> Config:
    return request.registry.settings["skvaider.config"]


def find_evaluation(request, name: str) -> Evaluation | None:
    return request.dbsession.scalar(
        select(Evaluation).where(Evaluation.name == name)
    )


def success_rate(run: Run | None) -> str:
    if run is None or not run.aggregate or not run.aggregate["total"]:
        return "–"
    rate = run.aggregate["success"] / run.aggregate["total"]
    return f"{rate:.0%}"


@view_config(route_name="home", renderer=TEMPLATES + "home.pt")
def home(request):
    rows = []
    for entry in app_config(request).evaluations:
        evaluation = find_evaluation(request, entry.name)
        last_run = (
            evaluation.runs[0] if evaluation and evaluation.runs else None
        )
        rows.append(
            {"entry": entry, "last": last_run, "rate": success_rate(last_run)}
        )
    return {"rows": rows}


@view_config(route_name="evaluation", renderer=TEMPLATES + "evaluation.pt")
def evaluation(request):
    name = request.matchdict["name"]
    entry = next(
        (e for e in app_config(request).evaluations if e.name == name), None
    )
    if entry is None:
        raise HTTPNotFound()
    return {"entry": entry, "evaluation": find_evaluation(request, name)}


@view_config(route_name="evaluation_runs", renderer=TEMPLATES + "runs.pt")
def evaluation_runs(request):
    evaluation = find_evaluation(request, request.matchdict["name"])
    return {"runs": evaluation.runs if evaluation else []}


@view_config(route_name="start_run", request_method="POST", renderer="string")
def start_run(request):
    """Start ``runner run`` as a separate process and return immediately."""
    name = request.matchdict["name"]
    config_path = request.registry.settings["skvaider.config_path"]
    subprocess.Popen(
        [
            sys.executable,
            "-c",
            "from skvaider.evaluate.cli import runner_main; runner_main()",
            "-c",
            str(config_path),
            "run",
            name,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return "Lauf gestartet."


@view_config(route_name="run", renderer=TEMPLATES + "run.pt")
def run_detail(request):
    run = request.dbsession.get(Run, int(request.matchdict["id"]))
    if run is None:
        raise HTTPNotFound()
    log_path = app_config(request).effective_runs_dir / str(run.id) / LOG_FILE
    log = (
        log_path.read_text(encoding="utf-8", errors="replace")
        if log_path.exists()
        else ""
    )
    return {"run": run, "log": log, "rate": success_rate(run), "json": pretty}


def pretty(data: object) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False)
