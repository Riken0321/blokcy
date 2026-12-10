"""Robot agent license import, lookup and removal."""

from flask import jsonify, request

from HttpServer.mylib.LicenseManager import AGENT_LICENSE_TARGETS, LicenseManager


class LicenseHandlers:
    """Robot agent license import, lookup and removal."""

    def _init_license_runtime(self):
        self.license_manager = None
        self._license_runtime_error = ""
        try:
            self.license_manager = LicenseManager(
                app_name="Magos", fallback_base_dir=self.current_dir
            )
        except Exception as e:
            self._license_runtime_error = str(e)
            self.license_manager = None

    def _license_status_fallback(self, status_text="failed"):
        return {
            "status": status_text,
            "licensed": False,
            "customer_name": "",
            "license_id": "",
            "expires_at": "",
            "entitlements": {"agents": []},
            "agent_access": {agent_id: False for agent_id in AGENT_LICENSE_TARGETS},
            "items": [],
        }

    def license_status_api(self):
        if not getattr(self, "license_manager", None):
            payload = self._license_status_fallback(status_text="failed")
            payload["code"] = "license_runtime_unavailable"
            payload["message"] = self._license_runtime_error or "License runtime unavailable"
            return jsonify(payload), 503
        try:
            payload = self.license_manager.status()
            return jsonify(payload)
        except Exception as e:
            payload = self._license_status_fallback(status_text="failed")
            payload["code"] = "license_status_failed"
            payload["message"] = str(e)
            return jsonify(payload), 500

    def license_import_api(self):
        if not getattr(self, "license_manager", None):
            return (
                jsonify(
                    {
                        "status": "failed",
                        "code": "license_runtime_unavailable",
                        "message": self._license_runtime_error or "License runtime unavailable",
                    }
                ),
                503,
            )
        license_file = request.files.get("license_file")
        if not license_file:
            return (
                jsonify(
                    {
                        "status": "failed",
                        "code": "invalid_format",
                        "message": "Missing license_file",
                    }
                ),
                400,
            )
        filename = str(license_file.filename or "").strip()
        if not filename:
            return (
                jsonify(
                    {
                        "status": "failed",
                        "code": "invalid_format",
                        "message": "Empty filename",
                    }
                ),
                400,
            )
        try:
            blob = license_file.read()
            ok, code, message, imported = self.license_manager.import_license_blob(
                filename, blob
            )
            if not ok:
                return (
                    jsonify({"status": "failed", "code": code, "message": message}),
                    400,
                )
            payload = self.license_manager.status()
            payload["message"] = "License imported"
            payload["imported"] = imported
            return jsonify(payload)
        except Exception as e:
            return (
                jsonify(
                    {
                        "status": "failed",
                        "code": "license_import_failed",
                        "message": str(e),
                    }
                ),
                500,
            )

    def license_list_api(self):
        if not getattr(self, "license_manager", None):
            return (
                jsonify(
                    {
                        "status": "failed",
                        "code": "license_runtime_unavailable",
                        "message": self._license_runtime_error or "License runtime unavailable",
                        "items": [],
                    }
                ),
                503,
            )
        try:
            return jsonify(
                {
                    "status": "success",
                    "items": self.license_manager.list_licenses(),
                    "store_dir": self.license_manager.store_dir,
                }
            )
        except Exception as e:
            return (
                jsonify(
                    {
                        "status": "failed",
                        "code": "license_list_failed",
                        "message": str(e),
                        "items": [],
                    }
                ),
                500,
            )

    def license_delete_api(self, license_id):
        if not getattr(self, "license_manager", None):
            return (
                jsonify(
                    {
                        "status": "failed",
                        "code": "license_runtime_unavailable",
                        "message": self._license_runtime_error or "License runtime unavailable",
                    }
                ),
                503,
            )
        target = str(license_id or "").strip()
        if not target:
            return (
                jsonify(
                    {
                        "status": "failed",
                        "code": "invalid_format",
                        "message": "license_id is required",
                    }
                ),
                400,
            )
        try:
            deleted = self.license_manager.delete_license(target)
            if not deleted:
                return (
                    jsonify(
                        {
                            "status": "failed",
                            "code": "not_found",
                            "message": "License not found",
                        }
                    ),
                    404,
                )
            payload = self.license_manager.status()
            payload["message"] = "License deleted"
            payload["deleted"] = target
            return jsonify(payload)
        except Exception as e:
            return (
                jsonify(
                    {
                        "status": "failed",
                        "code": "license_delete_failed",
                        "message": str(e),
                    }
                ),
                500,
            )
