"""Register Magos HTTP routes by feature."""

from HttpServer.routers import actions, music, ota, programs, robot, system


def register_routes(app, server):
    system.register(app, server)
    robot.register(app, server)
    music.register(app, server)
    actions.register(app, server)
    programs.register(app, server)
    ota.register(app, server)
    app.add_url_rule("/<path:filename>", view_func=server.serve_frontend_asset, methods=["GET"])
