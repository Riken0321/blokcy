"""Local tunnel administration, network setup and the Blockly cloud proxy."""

import os
import threading
import time

import requests
from flask import Response, jsonify, redirect, request

from HttpServer.mylib import tunnel


CLOUD_PROXY_TIMEOUT_SECONDS = 30
CLOUD_PROXY_BASE_URL = os.environ.get("MAGOS_AI_BASE", "https://magos-hk.cenjiawen.com").rstrip("/")
CLOUD_PROXY_UPSTREAM_PATHS = {
    "auth_login": "/api/auth/login",
    "auth_me": "/api/auth/me",
    "auth_logout": "/api/auth/logout",
    "blocky_list": "/api/blocky/list",
    "blocky_save": "/api/blocky/save",
    "blocky_delete": "/api/blocky/delete",
}


class NetworkHandlers:
    """Local tunnel administration, network setup and the Blockly cloud proxy."""

    def _is_tunnel_request(self):
        return tunnel.is_tunnel_request(
            request.headers.get("Host"), request.headers.get("X-Forwarded-Host")
        )

    def _tunnel_guard(self):
        if not self._is_tunnel_request():
            return None
        if request.method in ("GET", "HEAD") and request.path == "/":
            return redirect("/to_habcam", code=302)
        if not tunnel.is_allowed_tunnel_route(request.method, request.path):
            return (
                jsonify(
                    {
                        "status": "failed",
                        "code": "tunnel_forbidden",
                        "message": "Not available through remote tunnel",
                    }
                ),
                403,
            )
        return None

    def _tunnel_manager(self):
        manager = getattr(self, "_local_tunnel", None)
        if manager is None:
            manager = tunnel.LocalTunnelManager(getattr(self, "_port", 5500))
            self._local_tunnel = manager
        return manager

    def _tunnel_admin_denied(self):
        if self._is_tunnel_request() or not self._is_local_shutdown_request():
            return (
                jsonify({"status": "failed", "code": "tunnel_forbidden", "message": "Local requests only"}),
                403,
            )
        return None

    def tunnel_start(self):
        denied = self._tunnel_admin_denied()
        if denied:
            return denied
        try:
            info = self._tunnel_manager().start()
        except tunnel.TunnelError as exc:
            return (
                jsonify({"status": "failed", "code": exc.code, "message": exc.message}),
                exc.http_status,
            )
        return jsonify({"status": "success", **info})

    def tunnel_status(self):
        denied = self._tunnel_admin_denied()
        if denied:
            return denied
        return jsonify({"status": "success", **self._tunnel_manager().status()})

    def tunnel_stop(self):
        denied = self._tunnel_admin_denied()
        if denied:
            return denied
        was_running = self._tunnel_manager().stop()
        return jsonify({"status": "success", "stopped": was_running})

    def network_restart(self):
        """API to trigger network restart"""
        try:
            data = request.get_json()
            if not data or data.get("action") != "restart":
                return jsonify({"ok": False, "error": "invalid action"}), 400

            # Trigger background task
            threading.Thread(target=self._restart_network_background, daemon=True).start()

            return jsonify({"ok": True, "action": "restart", "message": "network restart triggered"}), 200
        except Exception as e:
            return jsonify({"ok": False, "error": f"restart failed: {str(e)}"}), 500

    def _restart_network_background(self):
        """Background task to trigger Robot WIFI reset via BLE"""
        try:
            print("[Network] Triggering Robot WIFI Reset via BLE...")
            # Wait a bit to ensure the response is sent
            time.sleep(0.5)

            if self.magos:
                success = self.magos.wifi_reset()
                if success:
                    print("[Network] BLE command sent successfully.")
                else:
                    print("[Network] Failed to send BLE command (BLE_worker not ready).")
            else:
                print("[Network] Magos instance not found.")

        except Exception as e:
            print(f"[Network] Background task failed: {e}")

    def network_login(self):
        """
        POST /api/network/login
        Handle network authentication requests.
        """
        try:
            # 1. JSON Parsing Check
            if not request.is_json:
                return jsonify({"ok": False, "action": "login", "error": "invalid json"}), 400

            data = request.get_json()
            if not data:
                return jsonify({"ok": False, "action": "login", "error": "invalid json"}), 400

            # 2. Action Check
            if data.get("action") != "login":
                return jsonify({"ok": False, "action": "login", "error": "invalid action"}), 400

            # 3. Parameter Presence Check
            account = data.get("account")
            password = data.get("password")

            if not isinstance(account, str) or not account:
                return jsonify({"ok": False, "action": "login", "error": "account must be 1~32 bytes"}), 400

            if not isinstance(password, str) or not password:
                return jsonify({"ok": False, "action": "login", "error": "password must be 6~63 bytes"}), 400

            # 4. Length Check (UTF-8 Bytes)
            account_bytes = len(account.encode('utf-8'))
            password_bytes = len(password.encode('utf-8'))

            if not (1 <= account_bytes <= 32):
                return jsonify({"ok": False, "action": "login", "error": "account must be 1~32 bytes"}), 400

            if not (6 <= password_bytes <= 63):
                return jsonify({"ok": False, "action": "login", "error": "password must be 6~63 bytes"}), 400

            # 5. Business Logic (Placeholder)
            # Log securely (mask password)
            masked_account = account[:2] + "***" + account[-2:] if len(account) > 4 else account
            print(f"[Network] Login request received. Account: {masked_account}, PwdLen: {password_bytes}")

            # Trigger background task
            threading.Thread(
                target=self._network_login_background,
                args=(account, password),
                daemon=True
            ).start()

            # 6. Response
            return jsonify({
                "ok": True,
                "action": "login",
                "message": "login accepted",
                "account": masked_account
            }), 200

        except Exception as e:
            self.logger.error(f"Network login error: {str(e)}")
            return jsonify({"ok": False, "action": "login", "error": f"login failed: {str(e)}"}), 500

    def _network_login_background(self, account, password):
        """Background task for network login"""
        try:
            # Simulate network delay
            time.sleep(1)
            print(f"[Network] Sending WiFi credentials to Robot via BLE...")

            if self.magos:
                success = self.magos.send_wifi_config(account, password)
                if success:
                    print(f"[Network] WiFi config sent successfully for {account[:2]}***")
                else:
                    print(f"[Network] Failed to send WiFi config (BLE not ready)")
            else:
                print(f"[Network] Magos instance not found")

        except Exception as e:
            print(f"[Network] Background login failed: {e}")

    def cloud_proxy(self, operation):
        """Forward the small, explicit Blockly cloud API surface on the same origin."""
        upstream_path = CLOUD_PROXY_UPSTREAM_PATHS.get(operation)
        if not upstream_path:
            return jsonify({"status": "failed", "message": "Unknown cloud operation"}), 404

        authorization = str(request.headers.get("Authorization") or "").strip()
        if operation != "auth_login" and not authorization:
            return jsonify({"status": "failed", "message": "Authorization required"}), 401

        headers = {"Accept": "application/json"}
        if authorization:
            headers["Authorization"] = authorization
        json_body = request.get_json(silent=True) if request.is_json else None
        try:
            upstream = requests.request(
                request.method,
                f"{CLOUD_PROXY_BASE_URL}{upstream_path}",
                headers=headers,
                params=request.args,
                json=json_body,
                timeout=CLOUD_PROXY_TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            self.logger.warning("Cloud proxy %s failed: %s", operation, type(exc).__name__)
            return jsonify({"status": "failed", "message": "Cloud service unavailable"}), 502

        content_type = upstream.headers.get("Content-Type", "application/json")
        return Response(upstream.content, status=upstream.status_code, content_type=content_type)
