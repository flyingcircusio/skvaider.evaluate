from pyramid.view import view_config


@view_config(
    route_name="clicked", renderer="skvaider.evaluate:templates/clicked.pt"
)
def clicked(request):
    return {}
