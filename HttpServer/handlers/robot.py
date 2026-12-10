"""Robot slot setup, reset, operating mode, speed, status and device settings."""

import re
import threading
import time

from flask import jsonify, request

from HttpServer.handlers.bluetooth import BluetoothHandlers
from HttpServer.mylib import BLE, Magos, TaskManager


class RobotHandlers(BluetoothHandlers):
    """Robot slot setup, reset, operating mode, speed, status and device settings."""

    def _init_robot_runtime(self):
        self.slot_bindings = {s: {} for s in self.ROBOT_SLOTS}
        self._ble_handles = {}
        self._ble_workers = {}
        self._magos_by_slot = {}
        self._android_media_volume_by_slot = {}
        self._control_mode_lock = threading.Lock()
        self._control_mode_by_slot = {s: "blockly" for s in self.ROBOT_SLOTS}
        self.BLE_worker = None
        self.BLE_Handle = None
        self.BLE_init_()
        self._ble_last_error = {}
        self.task_manager = TaskManager.TaskManager()
        for s in self.ROBOT_SLOTS:
            self._magos_by_slot[s] = Magos.MagosRobot(
                self._ble_workers[s], self.task_manager, slot_id=s
            )
        self.BLE_worker = self._ble_workers["A"]
        self.BLE_Handle = self._ble_handles["A"]
        self.magos = self._magos_by_slot["A"]

    def _reset_all_connected_slots(self):
        """Parallel reset (servo + stop music) for every connected slot."""
        skipped_slots = []
        target_pairs = []
        for slot in self.ROBOT_SLOTS:
            mag = self._magos_by_slot.get(slot) if getattr(self, "_magos_by_slot", None) else None
            worker = mag.BLE_worker if mag else None
            if not worker:
                skipped_slots.append(slot)
                continue
            controller = worker.ble_handle
            ticket = controller.reserve_reset()
            if ticket[2] is None:
                controller.release_reset(ticket)
                skipped_slots.append(slot)
                continue
            target_pairs.append((slot, mag, controller, ticket))

        if not target_pairs:
            return {
                "success_slots": [],
                "skipped_slots": skipped_slots,
                "failed_slots": [],
            }

        outcomes = {}
        lock = threading.Lock()

        def _run_reset(slot, mag, controller, ticket):
            context = BLE.reset_write_ticket.set(ticket)
            error = None
            try:
                self._reset_slot_magos(slot, mag)
            except Exception as exc:
                error = exc
            finally:
                BLE.reset_write_ticket.reset(context)
                controller.release_reset(ticket, invalidate=error is not None)
                with lock:
                    outcomes.setdefault(slot, error if error is not None else "success")

        threads = []
        for slot, mag, controller, ticket in target_pairs:
            t = threading.Thread(target=_run_reset, args=(slot, mag, controller, ticket), daemon=True)
            try:
                t.start()
            except RuntimeError as exc:
                controller.release_reset(ticket, invalidate=True)
                with lock:
                    outcomes[slot] = exc
            else:
                threads.append((slot, controller, ticket, t))

        deadline = time.monotonic() + 6.0
        for slot, controller, ticket, t in threads:
            t.join(timeout=max(0, deadline - time.monotonic()))
            if t.is_alive():
                controller.release_reset(ticket, invalidate=True)
                with lock:
                    if slot not in outcomes:
                        outcomes[slot] = TimeoutError("reset timed out")

        success_slots = sorted(s for s, o in outcomes.items() if o == "success")
        failed_slots = [
            {"slot": s, "error": str(o)} for s, o in outcomes.items() if o != "success"
        ]
        return {
            "success_slots": success_slots,
            "skipped_slots": skipped_slots,
            "failed_slots": failed_slots,
        }

    def _connected_control_mode_slots(self):
        connected = []
        for slot in self.ROBOT_SLOTS:
            mag = self._magos_by_slot.get(slot) if getattr(self, "_magos_by_slot", None) else None
            worker = mag.BLE_worker if mag else None
            try:
                if worker and worker.is_connected():
                    connected.append(slot)
            except Exception:
                continue
        return connected

    def _control_mode_status(self):
        connected = set(self._connected_control_mode_slots())
        with self._control_mode_lock:
            modes = dict(self._control_mode_by_slot)
        slots = [
            {
                "slot": slot,
                "connected": slot in connected,
                "mode": modes.get(slot, "blockly"),
            }
            for slot in self.ROBOT_SLOTS
        ]
        locked = any(row["connected"] and row["mode"] == "llm" for row in slots)
        return {"locked": locked, "slots": slots}

    def _is_blockly_mode_locked(self):
        return bool(self._control_mode_status()["locked"])

    def control_mode(self):
        """Read or broadcast the 0xB8 mode frame to every connected slot."""
        if request.method == "GET":
            return jsonify({"status": "success", **self._control_mode_status()})

        payload = request.get_json(silent=True) or {}
        mode = str(payload.get("mode") or "").strip().lower()
        if mode not in {"llm", "blockly"}:
            return jsonify(
                {
                    "status": "failed",
                    "reason": "invalid_mode",
                    "message": "mode must be 'llm' or 'blockly'",
                }
            ), 400

        connected = set(self._connected_control_mode_slots())
        skipped = [slot for slot in self.ROBOT_SLOTS if slot not in connected]
        if not connected:
            return jsonify(
                {
                    "status": "failed",
                    "reason": "no_connected_robot",
                    "message": "No connected robot; control mode was not changed",
                    "mode": mode,
                    "success": [],
                    "failed": [],
                    "skipped": skipped,
                    **self._control_mode_status(),
                }
            ), 409

        pending = []
        failed = []
        for slot in self.ROBOT_SLOTS:
            if slot not in connected:
                continue
            mag = self._magos_by_slot.get(slot)
            worker = mag.BLE_worker if mag else None
            try:
                pending.append((slot, worker.send_control_mode(mode)))
            except Exception as exc:
                failed.append({"slot": slot, "reason": str(exc)})

        success = []
        for slot, write_future in pending:
            try:
                if write_future is not None and hasattr(write_future, "result"):
                    write_future.result(timeout=3.0)
                success.append(slot)
            except Exception as exc:
                failed.append({"slot": slot, "reason": str(exc)})

        if success:
            with self._control_mode_lock:
                for slot in success:
                    self._control_mode_by_slot[slot] = mode

        state = self._control_mode_status()
        results = [
            {"slot": slot, "status": "success"}
            for slot in success
        ] + [
            {"slot": row["slot"], "status": "failed", "reason": row["reason"]}
            for row in failed
        ] + [
            {"slot": slot, "status": "skipped"}
            for slot in skipped
        ]
        http_status = 200 if success else 502
        response_status = "success" if success and not failed else ("partial" if success else "failed")
        return jsonify(
            {
                "status": response_status,
                "mode": mode,
                "success": success,
                "failed": failed,
                "skipped": skipped,
                "results": results,
                **state,
            }
        ), http_status

    def global_servo_speed(self):
        """Read or update the process-wide user speed shared by every slot."""
        if request.method == "POST":
            payload = request.get_json(silent=True) or {}
            try:
                Magos.set_global_servo_speed_ui(payload.get("ui_speed"))
            except ValueError as exc:
                return jsonify({"status": "failed", "message": str(exc)}), 400
        ui_speed = Magos.get_global_servo_speed_ui()
        return jsonify(
            {
                "status": "success",
                "ui_speed": ui_speed,
                "actual_speed": Magos.servo_speed_actual_from_ui(ui_speed),
            }
        )

    def slot_servo_speed(self):
        """Read or set the default movement speed for one explicitly named slot."""
        is_update = request.method == "POST"
        payload = request.get_json(silent=True) if is_update else request.args
        raw_slot = payload.get("slot") if hasattr(payload, "get") else None
        slot = self._normalize_robot_slot(raw_slot, "")
        if not slot:
            return jsonify({"status": "failed", "message": "A valid slot is required"}), 400
        mag = self._magos_by_slot.get(slot)
        if mag is None:
            return jsonify({"status": "failed", "message": f"Slot {slot} is not configured"}), 404

        if is_update:
            try:
                ui_speed = mag.set_servo_speed_ui(payload.get("ui_speed"))
            except ValueError as exc:
                return jsonify({"status": "failed", "message": str(exc)}), 400
        else:
            ui_speed = mag.get_servo_speed_ui()
        return jsonify({
            "status": "success", "slot": slot, "ui_speed": ui_speed,
            "actual_speed": Magos.servo_speed_actual_from_ui(ui_speed),
        })

    def reset_robot(self):
        """Reset all connected robots (servo home + stop background audio)."""
        if not self.task_manager.begin_reset():
            return jsonify({"status": "failed", "message": "Reset already in progress"}), 409
        try:
            result = self._reset_all_connected_slots()
            success = result["success_slots"]
            skipped = result["skipped_slots"]
            failed = result["failed_slots"]
            attempted = len(success) + len(failed)

            if attempted == 0:
                return (
                    jsonify(
                        {
                            "status": "failed",
                            "message": "No connected robots",
                            "skipped_slots": skipped,
                        }
                    ),
                    409,
                )

            if failed:
                if success:
                    return jsonify(
                        {
                            "status": "partial",
                            "message": "Some robots reset failed",
                            "reset_slots": success,
                            "failed_slots": failed,
                            "skipped_slots": skipped,
                        }
                    )
                return (
                    jsonify(
                        {
                            "status": "failed",
                            "message": "Robot reset failed",
                            "failed_slots": failed,
                            "skipped_slots": skipped,
                        }
                    ),
                    500,
                )

            return jsonify(
                {
                    "status": "success",
                    "message": "Robot reset successfully",
                    "reset_slots": success,
                    "skipped_slots": skipped,
                }
            )
        except Exception as e:
            print(f"Reset failed: {e}")
            return jsonify({"status": "failed", "message": str(e)}), 500
        finally:
            self.task_manager.finish_reset()

    def robot_status(self):
        """Get robot status."""
        try:
            task_status = self.task_manager.status_code
            updated_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            slots_out = []

            def _battery_from_handle(dh):
                if not dh:
                    return None
                raw_battery = getattr(dh, "battery_val", None)
                if raw_battery is None:
                    return None
                try:
                    b = int(raw_battery)
                    if b < 0:
                        b = 0
                    if b > 100:
                        b = 100
                    return b
                except (ValueError, TypeError):
                    return None

            for s in self.ROBOT_SLOTS:
                mag = self._magos_by_slot.get(s) if getattr(self, "_magos_by_slot", None) else None
                w = mag.BLE_worker if mag else None
                conn = bool(w.is_connected()) if w else False
                dh = w.ble_handle if w else None
                bind = (self.slot_bindings or {}).get(s) or {}
                device_name = (
                    str(getattr(dh, "device_name", "") or "").strip()
                    or str(bind.get("display_name") or bind.get("name") or "").strip()
                )
                addr = str(getattr(dh, "device_address", "") or bind.get("address") or "").strip().upper()
                firmware_version = getattr(dh, "firmware_version", None) if dh else None
                agent_id = getattr(dh, "agent_id", None) if dh else None
                voice_id = getattr(dh, "voice_id", None) if dh and conn else None
                conn_interval_target_units = (
                    getattr(dh, "conn_interval_target_units", None) if dh else None
                )
                conn_interval_target_ms = (
                    getattr(dh, "conn_interval_target_ms", None) if dh else None
                )
                conn_interval_rx_units = (
                    getattr(dh, "conn_interval_rx_units", None) if dh else None
                )
                conn_interval_rx_ms = getattr(dh, "conn_interval_rx_ms", None) if dh else None
                bat = _battery_from_handle(dh)
                license_agent_allowed = None
                aid_str = str(agent_id or "").strip()
                if aid_str and getattr(self, "license_manager", None):
                    try:
                        license_agent_allowed = bool(
                            self.license_manager.is_agent_allowed(aid_str)
                        )
                    except Exception:
                        license_agent_allowed = None
                slots_out.append(
                    {
                        "slot": s,
                        "is_connected": conn,
                        "connected": conn,
                        "isConnected": conn,
                        "device_name": device_name,
                        "address": addr,
                        "battery": bat,
                        "firmware_version": firmware_version,
                        "firmwareVersion": firmware_version,
                        "agent_id": agent_id,
                        "agentId": agent_id,
                        "voice_id": voice_id,
                        "voiceId": voice_id,
                        "note_list": getattr(dh, "note_list", None) if conn else None,
                        "note_list_pending": conn and getattr(dh, "note_list_pending", False),
                        "license_agent_allowed": license_agent_allowed,
                        "licenseAgentAllowed": license_agent_allowed,
                        "conn_interval_target_units": conn_interval_target_units,
                        "conn_interval_target_ms": conn_interval_target_ms,
                        "conn_interval_rx_units": conn_interval_rx_units,
                        "conn_interval_rx_ms": conn_interval_rx_ms,
                    }
                )

            any_connected = any(bool(r.get("is_connected")) for r in slots_out)

            slot_a = next((r for r in slots_out if r.get("slot") == "A"), None)
            if slot_a:
                device_name = slot_a.get("device_name") or ""
                firmware_version = slot_a.get("firmware_version")
                agent_id = slot_a.get("agent_id")
                voice_id = slot_a.get("voice_id")
                conn_interval_target_units = slot_a.get("conn_interval_target_units")
                conn_interval_target_ms = slot_a.get("conn_interval_target_ms")
                conn_interval_rx_units = slot_a.get("conn_interval_rx_units")
                conn_interval_rx_ms = slot_a.get("conn_interval_rx_ms")
                battery = slot_a.get("battery")
            else:
                device_name = ""
                firmware_version = None
                agent_id = None
                voice_id = None
                conn_interval_target_units = None
                conn_interval_target_ms = None
                conn_interval_rx_units = None
                conn_interval_rx_ms = None
                battery = None

            is_connected = any_connected

            response_data = {
                "is_connected": is_connected,
                "connected": is_connected,
                "isConnected": is_connected,
                "any_connected": any_connected,
                "device_name": device_name,
                "connected_device": device_name,
                "name": device_name,
                "status": task_status,
                "motion_error": getattr(self.task_manager, "motion_error", ""),
                "battery": battery,
                "firmware_version": firmware_version,
                "firmwareVersion": firmware_version,
                "agent_id": agent_id,
                "agentId": agent_id,
                "voice_id": voice_id,
                "voiceId": voice_id,
                "conn_interval_target_units": conn_interval_target_units,
                "connIntervalTargetUnits": conn_interval_target_units,
                "conn_interval_target_ms": conn_interval_target_ms,
                "connIntervalTargetMs": conn_interval_target_ms,
                "conn_interval_rx_units": conn_interval_rx_units,
                "connIntervalRxUnits": conn_interval_rx_units,
                "conn_interval_rx_ms": conn_interval_rx_ms,
                "connIntervalRxMs": conn_interval_rx_ms,
                "updated_at": updated_at,
                "slots": slots_out,
            }
            return jsonify(response_data)
        except Exception as e:
            print(f"Get status failed: {e}")
            return jsonify({"error": str(e)}), 500

    def set_battery_display(self):
        """Set battery display mode."""
        try:
            data = request.get_json(silent=True) or {}
            if not data or "display_mode" not in data:
                return jsonify({"status": "failed", "message": "Missing 'display_mode' parameter"}), 400

            mode = int(data["display_mode"])
            enabled = (mode == 1)

            raw_slots = data.get("slots")
            target_slots = []
            if isinstance(raw_slots, list):
                for item in raw_slots:
                    s = self._normalize_robot_slot(item, "")
                    if s and s not in target_slots:
                        target_slots.append(s)
            elif raw_slots:
                s = self._normalize_robot_slot(raw_slots, "")
                if s:
                    target_slots.append(s)

            # 兼容旧逻辑：未指定 slots 时，沿用默认槽位实例（含 mock 行为）
            if not target_slots:
                is_mock = True
                if is_mock and (
                    not self.magos
                    or not self.magos.BLE_worker
                    or not self.magos.BLE_worker.is_connected()
                ):
                    print(
                        f"[MOCK] 模拟发送指令: Set Battery Display -> {'ON' if enabled else 'OFF'}"
                    )
                    return jsonify(
                        {
                            "status": "success",
                            "mode": mode,
                            "target_slots": ["A"],
                            "success_count": 1,
                            "failed_count": 0,
                            "failed_slots": [],
                            "results": [
                                {
                                    "slot": "A",
                                    "status": "success",
                                    "message": f"[MOCK] Battery display set to {'ON' if enabled else 'OFF'}",
                                }
                            ],
                            "message": f"[MOCK] Battery display set to {'ON' if enabled else 'OFF'}",
                        }
                    )

                if not self.magos or not self.magos.BLE_worker:
                    return (
                        jsonify({"status": "failed", "message": "BLE worker not initialized"}),
                        500,
                    )
                if not self.magos.BLE_worker.is_connected():
                    return jsonify({"status": "failed", "message": "Robot not connected"}), 400

                self.magos.BLE_worker.set_battery_display_mode(enabled)
                return jsonify(
                    {
                        "status": "success",
                        "mode": mode,
                        "target_slots": ["A"],
                        "success_count": 1,
                        "failed_count": 0,
                        "failed_slots": [],
                        "results": [
                            {
                                "slot": "A",
                                "status": "success",
                                "message": f"Battery display set to {'ON' if enabled else 'OFF'}",
                            }
                        ],
                        "message": f"Battery display set to {'ON' if enabled else 'OFF'}",
                    }
                )

            results = []
            for slot in target_slots:
                row = {"slot": slot, "status": "failed", "message": ""}
                try:
                    mag = self._magos_by_slot.get(slot)
                    worker = mag.BLE_worker if mag else None
                    if not worker:
                        row["message"] = "BLE worker not initialized"
                    elif not worker.is_connected():
                        row["message"] = "Robot not connected"
                    else:
                        worker.set_battery_display_mode(enabled)
                        row["status"] = "success"
                        row["message"] = f"Battery display set to {'ON' if enabled else 'OFF'}"
                except Exception as slot_error:
                    row["message"] = str(slot_error)
                results.append(row)

            success_count = sum(1 for r in results if r.get("status") == "success")
            failed = [r for r in results if r.get("status") != "success"]
            failed_count = len(failed)
            failed_slots = [str(r.get("slot") or "").upper() for r in failed if r.get("slot")]
            if success_count > 0 and failed_count == 0:
                status = "success"
                message = f"Battery display set for {success_count} device(s)"
            elif success_count > 0:
                status = "partial"
                message = f"Applied to {success_count} device(s), {failed_count} failed"
            else:
                status = "failed"
                message = "No target device updated"

            return jsonify(
                {
                    "status": status,
                    "mode": mode,
                    "target_slots": target_slots,
                    "success_count": success_count,
                    "failed_count": failed_count,
                    "failed_slots": failed_slots,
                    "results": results,
                    "message": message,
                }
            )

        except Exception as e:
            print(f"Set battery display failed: {e}")
            return jsonify({"status": "failed", "message": str(e)}), 500

    def set_ai_agent(self):
        try:
            data = request.get_json(silent=True) or {}
            agent_id = str(data.get("agent_id") or data.get("agentId") or "").strip()
            if not agent_id:
                return jsonify({"status": "failed", "message": "Missing 'agent_id' parameter"}), 400
            if len(agent_id.encode("utf-8")) > 64:
                return jsonify({"status": "failed", "message": "agent_id too long (max 64 bytes)"}), 400
            if not re.fullmatch(r"\d{19}", agent_id):
                return (
                    jsonify(
                        {
                            "status": "failed",
                            "message": "Invalid agent_id (19 digits required)",
                        }
                    ),
                    400,
                )

            raw_slot = data.get("slot") or data.get("Slot") or data.get("slot_id")
            slot = self._normalize_robot_slot(raw_slot, "A") if raw_slot else "A"

            mag = (self._magos_by_slot or {}).get(slot) if getattr(self, "_magos_by_slot", None) else None
            if not mag:
                mag = self.magos
            if not mag:
                return jsonify({"status": "failed", "message": "Magos not initialized"}), 500

            worker = getattr(mag, "BLE_worker", None)
            if not worker or not worker.is_connected():
                return (
                    jsonify(
                        {
                            "status": "failed",
                            "code": "slot_not_connected",
                            "message": f"Slot {slot} is not connected",
                            "slot": slot,
                        }
                    ),
                    409,
                )

            ok = bool(mag.set_ai_agent_id(agent_id))
            if ok and worker and worker.ble_handle:
                worker.ble_handle.agent_id = agent_id

            if not ok:
                return jsonify({"status": "failed", "message": "Failed to set AI agent ID", "slot": slot}), 500

            return jsonify(
                {
                    "status": "success",
                    "message": "AI agent ID updated",
                    "agent_id": agent_id,
                    "agentId": agent_id,
                    "slot": slot,
                }
            )
        except Exception as e:
            print(f"Set AI agent failed: {e}")
            return jsonify({"status": "failed", "message": str(e)}), 500
