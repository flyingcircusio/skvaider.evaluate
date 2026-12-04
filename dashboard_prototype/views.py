import html
import sqlite3
from urllib.parse import quote

from pyramid.response import Response
from pyramid.view import view_config
from sqlalchemy.exc import SQLAlchemyError

try:
    from .logic_service import EvaluationLogicService
except ImportError:
    from logic_service import EvaluationLogicService

DB_ERRORS = (RuntimeError, sqlite3.Error, SQLAlchemyError, OSError)
RUN_BADGES = {"completed": "success", "error": "danger"}
CASE_BADGES = {
    "success": "success",
    "failure": "warning",
    "error": "danger",
    "unknown": "secondary",
}
_service = None


def get_service():
    global _service
    if _service is None:
        _service = EvaluationLogicService()
    return _service


def _message(err):
    return str(err.args[0]) if err.args else str(err)


def _guard(call):
    try:
        return call(), None
    except (KeyError, ValueError) as err:
        return None, (404, _message(err))
    except DB_ERRORS as err:
        status = 503 if isinstance(err, FileNotFoundError) else 500
        return None, (status, f"Datenbankfehler: {_message(err)}")


def _fail(request, status, message):
    request.response.status = status
    return {"error": message}


def _evaluations_from_runs(runs):
    groups = {}
    for run in runs:
        groups.setdefault(run.get("evaluation_id"), []).append(run)
    result = []
    for key, items in groups.items():
        last = items[0]
        result.append(
            {
                "id": key,
                "name": last.get("evaluation"),
                "testset_hash": last.get("testset_hash"),
                "run_count": len(items),
                "case_count": sum(r["aggregate"]["total"] for r in items),
                "last_run": {
                    "id": last["id"],
                    "status": last.get("status"),
                    "started_at": last.get("started_at"),
                },
            }
        )
    return sorted(result, key=lambda e: str(e["name"]))


def _evaluations():
    service = get_service()
    if hasattr(service, "list_evaluations"):
        return service.list_evaluations()
    return _evaluations_from_runs(service.list_runs())


def _filtered_runs(params):
    run_id = (params.get("run_id") or "").strip()
    testset = (
        params.get("testset_hash") or params.get("evaluation") or ""
    ).strip()
    runs = get_service().list_runs(testset or None)
    if run_id:
        runs = [r for r in runs if str(r["id"]).startswith(run_id)]
    return runs


def _e(value):
    if value is None or value == "":
        return "–"
    return html.escape(str(value))


def _int(value):
    if value is None:
        return "–"
    return f"{int(value):,}".replace(",", ".")


def _ms(value):
    if value is None:
        return "–"
    return f"{value:,.0f} ms".replace(",", ".")


def _sec(value):
    if value is None:
        return "–"
    return (
        f"{value:,.1f} s".replace(",", "X").replace(".", ",").replace("X", ".")
    )


def _pct(value):
    if value is None:
        return "–"
    return f"{value * 100:.0f} %"


def _badge(status, table):
    color = table.get(status, "secondary")
    return f'<span class="badge text-bg-{color}">{_e(status)}</span>'


def _html(body, status=200):
    return Response(
        body=body.encode("utf-8"),
        status=status,
        content_type="text/html",
        charset="utf-8",
    )


def _html_error(status, message):
    return _html(
        '<div class="alert alert-danger mb-0" role="alert">'
        f"<strong>Fehler {status}:</strong> {_e(message)}</div>",
        status,
    )


def _evaluation_row(ev):
    last = ev.get("last_run") or {}
    key = quote(str(ev["id"]), safe="")
    return (
        f'<tr hx-get="/partials/runs?testset_hash={key}" hx-target="#runs" hx-swap="innerHTML">'
        f"<td>{_e(ev.get('name'))}</td>"
        f'<td class="font-monospace small">{_e(str(ev.get("testset_hash") or "")[:12])}</td>'
        f'<td class="text-end">{_int(ev.get("run_count"))}</td>'
        f'<td class="text-end">{_int(ev.get("case_count"))}</td>'
        f"<td>{_badge(last.get('status'), RUN_BADGES)} "
        f'<span class="small text-muted">{_e(last.get("started_at"))}</span></td>'
        "</tr>"
    )


def _run_row(run):
    agg = run["aggregate"]
    rid = str(run["id"])
    return (
        f'<tr hx-get="/partials/runs/{quote(rid, safe="")}" hx-target="#detail" hx-swap="innerHTML">'
        f'<td class="font-monospace small" title="{_e(rid)}">{_e(rid[:8])}</td>'
        f"<td>{_e(run.get('evaluation'))}</td>"
        f"<td>{_badge(run.get('status'), RUN_BADGES)}</td>"
        f'<td class="small">{_e(run.get("started_at"))}</td>'
        f'<td class="text-end">{_int(agg["total"])}</td>'
        f'<td class="text-end small text-nowrap">{_int(agg["success"])} / {_int(agg["failure"])} / {_int(agg["error"])}</td>'
        f'<td class="text-end">{_pct(agg["pass_rate"])}</td>'
        f'<td class="text-end small text-nowrap">{_ms(agg["latency_p50_ms"])} / {_ms(agg["latency_p95_ms"])}</td>'
        f'<td class="text-end">{_int(agg["tokens_total"])}</td>'
        "</tr>"
    )


def _case_row(case):
    error = ""
    if case.get("fehler"):
        error = f'<div class="text-danger small text-break">{_e(case["fehler"])}</div>'
    return (
        "<tr>"
        f'<td class="font-monospace small">{_e(case.get("id"))}</td>'
        f'<td class="small">{_e(case.get("grundtyp"))}</td>'
        f'<td class="text-break" style="min-width: 220px;">{_e(case.get("frage"))}</td>'
        f'<td class="text-break text-muted">{_e(case.get("sollantwort"))}</td>'
        f'<td class="text-break" style="min-width: 260px;">{_e(case.get("istantwort"))}</td>'
        f'<td class="text-center">{_e(case.get("pruefung"))}</td>'
        f"<td>{_badge(case.get('status'), CASE_BADGES)}{error}</td>"
        f'<td class="text-end small">{_ms(case.get("laufzeit_ms"))}</td>'
        f'<td class="text-end small">{_int(case.get("token_verbrauch"))}</td>'
        "</tr>"
    )


def _card(title, value, sub):
    return (
        '<div class="col-md-4"><div class="card h-100"><div class="card-body">'
        f'<div class="small text-uppercase text-muted">{title}</div>'
        f'<div class="fs-3 fw-bold">{value}</div>'
        f'<div class="small text-muted">{sub}</div>'
        "</div></div></div>"
    )


def _detail_html(run):
    agg = run["aggregate"]
    errors = ""
    if run.get("errors"):
        items = "".join(f"<li>{_e(x)}</li>" for x in run["errors"])
        errors = (
            '<div class="alert alert-warning">'
            f"<strong>Technische Fehler in diesem Run:</strong><ul class='mb-0'>{items}</ul></div>"
        )
    cards = (
        '<div class="row g-3 mb-3">'
        + _card(
            "Gesamt-Tokenverbrauch",
            _int(agg["tokens_total"]),
            f"{_int(agg['total'])} Fälle",
        )
        + _card(
            "Laufzeit (Summe)",
            _sec(run.get("duration_seconds")),
            f"Latenz p50 {_ms(agg['latency_p50_ms'])} · p95 {_ms(agg['latency_p95_ms'])}",
        )
        + _card(
            "Ergebnis",
            _pct(agg["pass_rate"]),
            f"{_int(agg['success'])} success · {_int(agg['failure'])} failure · {_int(agg['error'])} error",
        )
        + "</div>"
    )
    rows = "".join(_case_row(c) for c in run.get("case_results", []))
    if not rows:
        rows = '<tr><td colspan="9" class="text-center text-muted">Keine Einzelergebnisse.</td></tr>'
    table = (
        '<div class="table-responsive"><table class="table table-sm align-middle">'
        '<thead class="table-light"><tr>'
        "<th>ID</th><th>Grundtyp</th><th>Frage</th><th>Sollantwort</th><th>Istantwort</th>"
        '<th class="text-center">Prüfung</th><th>Status</th>'
        '<th class="text-end">Laufzeit</th><th class="text-end">Tokens</th>'
        f"</tr></thead><tbody>{rows}</tbody></table></div>"
    )
    head = (
        '<div class="d-flex flex-wrap align-items-center gap-2 mb-3">'
        f'<span class="font-monospace">{_e(run["id"])}</span>'
        f"{_badge(run.get('status'), RUN_BADGES)}"
        f'<span class="text-muted">{_e(run.get("evaluation"))}</span>'
        f'<span class="small text-muted">{_e(run.get("started_at"))}</span></div>'
    )
    return head + errors + cards + table


@view_config(route_name="evaluations", request_method="GET", renderer="json")
def evaluations_view(request):
    data, err = _guard(_evaluations)
    if err:
        return _fail(request, *err)
    return {"count": len(data), "evaluations": data}


@view_config(route_name="runs", request_method="GET", renderer="json")
def runs_view(request):
    data, err = _guard(lambda: _filtered_runs(request.params))
    if err:
        return _fail(request, *err)
    return {"count": len(data), "runs": data}


@view_config(route_name="run_detail", request_method="GET", renderer="json")
def run_detail_view(request):
    run_id = request.matchdict.get("run_id")
    data, err = _guard(lambda: get_service().get_run(run_id))
    if err:
        return _fail(request, *err)
    return data


@view_config(route_name="partial_evaluations", request_method="GET")
def evaluations_partial(request):
    data, err = _guard(_evaluations)
    if err:
        return _html_error(*err)
    if not data:
        return _html(
            '<p class="text-muted mb-0">Keine Evaluationen gefunden.</p>'
        )
    rows = "".join(_evaluation_row(ev) for ev in data)
    return _html(
        '<div class="table-responsive"><table class="table table-hover align-middle mb-0">'
        '<thead class="table-light"><tr><th>Evaluation</th><th>Testset-Hash</th>'
        '<th class="text-end">Runs</th><th class="text-end">Fälle</th><th>Letzter Run</th></tr></thead>'
        f"<tbody>{rows}</tbody></table></div>"
        '<div class="small text-muted mt-2">Klick auf eine Zeile filtert die Run-Historie.</div>'
    )


@view_config(route_name="partial_runs", request_method="GET")
def runs_partial(request):
    data, err = _guard(lambda: _filtered_runs(request.params))
    if err and err[0] == 404:
        data, err = [], None
    if err:
        return _html_error(*err)
    if not data:
        return _html('<p class="text-muted mb-0">Keine Runs gefunden.</p>')
    rows = "".join(_run_row(r) for r in data)
    return _html(
        f'<div class="small text-muted mb-2">{len(data)} Runs</div>'
        '<div class="table-responsive"><table class="table table-hover align-middle mb-0">'
        '<thead class="table-light"><tr><th>Run-ID</th><th>Evaluation</th><th>Status</th><th>Start</th>'
        '<th class="text-end text-nowrap">Fälle</th><th class="text-end text-nowrap">ok / failure / error</th>'
        '<th class="text-end text-nowrap">Erfolg</th><th class="text-end text-nowrap">Latenz p50 / p95</th>'
        '<th class="text-end text-nowrap">Tokens</th></tr></thead>'
        f"<tbody>{rows}</tbody></table></div>"
    )


@view_config(route_name="partial_run_detail", request_method="GET")
def run_detail_partial(request):
    run_id = request.matchdict.get("run_id")
    data, err = _guard(lambda: get_service().get_run(run_id))
    if err:
        return _html_error(*err)
    return _html(_detail_html(data))
