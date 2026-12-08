import sys
from pathlib import Path
from wsgiref.simple_server import WSGIServer, make_server

from pyramid.config import Configurator

from .config import Config


class Server(WSGIServer):
    # On Windows SO_REUSEADDR lets a second server silently share the port,
    # and requests may keep going to an old instance with old configuration.
    allow_reuse_address = sys.platform != "win32"


def make_app(app_config: Config, config_path: Path, **settings):
    with Configurator(settings=settings) as config:
        settings = config.get_settings()
        settings["skvaider.config"] = app_config
        # Used by the dashboard to start runs with the same configuration.
        settings["skvaider.config_path"] = config_path.resolve()
        config.include("pyramid_chameleon")
        config.include(".models")
        config.include(".routes")
        config.scan()
        return config.make_wsgi_app()


def main(app_config: Config, config_path: Path):
    app = make_app(app_config, config_path)
    server = make_server(
        app_config.server.host, app_config.server.port, app, server_class=Server
    )
    print(
        f"Dashboard: http://{app_config.server.host}:{app_config.server.port}/"
    )
    server.serve_forever()
