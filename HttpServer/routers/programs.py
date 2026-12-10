"""Blockly files, task control, shortcuts and cloud routes."""

from flask import jsonify, request

from HttpServer.mylib import blockly_programs


def blockly_program_list_api():
    try:
        return jsonify({"status": "success", "items": blockly_programs.list_programs()})
    except Exception as exc:
        print(f"Blockly program list failed: {exc}")
        return jsonify({"status": "failed", "message": str(exc), "items": []}), 500


def blockly_program_save_api():
    data = request.get_json(silent=True) or {}
    try:
        item = blockly_programs.save_program(
            data.get("name"),
            data.get("content"),
            overwrite=data.get("overwrite") is True,
        )
        return jsonify({"status": "success", "item": item})
    except FileExistsError:
        return jsonify({"status": "failed", "code": "exists", "message": "Blockly program already exists"}), 409
    except ValueError as exc:
        return jsonify({"status": "failed", "message": str(exc)}), 400
    except Exception as exc:
        print(f"Blockly program save failed: {exc}")
        return jsonify({"status": "failed", "message": str(exc)}), 500


def blockly_program_file_api():
    name = request.args.get("name")
    try:
        if request.method == "DELETE":
            blockly_programs.delete_program(name)
            return jsonify({"status": "success"})
        return jsonify({
            "status": "success",
            "name": blockly_programs.sanitize_filename(name),
            "content": blockly_programs.get_program(name),
        })
    except FileNotFoundError:
        return jsonify({"status": "failed", "message": "Blockly program not found"}), 404
    except ValueError as exc:
        return jsonify({"status": "failed", "message": str(exc)}), 400
    except Exception as exc:
        print(f"Blockly program file operation failed: {exc}")
        return jsonify({"status": "failed", "message": str(exc)}), 500


def register(app, server):
    app.add_url_rule("/RunPythonCode", view_func=server.RunPythonCode, methods=["POST"])
    app.add_url_rule("/api/pause", view_func=server.pause_task, methods=["POST", "GET"])
    app.add_url_rule("/api/resume", view_func=server.resume_task, methods=["POST", "GET"])
    app.add_url_rule("/api/stop", view_func=server.stop_task, methods=["POST", "GET"])
    app.add_url_rule("/api/input_key/press", view_func=server.input_key_press, methods=["POST"])
    app.add_url_rule(
        "/api/input_key/release",
        view_func=server.input_key_release,
        methods=["POST"],
    )
    app.add_url_rule("/api/input_key/clear", view_func=server.input_key_clear, methods=["POST"])
    app.add_url_rule(
        "/api/shortcut_actions",
        view_func=server.shortcut_actions_api,
        methods=["GET", "POST"],
    )
    app.add_url_rule(
        "/api/shortcut_actions/<shortcut_id>",
        view_func=server.shortcut_action_delete_api,
        methods=["DELETE"],
    )
    app.add_url_rule(
        "/api/shortcut_actions/stream",
        view_func=server.shortcut_actions_stream,
        methods=["GET"],
    )
    app.add_url_rule(
        "/api/shortcut_actions/confirm",
        view_func=server.shortcut_actions_confirm,
        methods=["POST"],
    )
    app.add_url_rule(
        "/api/shortcut_actions/trigger",
        view_func=server.shortcut_actions_trigger,
        methods=["POST"],
    )
    app.add_url_rule(
        "/api/blockly_program/list",
        view_func=blockly_program_list_api,
        methods=["GET"],
    )
    app.add_url_rule(
        "/api/blockly_program/save",
        view_func=blockly_program_save_api,
        methods=["POST"],
    )
    app.add_url_rule(
        "/api/blockly_program/file",
        view_func=blockly_program_file_api,
        methods=["GET", "DELETE"],
    )
    app.add_url_rule(
        "/api/cloud/auth/login",
        endpoint="cloud_auth_login",
        view_func=lambda: server.cloud_proxy("auth_login"),
        methods=["POST"],
    )
    app.add_url_rule(
        "/api/cloud/auth/me",
        endpoint="cloud_auth_me",
        view_func=lambda: server.cloud_proxy("auth_me"),
        methods=["GET"],
    )
    app.add_url_rule(
        "/api/cloud/auth/logout",
        endpoint="cloud_auth_logout",
        view_func=lambda: server.cloud_proxy("auth_logout"),
        methods=["POST"],
    )
    app.add_url_rule(
        "/api/cloud/blocky/list",
        endpoint="cloud_blocky_list",
        view_func=lambda: server.cloud_proxy("blocky_list"),
        methods=["GET"],
    )
    app.add_url_rule(
        "/api/cloud/blocky/save",
        endpoint="cloud_blocky_save",
        view_func=lambda: server.cloud_proxy("blocky_save"),
        methods=["POST"],
    )
    app.add_url_rule(
        "/api/cloud/blocky/delete",
        endpoint="cloud_blocky_delete",
        view_func=lambda: server.cloud_proxy("blocky_delete"),
        methods=["DELETE"],
    )
