def includeme(config):
    config.add_static_view("static", "static", cache_max_age=3600)
    config.add_route("home", "/")
    config.add_route("clicked", "/clicked")
    config.add_route("evaluation", "/evaluation/{name}")
    config.add_route("evaluation_runs", "/evaluation/{name}/runs")
    config.add_route("start_run", "/evaluation/{name}/run")
    config.add_route("run", "/run/{id:\\d+}")
