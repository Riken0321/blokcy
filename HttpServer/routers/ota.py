"""HTTP and event-stream handlers for firmware updates."""

import json

from flask import Response, jsonify, request
from werkzeug.utils import secure_filename

from HttpServer.services.ota_sessions import OtaStartError


def _start_error_response(error, slot):
    payload = {"status": "error", "message": str(error)}
    if error.reason == "save_failed":
        payload.update(session_id=error.session_id, slot=slot)
        return jsonify(payload), 500
    if error.reason == "disconnected":
        payload["slot"] = slot
    return jsonify(payload), 409


def register(app, server):
    def cloud_update():
        payload = request.get_json(silent=True) or {}
        force_update = bool(payload.get("force_update"))
        slot = server._normalize_robot_slot(payload.get("slot"), "A")
        try:
            session_id = server.ota_sessions.start_cloud(slot, force_update)
        except OtaStartError as error:
            return _start_error_response(error, slot)
        return jsonify(status="starting", message="Cloud OTA started", session_id=session_id, slot=slot)

    def local_upload():
        slot = server._normalize_robot_slot(request.form.get("slot"), "A")
        upload_file = request.files.get("file")
        if not upload_file or not upload_file.filename:
            return jsonify(status="error", message="Missing .bin file"), 400
        filename = secure_filename(upload_file.filename)
        if not filename.lower().endswith(".bin"):
            return jsonify(status="error", message="Only .bin is supported"), 400

        try:
            session_id = server.ota_sessions.start_local(slot, filename, upload_file.save)
        except OtaStartError as error:
            return _start_error_response(error, slot)
        return jsonify(status="starting", message="Local OTA started", session_id=session_id, slot=slot)

    def ota_stream():
        session_id = (request.args.get("session_id") or "").strip()

        def event_stream():
            for event in server.ota_sessions.progress_events(session_id):
                if event is None:
                    yield ": keep-alive\n\n"
                else:
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

        return Response(
            event_stream(),
            mimetype="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    def ota_status():
        return jsonify(server.ota_sessions.snapshot())

    app.add_url_rule("/api/cloud_update", view_func=cloud_update, methods=["POST"])
    app.add_url_rule("/ota/local_upload", view_func=local_upload, methods=["POST"])
    app.add_url_rule("/api/ota/stream", view_func=ota_stream, methods=["GET"])
    app.add_url_rule("/api/ota/status", view_func=ota_status, methods=["GET"])
