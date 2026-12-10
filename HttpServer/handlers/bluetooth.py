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

    def BLE_State(self):
        if self.magos.BLE_worker.is_connected():
            return ["True"]
        return ["False"]

    def BLE_Refresh(self):
        """Refresh BLE device list."""
        try:
            if not self.BLE_worker or not self.BLE_worker.loop:
                 print("ERROR: BLE_worker or loop not initialized")
                 return self._ble_error_response(
                     "ble_unavailable",
                     "BLE system not ready",
                     500,
                     stage="scan",
                 )

            future = asyncio.run_coroutine_threadsafe(
                self.magos.BLE_worker.scan(),
                self.magos.BLE_worker.loop
            )

            devices = future.result(timeout=8)
            device_list = []
            filtered_out = 0
            for item in devices or []:
                if isinstance(item, dict):
                    address = str(item.get("address") or "").strip().upper()
                    name = str(item.get("name") or "").strip()
                    display_name = str(item.get("display_name") or "").strip()
                    rssi = item.get("rssi")
                else:
                    address = str(getattr(item, "address", "") or "").strip().upper()
                    name = str(getattr(item, "name", "") or "").strip()
                    display_name = ""
                    rssi = getattr(item, "rssi", None)

                if not address and not name:
                    continue

                # 屏蔽无名称设备与纯地址广播名，避免前端看到无意义地址列表。
                if not name:
                    filtered_out += 1
                    continue
                if self._is_mac_address_text(name):
                    filtered_out += 1
                    continue

                if not address:
                    address = name
                # UI 只展示设备名，不展示地址。
                display_name = name
                try:
                    rssi = int(rssi) if rssi is not None else None
                except (TypeError, ValueError):
                    rssi = None

                device_list.append(
                    {
                        "address": address,
                        "name": name,
                        "display_name": display_name,
                        "rssi": rssi,
                    }
                )

            self._ble_last_error = {}
            return jsonify(device_list)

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

    def BLE_Connect(self):
        """BLE设备连接"""
        print("DEBUG: BLE_Connect called (Sync mode)")
        try:
            payload = request.get_json(silent=True)
            selected_device = request.data.decode("utf-8").strip() if request.data else ""
            target = {}
            slot = "A"
            if isinstance(payload, dict):
                slot = self._normalize_robot_slot(payload.get("slot") or "A", "")
                if not slot:
                    return self._ble_error_response("invalid_slot", "Invalid robot slot", 400, stage="connect")
                target = {
                    "address": str(payload.get("address") or "").strip(),
                    "name": str(payload.get("name") or "").strip(),
                }
            elif selected_device:
                target = {"address": selected_device, "name": selected_device}

            print(f"DEBUG: Connecting slot={slot} target={target}")
            if not target.get("address") and not target.get("name"):
                print("错误：没有选中蓝牙设备")
                return ["False"]

            mag = self._magos_by_slot.get(slot)
            worker = mag.BLE_worker if mag else None
            if not worker or not worker.loop:
                 print("ERROR: BLE_worker or loop not initialized")
                 return self._ble_error_response(
                     "ble_unavailable",
                     "BLE system not ready",
                     500,
                     stage="connect",
                 )

            future = asyncio.run_coroutine_threadsafe(
                worker.connect(target),
                worker.loop
            )

            result = future.result(timeout=self.BLE_CONNECT_TIMEOUT_SEC)

            if result == True:
                print("连接成功")
                self._ble_last_error = {}
                dh = worker.ble_handle
                addr = (
                    str(getattr(dh, "device_address", "") or target.get("address") or "")
                    .strip()
                    .upper()
                )
                nm = str(
                    getattr(dh, "device_name", "") or target.get("name") or ""
                ).strip()
                disp = nm or addr
                if isinstance(payload, dict):
                    d = str(payload.get("display_name") or "").strip()
                    if d:
                        disp = d
                self.slot_bindings[slot] = {
                    "address": addr,
                    "name": nm,
                    "display_name": disp,
                }
                try:
                    if dh and hasattr(dh, "reset_battery_state"):
                        dh.reset_battery_state()
                except Exception as reset_exc:
                    print(
                        f"[Battery] Reset state failed after connect (slot={slot}): {reset_exc}"
                    )
                # 让 BLE 链路稳定（notify 订阅完成 + 下位机准备就绪），避免刚连上立即发指令丢帧。
                try:
                    time.sleep(0.3)
                except Exception:
                    pass
                self._send_blockly_mode_after_connect(worker, slot)
                try:
                    # 连接成功后恢复 TTS 为协议默认 1.0x（rate=0），避免下位机保留上次关机前的倍速。
                    speech_fut = worker.set_speech_rate(0)
                    if speech_fut is not None:
                        try:
                            speech_fut.result(timeout=2)
                        except Exception as speech_wait_exc:
                            print(
                                f"[Speech] Default 1x rate write wait failed (slot={slot}): {speech_wait_exc}"
                            )
                    print(f"[Speech] Default 1x rate applied after connect (slot={slot})")
                except Exception as speech_exc:
                    print(
                        f"[Speech] Default 1x rate after connect failed (slot={slot}): {speech_exc}"
                    )
                # 给下位机留一帧间隙，避免与 music sync 帧背靠背粘连。
                try:
                    time.sleep(0.1)
                except Exception:
                    pass
                try:
                    # 连接成功后主动触发一次设备音乐清单同步，避免前端仅轮询本地清单导致“连上但看不到列表”。
                    self._begin_music_sync_session(
                        message="auto sync after connect",
                        slot=slot,
                    )
                    worker.request_music_sync()
                    print(f"[Music] Auto sync requested after connect (slot={slot})")
                except Exception as sync_exc:
                    print(f"[Music] Auto sync request failed after connect (slot={slot}): {sync_exc}")
                try:
                    time.sleep(0.1)
                except Exception:
                    pass
                try:
                    bat_fut = worker.set_battery_display_mode(True)
                    if bat_fut is not None:
                        try:
                            bat_fut.result(timeout=2)
                        except Exception as bat_wait_exc:
                            print(
                                f"[Battery] Enable display write wait failed (slot={slot}): {bat_wait_exc}"
                            )
                    try:
                        worker.read_single(worker.DEV_BATTERY)
                    except Exception as read_exc:
                        print(
                            f"[Battery] Post-connect read_single failed (slot={slot}): {read_exc}"
                        )
                    print(
                        f"[Battery] Auto enable display after connect (slot={slot})"
                    )
                except Exception as bat_exc:
                    print(
                        f"[Battery] Auto enable display failed (slot={slot}): {bat_exc}"
                    )
                return ["True"]
            print("连接失败")
            return ["False"]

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

            raw_slot = data.get("slot", None)
            if raw_slot is None:
                raw_slot = data.get("Slot", data.get("slot_id"))
            slot = str(raw_slot or "").strip().upper()
            known_slots = self.ROBOT_SLOTS
            if not slot or slot not in known_slots:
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
                 return jsonify({
                     "status": "failed",
                     "slot": slot,
                     "message": "BLE loop not ready",
                 }), 500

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
            "radio": {
                "available": False,
                "entries": [],
                "error": "",
            },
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

        if platform.system().lower() == "windows":
            try:
                from winrt.windows.devices.radios import Radio

                async def _load_radios():
                    radios = await Radio.get_radios_async()
                    items = []
                    for radio in radios:
                        items.append(
                            {
                                "name": str(getattr(radio, "name", "")),
                                "kind": str(getattr(radio, "kind", "")),
                                "state": str(getattr(radio, "state", "")),
                            }
                        )
                    return items

                try:
                    entries = asyncio.run(_load_radios())
                except RuntimeError:
                    temp_loop = asyncio.new_event_loop()
                    try:
                        entries = temp_loop.run_until_complete(_load_radios())
                    finally:
                        temp_loop.close()

                diagnostics["radio"]["available"] = True
                diagnostics["radio"]["entries"] = entries
            except Exception as e:
                diagnostics["radio"]["error"] = str(e)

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
