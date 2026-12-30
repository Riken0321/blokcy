"""BLE worker setup, slot connections, discovery and diagnostics."""

import asyncio
import importlib.metadata
import logging
import platform
import re
import sys
import threading
import time

from flask import jsonify, request

from HttpServer.mylib import BLE, ble_debug
from HttpServer.services import ble_connection


async def _load_radios():
    from winrt.windows.devices.radios import Radio

    radios = await Radio.get_radios_async()
    return [
        {
            "name": str(getattr(radio, "name", "")),
            "kind": str(getattr(radio, "kind", "")),
            "state": str(getattr(radio, "state", "")),
        }
        for radio in radios
    ]


def _radio_diagnostics() -> dict:
    result = {"available": False, "entries": [], "error": ""}
    if platform.system().lower() != "windows":
        return result
    try:
        try:
            entries = asyncio.run(_load_radios())
        except RuntimeError:
            loop = asyncio.new_event_loop()
            try:
                entries = loop.run_until_complete(_load_radios())
            finally:
                loop.close()
        result.update(available=True, entries=entries)
    except Exception as exc:
        result["error"] = str(exc)
    return result


class BluetoothHandlers:
    """Maintain a BLE worker for each slot and keep the legacy A-slot aliases."""

    ROBOT_SLOTS = tuple("ABCDEFGH")

    # Upper bound for Flask to wait for BLE discovery and connection.
    BLE_CONNECT_TIMEOUT_SEC = 15

    def BLE_init_(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        data_json_path = self._music_data_json_path()
        self._ble_handles.clear()
        self._ble_workers.clear()
        for s in self.ROBOT_SLOTS:
            handle = BLE.BLEController(
                data_json_path=data_json_path,
                slot_id=s,
                manifest_lock=self._music_manifest_lock,
            )
            worker = BLE.BLEWorker(handle, self.loop)
            self._ble_handles[s] = handle
            self._ble_workers[s] = worker
        self.BLE_Handle = self._ble_handles.get("A")
        self.BLE_worker = self._ble_workers.get("A")

    def _bind_ble_callbacks(self):
        handles = getattr(self, "_ble_handles", None)
        if handles:
            for slot_id, h in handles.items():
                if h is not None:
                    h.music_update_callback = (
                        lambda payload, _slot=slot_id: self._on_ble_music_update(_slot, payload)
                    )
        elif getattr(self, "BLE_Handle", None):
            self.BLE_Handle.music_update_callback = (
                lambda payload: self._on_ble_music_update("A", payload)
            )

    def _normalize_robot_slot(self, raw, default="A"):
        s = str(raw or default).strip().upper()
        return s if s in self.ROBOT_SLOTS else default

    def _unique_robot_slots(self, values) -> list[str]:
        """Drop unknown and repeated slots while retaining the requested order."""
        slots = []
        for value in values:
            slot = self._normalize_robot_slot(value, "")
            if slot and slot not in slots:
                slots.append(slot)
        return slots

    def BLE_State(self):
        if self.magos.BLE_worker.is_connected():
            return ["True"]
        return ["False"]

    def _scan_records(self, devices):
        """Both Bleak objects and cached dictionaries can be returned by a scan."""
        records = []
        for device in devices or ():
            if isinstance(device, dict):
                name = device.get("name")
                address = device.get("address")
                rssi = device.get("rssi")
            else:
                name = getattr(device, "name", "")
                address = getattr(device, "address", "")
                rssi = getattr(device, "rssi", None)

            name = str(name or "").strip()
            if not name or self._is_mac_address_text(name):
                continue
            try:
                rssi = int(rssi) if rssi is not None else None
            except (TypeError, ValueError):
                rssi = None
            records.append({
                "address": str(address or "").strip().upper() or name,
                "name": name,
                "display_name": name,
                "rssi": rssi,
            })
        return records

    def BLE_Refresh(self):
        """Refresh BLE device list."""
        try:
            if not self.BLE_worker or not self.BLE_worker.loop:
                print("ERROR: BLE_worker or loop not initialized")
                return self._ble_error_response("ble_unavailable", "BLE system not ready")

            worker = self.magos.BLE_worker
            future = asyncio.run_coroutine_threadsafe(worker.scan(), worker.loop)
            records = self._scan_records(future.result(timeout=8))
            self._ble_last_error = {}
            return jsonify(records)
        except TimeoutError:
            logging.getLogger(__name__).error("BLE scan timed out")
            return self._ble_error_response(
                "scan_timeout",
                "Scan timed out",
                504,
                stage="scan",
            )
        except Exception as e:
            code, message, http_status = self._map_ble_exception(
                e, default_code="ble_scan_failed"
            )
            logger = getattr(self, "logger", logging.getLogger(__name__))
            logger.exception("BLE_Refresh failed")
            return self._ble_error_response(
                code,
                message,
                http_status,
                detail=str(e),
                stage="scan",
            )

    def _connection_request(self):
        """Older clients send only the device name or address as plain text."""
        payload = request.get_json(silent=True)
        selected = request.data.decode("utf-8").strip() if request.data else ""
        if not isinstance(payload, dict):
            target = {"address": selected, "name": selected} if selected else {}
            return "A", target, ""

        slot = self._normalize_robot_slot(payload.get("slot") or "A", "")
        target = {
            "address": str(payload.get("address") or "").strip(),
            "name": str(payload.get("name") or "").strip(),
        }
        return slot, target, str(payload.get("display_name") or "").strip()

    def BLE_Connect(self):
        """Bind one slot and keep the legacy string-list response for older clients."""
        print("DEBUG: BLE_Connect called (Sync mode)")
        try:
            slot, target, display_name = self._connection_request()
            if not slot:
                return self._ble_error_response(
                    "invalid_slot", "Invalid robot slot", 400, stage="connect"
                )
            print(f"DEBUG: Connecting slot={slot} target={target}")
            if not target.get("address") and not target.get("name"):
                print("错误：没有选中蓝牙设备")
                return ["False"]

            robot = self._magos_by_slot.get(slot)
            worker = robot.BLE_worker if robot else None
            if not worker or not worker.loop:
                print("ERROR: BLE_worker or loop not initialized")
                return self._ble_error_response(
                    "ble_unavailable", "BLE system not ready", 500, stage="connect"
                )

            future = asyncio.run_coroutine_threadsafe(worker.connect(target), worker.loop)
            connected = future.result(timeout=self.BLE_CONNECT_TIMEOUT_SEC)
            # Accept True and numeric 1, but never a non-empty string such as "False".
            if connected != 1:
                print("连接失败")
                return ["False"]

            print("连接成功")
            self._ble_last_error = {}
            self.slot_bindings[slot] = ble_connection.device_binding(
                worker.ble_handle, target, display_name
            )
            ble_connection.configure_after_connect(
                worker,
                slot,
                enter_blockly=self._send_blockly_mode_after_connect,
                begin_music_sync=self._begin_music_sync_session,
            )
            return ["True"]
        except TimeoutError:
            print("ERROR: BLE_Connect timed out")
            return self._ble_error_response(
                "connect_timeout",
                "Connection timed out",
                504,
                stage="connect",
            )
        except Exception as e:
            logger = getattr(self, "logger", logging.getLogger(__name__))
            logger.exception("BLE_Connect failed")
            self._ble_last_error = {
                "code": "ble_connect_failed",
                "message": str(e),
                "detail": str(e),
                "stage": "connect",
                "at": time.time(),
                "http_status": 500,
            }
            return ["False"]

    def BLE_Disconnect(self):
        """BLE设备断开连接"""
        print("DEBUG: BLE_Disconnect called (Sync mode)")
        try:
            slot = self._normalize_robot_slot(request.args.get("slot") or "A", "")
            if not slot:
                return jsonify({"error": "Invalid robot slot"}), 400
            mag = self._magos_by_slot.get(slot)
            worker = mag.BLE_worker if mag else None
            if not worker or not worker.loop:
                print("ERROR: BLE_worker or loop not initialized")
                return jsonify({"error": "BLE system not ready"}), 500

            future = asyncio.run_coroutine_threadsafe(
                worker.disconnect(),
                worker.loop
            )

            future.result(timeout=5)

            if worker.is_connected():
                return ["False"]
            self.slot_bindings[slot] = {}
            return ["True"]
        except TimeoutError:
            print("ERROR: BLE_Disconnect timed out")
            return jsonify({"error": "Disconnect timed out"}), 504
        except Exception as e:
            print("发生错误", e)
            import traceback
            traceback.print_exc()
            return ["False"]

    def rename_device(self):
        """修改指定机位的蓝牙设备名称。只使用该槽自己的 BLE，不回落到 A。"""
        try:
            data = request.get_json(silent=True) or {}
            if "new_name" not in data:
                return jsonify({"status": "failed", "message": "Missing 'new_name' parameter"}), 400

            new_name = str(data["new_name"]).strip()
            if not new_name:
                return jsonify({"status": "failed", "message": "New name cannot be empty"}), 400

            if len(new_name.encode('utf-8')) > 20:
                return jsonify({"status": "failed", "message": "Name too long (max 20 bytes)"}), 400

            raw_slot = data.get("slot")
            if raw_slot is None:
                raw_slot = data.get("Slot", data.get("slot_id"))
            slot = self._normalize_robot_slot(raw_slot, "")
            if not slot:
                return jsonify({
                    "status": "failed",
                    "code": "invalid_slot",
                    "message": "Missing or invalid slot",
                }), 400

            by_slot = getattr(self, "_magos_by_slot", None) or {}
            mag = by_slot.get(slot)
            worker = getattr(mag, "BLE_worker", None) if mag else None
            if not mag or not worker:
                return jsonify({
                    "status": "failed",
                    "code": "slot_not_available",
                    "slot": slot,
                    "message": f"Slot {slot} is not available",
                }), 400

            if not worker.is_connected():
                return jsonify({
                    "status": "failed",
                    "code": "slot_not_connected",
                    "slot": slot,
                    "message": f"Slot {slot} is not connected",
                }), 400

            if not worker.loop:
                return jsonify(status="failed", slot=slot, message="BLE loop not ready"), 500

            future = asyncio.run_coroutine_threadsafe(
                worker.set_name(new_name),
                worker.loop,
            )
            result = future.result(timeout=5)

            if result:
                return jsonify({
                    "status": "success",
                    "message": f"Device renamed to {new_name}",
                    "new_name": new_name,
                    "slot": slot,
                })
            return jsonify({
                "status": "failed",
                "slot": slot,
                "message": "Failed to write device name",
            }), 500

        except TimeoutError:
            return jsonify({"status": "failed", "message": "Rename operation timed out"}), 504
        except Exception as e:
            print(f"Rename device failed: {e}")
            return jsonify({"status": "failed", "message": str(e)}), 500

    def ble_diagnostics(self):
        """Return BLE runtime diagnostics for packaged troubleshooting."""
        diagnostics = {
            "platform": {
                "system": platform.system(),
                "release": platform.release(),
                "version": platform.version(),
                "machine": platform.machine(),
            },
            "python": {
                "version": sys.version,
                "executable": sys.executable,
            },
            "bleak": {
                "version": None,
                "import_ok": False,
                "error": "",
            },
            "winrt": {},
            "radio": {},
            "scan_cache": {
                "size": 0,
                "preview": [],
            },
            "last_error": dict(getattr(self, "_ble_last_error", {})),
        }

        try:
            diagnostics["bleak"]["version"] = importlib.metadata.version("bleak")
            importlib.import_module("bleak")
            diagnostics["bleak"]["import_ok"] = True
        except Exception as e:
            diagnostics["bleak"]["error"] = str(e)

        winrt_modules = [
            "winrt.windows.devices.bluetooth",
            "winrt.windows.devices.bluetooth.advertisement",
            "winrt.windows.devices.enumeration",
            "winrt.windows.devices.radios",
            "winrt.windows.foundation",
            "winrt.windows.storage.streams",
        ]
        for module_name in winrt_modules:
            try:
                importlib.import_module(module_name)
                diagnostics["winrt"][module_name] = {"ok": True}
            except Exception as e:
                diagnostics["winrt"][module_name] = {"ok": False, "error": str(e)}

        try:
            cached = self.BLE_Handle.get_last_scan_records()
            diagnostics["scan_cache"]["size"] = len(cached)
            diagnostics["scan_cache"]["preview"] = cached[:5]
        except Exception as e:
            diagnostics["scan_cache"]["error"] = str(e)

        diagnostics["radio"] = _radio_diagnostics()
        return jsonify(diagnostics)

    def ble_debug_events(self):
        if request.method == "DELETE":
            response = jsonify({"cursor": ble_debug.clear()})
        else:
            after = request.args.get("after", default=0, type=int)
            response = jsonify(ble_debug.snapshot(max(0, after or 0)))
        response.headers["Cache-Control"] = "no-store"
        return response

    def _ble_error_response(self, code, message, http_status=500, detail=None, stage="scan"):
        payload = {
            "code": str(code or "ble_error"),
            "error": str(message or "BLE operation failed"),
        }
        if detail:
            payload["detail"] = str(detail)
        self._ble_last_error = {
            "code": payload["code"],
            "message": payload["error"],
            "detail": payload.get("detail"),
            "stage": str(stage),
            "at": time.time(),
            "http_status": int(http_status),
        }
        return jsonify(payload), http_status

    def _map_ble_exception(self, error, default_code="ble_scan_failed"):
        if isinstance(error, TimeoutError):
            return ("scan_timeout", "Bluetooth scan timed out", 504)

        text = f"{type(error).__name__}: {error}".lower()
        if isinstance(error, ModuleNotFoundError) or "no module named" in text:
            return ("ble_unavailable", "Bluetooth runtime dependency missing", 500)
        if "permission" in text or "denied" in text or "access" in text:
            return ("permission_denied", "Bluetooth permission denied", 403)
        if "bluetooth" in text and (
            "off" in text or "disabled" in text or "unavailable" in text
        ):
            return ("adapter_off", "Bluetooth adapter is off or unavailable", 503)
        if "winrt" in text and ("not found" in text or "missing" in text):
            return ("ble_unavailable", "Bluetooth runtime dependency missing", 500)
        return (default_code, "Bluetooth operation failed", 500)

    @staticmethod
    def _is_mac_address_text(text: str) -> bool:
        return bool(re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", str(text or "").strip(), re.IGNORECASE))

    @staticmethod
    def _send_blockly_mode_after_connect(worker, slot):
        """Enter Blockly mode after the caller has allowed the BLE link to settle."""
        try:
            mode_fut = worker.send_control_mode("blockly")
            if mode_fut is not None and hasattr(mode_fut, "result"):
                mode_fut.result(timeout=2)
            print(f"[BLE] Blockly mode applied after connect (slot={slot})")
            return True
        except Exception as mode_exc:
            print(
                f"[BLE] Blockly mode write failed after connect; connection kept "
                f"(slot={slot}): {mode_exc}"
            )
            return False
