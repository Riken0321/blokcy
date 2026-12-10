"""Compact access logs for the Flask host and its handlers."""

import logging
import sys

from flask import request


_access_logger = logging.getLogger("magos.access")
_access_logger_configured = False


def _configure_magos_access_logging():
    """One-line English access log; hide Werkzeug default access spam."""
    global _access_logger_configured
    if _access_logger_configured:
        return
    _access_logger.setLevel(logging.INFO)
    _access_logger.propagate = False
    if not _access_logger.handlers:
        _h = logging.StreamHandler(sys.stderr)
        _h.setFormatter(
            logging.Formatter("%(asctime)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
        )
        _access_logger.addHandler(_h)
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    _access_logger_configured = True


def _access_line_for_request(method: str, path: str):
    """Return English summary, or None to skip."""
    m = (method or "GET").upper()
    p = path or ""
    if m == "GET" and p == "/favicon.ico":
        return None
    if m == "GET" and p.startswith("/static/"):
        if p.startswith("/static/bundle.js"):
            return "Load frontend bundle"
        if p == "/static/data.json" or p.endswith("/data.json"):
            return "Load app data JSON"
        return None
    key = (m, p)
    exact = {
        ("GET", "/"): "Load main page",
        ("GET", "/to_shudu"): "Open Sudoku page",
        ("GET", "/to_habcam"): "Open HAB camera page",
        ("GET", "/to_data"): "Open data manager page",
        ("GET", "/api/music_data"): "Read music catalog",
        ("GET", "/api/shortcut_actions"): "List shortcut actions",
        ("GET", "/api/license/status"): "Read license status",
        ("GET", "/api/license/list"): "List licenses",
        ("GET", "/api/shortcut_actions/stream"): "Open shortcut event stream",
        ("GET", "/api/status"): "Poll robot status",
        ("GET", "/api/robot/status"): "Poll robot status",
        ("GET", "/api/test_connection"): "Ping backend",
        ("GET", "/api/ota/stream"): "Open OTA progress stream",
        ("GET", "/api/ota/status"): "Read OTA status",
        ("GET", "/api/music_upload/stream"): "Open music upload stream",
        ("GET", "/BLE_Refresh"): "Scan BLE devices",
        ("GET", "/BLE_Disconnect"): "Disconnect BLE",
        ("GET", "/BLE_State"): "Read BLE state",
        ("POST", "/BLE_Connect"): "Connect BLE device",
        ("POST", "/RunPythonCode"): "Run Blockly program",
        ("POST", "/api/pause"): "Pause task",
        ("POST", "/api/resume"): "Resume task",
        ("POST", "/api/stop"): "Stop task",
        ("POST", "/api/robot/reset"): "Reset robot",
        ("GET", "/api/robot/control_mode"): "Read control mode lock",
        ("POST", "/api/robot/control_mode"): "Switch control mode",
        ("GET", "/api/robot/global_speed"): "Read global servo speed",
        ("POST", "/api/robot/global_speed"): "Set global servo speed",
        ("GET", "/api/robot/servo_speed"): "Read slot servo speed",
        ("POST", "/api/robot/servo_speed"): "Set slot servo speed",
        ("POST", "/api/upload_music"): "Upload music",
        ("POST", "/api/play_music"): "Play music",
        ("POST", "/api/piano/play"): "Play piano notes",
        ("POST", "/api/pause_music"): "Pause music",
        ("POST", "/api/delete_music"): "Delete music",
        ("POST", "/api/music/sync_now"): "Sync music list",
        ("POST", "/api/action_group/execute"): "Execute action sequence",
        ("POST", "/api/action_group/unlock"): "Unlock servos",
        ("POST", "/api/cloud_update"): "Cloud firmware update",
        ("POST", "/ota/local_upload"): "Local OTA upload",
        ("POST", "/VoicePlay"): "Voice play",
    }
    if key in exact:
        return exact[key]
    if p.startswith("/api/"):
        tail = p.removeprefix("/api/").strip("/").replace("/", " ")
        return f"API {m} {tail}".strip()
    return f"HTTP {m} {p}".strip()


def _register_magos_access_after_request(app):
    @app.after_request
    def _magos_access_after_request_impl(response):
        try:
            line = _access_line_for_request(request.method, request.path)
            if line:
                _access_logger.info(line)
        except Exception:
            pass
        return response
