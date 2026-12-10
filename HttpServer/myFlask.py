"""Assemble the Magos Flask application and start its HTTP server."""

import asyncio as asyncio
import logging
import os
import sys
import threading
import uuid

import requests as requests
from flask import Flask, jsonify

from HttpServer.access_log import (
    _access_logger,
    _configure_magos_access_logging,
    _register_magos_access_after_request,
)
from HttpServer.handlers.action_groups import ActionGroupHandlers
from HttpServer.handlers.frontend import FrontendHandlers
from HttpServer.handlers.licenses import LicenseHandlers
from HttpServer.handlers.lifecycle import ApplicationLifecycle
from HttpServer.handlers.music import MusicHandlers
from HttpServer.handlers.network import NetworkHandlers
from HttpServer.handlers.programs import ProgramHandlers, SlotMagosMap
from HttpServer.handlers.robot import RobotHandlers
from HttpServer.mylib import OTAService, data_paths, ui_prefs
from HttpServer.routers import register_routes
from HttpServer.services.ota_sessions import OtaSessions

try:
    from waitress import serve
except ModuleNotFoundError:
    serve = None

# The entry also exposes asyncio and requests for existing adapter hooks.
__all__ = ["FlaskApp", "SlotMagosMap", "asyncio", "requests"]

WAITRESS = serve is not None
SERVERLOG = True


class FlaskApp(
    ApplicationLifecycle,
    FrontendHandlers,
    NetworkHandlers,
    RobotHandlers,
    MusicHandlers,
    ActionGroupHandlers,
    ProgramHandlers,
    LicenseHandlers,
):
    """Assemble the feature handlers around one set of devices and runtime state."""

    current_script_path = os.path.abspath(__file__)
    current_dir = os.path.dirname(current_script_path)
    actions_group_path = os.path.join(current_dir, "actions_group")

    def __init__(
        self,
        _host="0.0.0.0",
        _port=5001,
        _debug=True,
        _threaded=True,
        *,
        serve=True,
        open_browser=None,
    ):
        self._init_music_manifest_runtime()
        self._host = _host
        self._port = int(_port)
        self._launch_id = uuid.uuid4().hex
        self._launch_guide_pending = False
        self._debug = _debug
        self._threaded = _threaded
        self._init_client_lifecycle()
        self._init_data()
        self._init_robot_runtime()
        self._init_ota_runtime()
        self._init_music_upload_runtime()
        self._init_music_sync_runtime()
        self._init_shortcut_actions_runtime()
        self._init_input_keys_runtime()
        self._init_license_runtime()
        self._bind_ble_callbacks()
        self._start_shortcut_listener()

        self.app = Flask(__name__)
        self._init_logging()
        self._configure_app(_debug)
        self._register_routes()
        self._start_client_janitor()

        if serve:
            self.run(open_browser=open_browser)

    def _init_data(self):
        if getattr(sys, "frozen", False):
            data_paths.migrate_legacy_beside_exe()
        # Seed the persistent folders before building the shared manifest.
        self._ensure_persistent_actions_dir_seeded()
        self._ensure_frozen_exe_music_manifest_seed()
        self.LoadActionGroup()

    def _init_logging(self):
        if SERVERLOG:
            log_dir = os.path.join(os.path.expanduser("~"), "magosServerLog")
            os.makedirs(log_dir, exist_ok=True)
            logging.basicConfig(
                level=logging.INFO,
                format="%(asctime)s - %(levelname)s - %(message)s",
                handlers=[
                    logging.FileHandler(os.path.join(log_dir, "app.log")),
                    logging.StreamHandler(),
                ],
            )
            self.logger = logging.getLogger(__name__)
        _configure_magos_access_logging()

    def _init_ota_runtime(self):
        self.ota_sessions = OtaSessions(
            OTAService.OTAService(self.BLE_worker), self._magos_by_slot, self.current_dir,
        )

    def _configure_app(self, IS_DEBUG):
        """基础设置"""
        self.app.config.update(
            DEBUG=IS_DEBUG, ENV="development", TEMPLATES_AUTO_RELOAD=True
        )
        _register_magos_access_after_request(self.app)

    def _register_routes(self):
        _access_logger.info("Register HTTP routes")
        self.app.before_request(self._tunnel_guard)
        self.app.errorhandler(self.handle_error)
        register_routes(self.app, self)
        print("DEBUG: Registered /api/robot/status and /api/status")

    def handle_error(self, e):
        if SERVERLOG:
            self.logger.error(f"服务器出现错误: {str(e)}")
            return jsonify({"error": "Interr server error"}), 500

    def run(self, open_browser=None):
        """Start Waitress/Flask HTTP server (blocking)."""
        url = ui_prefs.build_open_url(f"http://localhost:{self._port}", self._launch_id)
        self.testdefuntion()

        if open_browser is None:
            open_browser = not os.environ.get("NO_BROWSER")
        if open_browser:
            self._launch_guide_pending = True
            threading.Thread(
                target=self.open_broweser, args=(url,), daemon=True
            ).start()

        _access_logger.info("Server started %s", url)
        try:
            if not WAITRESS:
                self.app.run(
                    host=self._host,
                    port=self._port,
                    debug=self._debug,
                    threaded=self._threaded,
                )
            else:
                serve(self.app, host=self._host, port=self._port, threads=4)
        except KeyboardInterrupt:
            _access_logger.info("Server shutdown")
            self._cleanup_before_exit()
        except Exception as e:
            logging.error("Server error: %s", e)
            print("Server error:", str(e))
            input("按回车退出...")
