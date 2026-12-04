import os
from wsgiref.simple_server import make_server

from pyramid.config import Configurator
from pyramid.response import FileResponse

try:
    from . import views
except ImportError:
    import views

HERE = os.path.dirname(os.path.abspath(__file__))


def index_view(request):
    return FileResponse(os.path.join(HERE, "index.html"), request=request)


def create_app():
    with Configurator() as config:
        config.add_route("home", "/")
        config.add_view(index_view, route_name="home", request_method="GET")

        config.add_route("evaluations", "/api/evaluations")
        config.add_route("runs", "/api/runs")
        config.add_route("run_detail", "/api/runs/{run_id}")

        config.add_route("partial_evaluations", "/partials/evaluations")
        config.add_route("partial_runs", "/partials/runs")
        config.add_route("partial_run_detail", "/partials/runs/{run_id}")

        config.scan(views)

        return config.make_wsgi_app()


if __name__ == "__main__":
    app = create_app()
    server = make_server("0.0.0.0", 8080, app)
    print("Pyramid server running on http://0.0.0.0:8080")
    server.serve_forever()
