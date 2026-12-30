"""App lifecycle, frontend pages, preferences, licensing and tunnel routes."""

from HttpServer.mylib import ui_prefs
from HttpServer.mylib.rehab_lan import LanCamera


def register(app, server):
    server.lan_camera = LanCamera()
    app.add_url_rule("/api/rehab/lan", view_func=server.manage_lan_camera, methods=["POST", "DELETE"])
    app.add_url_rule("/favicon.ico", view_func=server.serve_favicon, methods=["GET"])
    app.add_url_rule("/api/tunnel/start", view_func=server.tunnel_start, methods=["POST"])
    app.add_url_rule("/api/tunnel/status", view_func=server.tunnel_status, methods=["GET"])
    app.add_url_rule("/api/tunnel/stop", view_func=server.tunnel_stop, methods=["POST"])
    app.add_url_rule("/bundle.js", view_func=server.serve_frontend_bundle, methods=["GET"])
    app.add_url_rule("/action", view_func=server.action_index, methods=["GET"])
    app.add_url_rule("/static/action.html", endpoint="legacy_action", redirect_to="/action")
    app.add_url_rule("/api/build-info", view_func=server.build_info, methods=["GET"])
    for rule in ("/models/<path:filename>", "/static/models/<path:filename>"):
        app.add_url_rule(rule, view_func=server.serve_frontend_model, methods=["GET"])
    app.add_url_rule(
        "/static/data.json",
        endpoint="canonical_static_data_json",
        view_func=server.serve_canonical_data_json,
        methods=["GET"],
    )
    app.add_url_rule("/", view_func=server.index)
    app.add_url_rule(
        ui_prefs.LAUNCH_OPEN_PATH,
        view_func=server.open_from_process,
        methods=["GET"],
    )
    app.add_url_rule("/to_shudu", view_func=server.sudu, methods=["GET"])
    app.add_url_rule("/to_habcam", view_func=server.habcam, methods=["GET"])
    app.add_url_rule("/to_data", view_func=server.data, methods=["GET"])
    app.add_url_rule("/api/test_connection", view_func=server.test_connection, methods=["GET"])
    app.add_url_rule("/api/ui_prefs", view_func=server.ui_prefs_api, methods=["GET", "PUT"])
    app.add_url_rule("/api/manual", view_func=server.serve_manual, methods=["GET"])
    app.add_url_rule("/api/app/shutdown", view_func=server.app_shutdown, methods=["POST", "GET"])
    app.add_url_rule(
        "/api/app/shutdown/cancel",
        view_func=server.app_shutdown_cancel,
        methods=["POST", "GET"],
    )
    app.add_url_rule("/api/app/client/ping", view_func=server.client_ping, methods=["POST", "GET"])
    app.add_url_rule(
        "/api/app/client/leave",
        view_func=server.client_leave,
        methods=["POST", "GET"],
    )
    app.add_url_rule("/api/license/status", view_func=server.license_status_api, methods=["GET"])
    app.add_url_rule("/api/license/import", view_func=server.license_import_api, methods=["POST"])
    app.add_url_rule("/api/license/list", view_func=server.license_list_api, methods=["GET"])
    app.add_url_rule(
        "/api/license/<license_id>",
        view_func=server.license_delete_api,
        methods=["DELETE"],
    )
