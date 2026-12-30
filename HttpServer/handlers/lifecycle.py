"""Browser sessions, launch, shutdown and cleanup."""

import asyncio
import logging
import os
import threading
import time
import webbrowser
from urllib.parse import urljoin

import requests
from flask import jsonify, request

from HttpServer.access_log import _access_logger
from HttpServer.services.instance_handoff import retire_older_instances


class ApplicationLifecycle:
    """Browser sessions, launch, shutdown and cleanup."""

    def _init_client_lifecycle(self):
        self._shutdown_lock = threading.Lock()
        self._shutdown_scheduled = False
        self._shutdown_generation = 0
        self._being_replaced = False
        self._client_lock = threading.Lock()
        self._client_sessions = {}
        self._browser_clients_seen = False
        self._client_stale_sec = 25.0
        self._client_shutdown_grace_sec = 5.0
        self._client_janitor_sec = 5.0
        self._shutdown_on_idle = False

    def _is_local_shutdown_request(self):
        remote = str(request.remote_addr or "").strip().lower()
        if remote in {"", "127.0.0.1", "::1", "localhost"}:
            return True
        if remote.startswith("::ffff:127.0.0.1"):
            return True
        return False

    def _cleanup_before_exit(self):
        camera = getattr(self, "lan_camera", None)
        if camera is not None:
            camera.stop()
        manager = getattr(self, "_local_tunnel", None)
        if manager is not None:
            try:
                manager.stop()
            except Exception:
                pass
        try:
            self.task_manager.stop_task()
        except Exception:
            pass
        listener = getattr(self, "shortcut_listener", None)
        if listener:
            try:
                listener.stop()
            except Exception:
                pass
        input_tracker = getattr(self, "input_key_tracker", None)
        if input_tracker:
            try:
                input_tracker.stop()
            except Exception:
                pass
        for slot, mag in (getattr(self, "_magos_by_slot", None) or {}).items():
            worker = getattr(mag, "BLE_worker", None)
            if not worker or not getattr(worker, "loop", None):
                continue
            try:
                if worker.is_connected():
                    future = asyncio.run_coroutine_threadsafe(
                        worker.disconnect(), worker.loop
                    )
                    future.result(timeout=5)
            except Exception as exc:
                print(f"BLE disconnect on shutdown slot {slot}: {exc}")

    def request_shutdown(self, delay_sec=5.0, *, replacing=False):
        with self._shutdown_lock:
            if self._being_replaced or (self._shutdown_scheduled and not replacing):
                return False
            self._being_replaced = replacing
            self._shutdown_scheduled = True
            self._shutdown_generation += 1
            generation = self._shutdown_generation

        def _exit_worker():
            if delay_sec > 0:
                time.sleep(delay_sec)
            with self._shutdown_lock:
                if generation != self._shutdown_generation:
                    return
                self._shutdown_scheduled = False
            try:
                _access_logger.info("Application shutdown requested")
                self._cleanup_before_exit()
            except Exception as exc:
                logging.error("Shutdown cleanup error: %s", exc)
            os._exit(0)

        threading.Thread(target=_exit_worker, daemon=True).start()
        return True

    def cancel_shutdown(self):
        with self._shutdown_lock:
            if self._being_replaced:
                return False
            self._shutdown_generation += 1
            self._shutdown_scheduled = False
        return True

    def app_shutdown(self):
        if not self._is_local_shutdown_request():
            return jsonify({"status": "failed", "message": "Local requests only"}), 403
        target = request.headers.get("X-Magos-Replace")
        if target:
            if request.method != "POST" or target != self._launch_id:
                return jsonify(status="failed", message="Different launch"), 409
            accepted = self.request_shutdown(0.2, replacing=True)
        else:
            accepted = self.request_shutdown()
        return jsonify(
            {
                "status": "success",
                "message": "Shutting down" if accepted else "Shutdown already scheduled",
            }
        )

    def app_shutdown_cancel(self):
        if not self._is_local_shutdown_request():
            return jsonify({"status": "failed", "message": "Local requests only"}), 403
        self.cancel_shutdown()
        return jsonify({"status": "success", "message": "Shutdown cancelled"})

    def _parse_client_epoch(self, raw, default=0):
        try:
            return int(raw)
        except (TypeError, ValueError):
            return default

    def _parse_client_session_id(self, raw):
        sid = str(raw or "").strip()
        return sid if sid else ""

    def _prune_stale_sessions_unlocked(self, max_age=None):
        if max_age is None:
            max_age = self._client_stale_sec
        now = time.time()
        stale_keys = [
            sid
            for sid, (ts, _epoch) in self._client_sessions.items()
            if now - ts > max_age
        ]
        for sid in stale_keys:
            self._client_sessions.pop(sid, None)
        return len(stale_keys)

    def _active_session_count(self):
        with self._client_lock:
            self._prune_stale_sessions_unlocked()
            return len(self._client_sessions)

    def _schedule_shutdown_if_no_clients(self, delay_sec=None):
        if delay_sec is None:
            delay_sec = self._client_shutdown_grace_sec
        with self._client_lock:
            self._prune_stale_sessions_unlocked()
            if not self._browser_clients_seen or self._client_sessions:
                return False

        with self._shutdown_lock:
            if self._shutdown_scheduled:
                return False
            self._shutdown_scheduled = True
            self._shutdown_generation += 1
            generation = self._shutdown_generation

        def _exit_worker():
            if delay_sec > 0:
                time.sleep(delay_sec)
            with self._shutdown_lock:
                if generation != self._shutdown_generation:
                    return
                self._shutdown_scheduled = False
            with self._client_lock:
                self._prune_stale_sessions_unlocked()
                if self._client_sessions:
                    return
            try:
                _access_logger.info("Application shutdown: no active browser clients")
                self._cleanup_before_exit()
            except Exception as exc:
                logging.error("Shutdown cleanup error: %s", exc)
            os._exit(0)

        threading.Thread(target=_exit_worker, daemon=True).start()
        return True

    def _start_client_janitor(self):
        def _loop():
            while True:
                try:
                    time.sleep(self._client_janitor_sec)
                    with self._client_lock:
                        self._prune_stale_sessions_unlocked()
                        should_schedule = (
                            self._shutdown_on_idle
                            and self._browser_clients_seen
                            and not self._client_sessions
                        )
                    if should_schedule:
                        self._schedule_shutdown_if_no_clients()
                except Exception as exc:
                    logging.error("Client janitor error: %s", exc)

        threading.Thread(target=_loop, daemon=True).start()

    def client_ping(self):
        if not self._is_local_shutdown_request():
            return jsonify({"status": "failed", "message": "Local requests only"}), 403
        data = request.get_json(silent=True) or {}
        session_id = self._parse_client_session_id(
            data.get("session_id") or request.args.get("session_id")
        )
        epoch = self._parse_client_epoch(
            data.get("epoch") if "epoch" in data else request.args.get("epoch")
        )
        if not session_id:
            return jsonify({"status": "failed", "message": "Missing session_id"}), 400
        now = time.time()
        with self._client_lock:
            _ts, stored_epoch = self._client_sessions.get(session_id, (0.0, 0))
            if epoch < stored_epoch:
                active = len(self._client_sessions)
                return jsonify({"status": "ignored", "active": active})
            self._client_sessions[session_id] = (now, epoch)
            self._browser_clients_seen = True
            active = len(self._client_sessions)
        self.cancel_shutdown()
        return jsonify({"status": "success", "active": active})

    def client_leave(self):
        if not self._is_local_shutdown_request():
            return jsonify({"status": "failed", "message": "Local requests only"}), 403
        session_id = self._parse_client_session_id(request.args.get("session_id"))
        epoch = self._parse_client_epoch(request.args.get("epoch"))
        if not session_id:
            return jsonify({"status": "failed", "message": "Missing session_id"}), 400
        with self._client_lock:
            _ts, stored_epoch = self._client_sessions.get(session_id, (0.0, 0))
            if session_id in self._client_sessions and epoch < stored_epoch:
                active = len(self._client_sessions)
                return jsonify({"status": "ignored", "active": active})
            self._client_sessions.pop(session_id, None)
            self._prune_stale_sessions_unlocked()
            active = len(self._client_sessions)
        if active == 0:
            self._schedule_shutdown_if_no_clients()
        return jsonify({"status": "success", "active": active})

    def testdefuntion(self):
        # self.magos.set_robot_server(0, 0)
        # self.magos.set_robot_server(1, 15)
        # self.magos.set_robot_server(2, 30)
        # self.magos.set_robot_server(3, 45)
        # self.magos.set_robot_server(4, 60)
        # self.magos.set_robot_server(5, 75)
        # self.magos.set_robot_server(6, 90)
        pass

    def test_connection(self):
        return {"status": "success", "message": "Backend is online!"}

    def _open_browser_when_ready(self, url, open_browser=True):
        """Only navigate once this specific launch answers on its own port."""
        deadline = time.monotonic() + 15
        with requests.Session() as client:
            client.trust_env = False
            while time.monotonic() < deadline:
                try:
                    response = client.get(urljoin(url, "/api/build-info"), timeout=0.75, allow_redirects=False)
                    if response.status_code == 200 and response.headers.get("X-Magos-Launch") == self._launch_id:
                        if open_browser and not webbrowser.open_new_tab(url):
                            _access_logger.error("Browser did not open %s", url)
                            return
                        retire_older_instances()
                        return
                except requests.RequestException:
                    pass
                time.sleep(0.1)
        _access_logger.error("Timed out waiting for the current Magos launch at %s", url)
