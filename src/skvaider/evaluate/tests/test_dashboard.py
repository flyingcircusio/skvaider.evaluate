import asyncio
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool
from webtest import TestApp

from skvaider.evaluate.runner import execute
from skvaider.evaluate.tests.test_runner import EXAMPLES, make_config
from skvaider.evaluate.views import dashboard
from skvaider.evaluate.web import make_app


@pytest.fixture
def config(tmp_path: Path):
    return make_config(
        tmp_path,
        dummy=EXAMPLES / "dummy_eval",
        broken=EXAMPLES / "broken_eval",
    )


@pytest.fixture
def app(config, tmp_path: Path):
    engine = create_engine(config.database_url, poolclass=NullPool)
    yield TestApp(make_app(config, tmp_path / "runner.toml", dbengine=engine))
    engine.dispose()


def test_home_lists_registered_evaluations(app):
    page = app.get("/")
    assert "dummy" in page.text
    assert "broken" in page.text
    assert "noch kein Lauf" in page.text


def test_runs_are_visible_on_all_pages(app, config):
    dummy_run = asyncio.run(execute(config, "dummy"))
    broken_run = asyncio.run(execute(config, "broken"))

    home = app.get("/")
    assert "60%" in home.text  # 3 of 5 dummy cases succeed

    runs = app.get("/evaluation/dummy/runs")
    assert f"#{dummy_run}" in runs.text
    assert "completed" in runs.text

    detail = app.get(f"/run/{dummy_run}")
    assert "rechnung-0004" in detail.text
    assert "2026-02-01" in detail.text  # expected value in details

    broken = app.get(f"/run/{broken_run}")
    assert "results.jsonl Zeile 2" in broken.text
    assert "Absichtlicher Abbruch" in broken.text  # runner.log


def test_start_button_spawns_runner(app, tmp_path: Path, monkeypatch):
    started = []
    monkeypatch.setattr(
        dashboard.subprocess, "Popen", lambda args, **kw: started.append(args)
    )

    page = app.get("/evaluation/dummy")
    assert "Lauf starten" in page.text
    response = app.post("/evaluation/dummy/run")

    assert response.text == "Lauf gestartet."
    assert started[0][-4:] == [
        "-c",
        str((tmp_path / "runner.toml").resolve()),
        "run",
        "dummy",
    ]


def test_unknown_pages_are_404(app):
    app.get("/evaluation/gibtsnicht", status=404)
    app.get("/run/999", status=404)
