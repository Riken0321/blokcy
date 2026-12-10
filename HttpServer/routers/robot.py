"""BLE connection and robot control routes."""

def register(app, server):
    app.add_url_rule(
        "/api/ble_debug",
        view_func=server.ble_debug_events,
        methods=["GET", "DELETE"],
    )
    app.add_url_rule("/BLE_Refresh", view_func=server.BLE_Refresh, methods=["GET"])
    app.add_url_rule("/BLE_Connect", view_func=server.BLE_Connect, methods=["POST"])
    app.add_url_rule("/BLE_Disconnect", view_func=server.BLE_Disconnect, methods=["GET"])
    app.add_url_rule("/BLE_State", view_func=server.BLE_State, methods=["GET"])
    app.add_url_rule("/api/robot/reset", view_func=server.reset_robot, methods=["POST"])
    app.add_url_rule(
        "/api/robot/control_mode",
        view_func=server.control_mode,
        methods=["GET", "POST"],
    )
    app.add_url_rule(
        "/api/robot/global_speed",
        view_func=server.global_servo_speed,
        methods=["GET", "POST"],
    )
    app.add_url_rule(
        "/api/robot/servo_speed",
        view_func=server.slot_servo_speed,
        methods=["GET", "POST"],
    )
    app.add_url_rule("/api/robot/status", view_func=server.robot_status, methods=["GET"])
    app.add_url_rule("/api/piano/play", view_func=server.play_piano_note, methods=["POST"])
    app.add_url_rule(
        "/api/robot/battery_display",
        view_func=server.set_battery_display,
        methods=["POST"],
    )
    app.add_url_rule("/api/status", view_func=server.robot_status, methods=["GET"])
    app.add_url_rule("/api/ble/rename", view_func=server.rename_device, methods=["POST"])
    app.add_url_rule("/api/ble/diagnostics", view_func=server.ble_diagnostics, methods=["GET"])
    app.add_url_rule("/api/network", view_func=server.network_restart, methods=["POST"])
    app.add_url_rule("/api/network/login", view_func=server.network_login, methods=["POST"])
    app.add_url_rule("/api/agent/set", view_func=server.set_ai_agent, methods=["POST"])
