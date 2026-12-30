"""Robot slot setup, reset, operating mode, speed, status and device settings."""

import threading
import time

from flask import jsonify, request

from HttpServer.handlers.bluetooth import BluetoothHandlers
from HttpServer.handlers.device_ids import update_device_id
from HttpServer.mylib import BLE, Magos, TaskManager
from HttpServer.services.robot_status import robot_status_payload, slot_status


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

        success_slots = sorted(slot for slot, outcome in outcomes.items() if outcome == "success")
        failed_slots = [
            {"slot": slot, "error": str(outcome)}
            for slot, outcome in outcomes.items() if outcome != "success"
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

        success, failed = self._broadcast_control_mode(connected, mode)
        results = [{"slot": slot, "status": "success"} for slot in success]
        results.extend({"slot": row["slot"], "status": "failed", "reason": row["reason"]} for row in failed)
        results.extend({"slot": slot, "status": "skipped"} for slot in skipped)
        if not success:
            status = "failed"
        elif failed:
            status = "partial"
        else:
            status = "success"
        return jsonify(
            status=status,
            mode=mode,
            success=success,
            failed=failed,
            skipped=skipped,
            results=results,
            **self._control_mode_status(),
        ), 200 if success else 502

    def _broadcast_control_mode(self, connected, mode):
        """Queue all writes before waiting and update only successful slots."""
        pending, success, failed = [], [], []
        for slot in self.ROBOT_SLOTS:
            if slot not in connected:
                continue
            robot = self._magos_by_slot.get(slot)
            worker = robot.BLE_worker if robot else None
            try:
                pending.append((slot, worker.send_control_mode(mode)))
            except Exception as exc:
                failed.append({"slot": slot, "reason": str(exc)})

        for slot, future in pending:
            try:
                if future is not None and hasattr(future, "result"):
                    future.result(timeout=3.0)
                success.append(slot)
            except Exception as exc:
                failed.append({"slot": slot, "reason": str(exc)})

        if success:
            with self._control_mode_lock:
                for slot in success:
                    self._control_mode_by_slot[slot] = mode
        return success, failed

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
            if not success and not failed:
                return jsonify(
                    status="failed", message="No connected robots", skipped_slots=skipped
                ), 409
            if not success:
                return jsonify(
                    status="failed", message="Robot reset failed",
                    failed_slots=failed, skipped_slots=skipped,
                ), 500
            if failed:
                return jsonify(
                    status="partial", message="Some robots reset failed",
                    reset_slots=success, failed_slots=failed, skipped_slots=skipped,
                )
            return jsonify(
                status="success", message="Robot reset successfully",
                reset_slots=success, skipped_slots=skipped,
            )
        except Exception as e:
            print(f"Reset failed: {e}")
            return jsonify({"status": "failed", "message": str(e)}), 500
        finally:
            self.task_manager.finish_reset()

    def robot_status(self):
        """Return one consistent snapshot for both status endpoints."""
        try:
            task_status = self.task_manager.status_code
            updated_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            robots = getattr(self, "_magos_by_slot", None) or {}
            slots = []
            for slot in self.ROBOT_SLOTS:
                robot = robots.get(slot)
                worker = robot.BLE_worker if robot else None
                binding = (self.slot_bindings or {}).get(slot) or {}
                slots.append(slot_status(slot, worker, binding, getattr(self, "license_manager", None)))

            motion_error = getattr(self.task_manager, "motion_error", "")
            return jsonify(robot_status_payload(slots, task_status, motion_error, updated_at))
        except Exception as exc:
            print(f"Get status failed: {exc}")
            return jsonify({"error": str(exc)}), 500

    def set_battery_display(self):
        """Explicit targets report individual failures. Older clients omit slots."""
        try:
            data = request.get_json(silent=True) or {}
            if "display_mode" not in data:
                return jsonify(status="failed", message="Missing 'display_mode' parameter"), 400

            mode = int(data["display_mode"])
            raw_slots = data.get("slots")
            if not isinstance(raw_slots, list):
                raw_slots = [raw_slots]
            targets = self._unique_robot_slots(raw_slots)
            if not targets:
                return self._set_default_battery_display(mode)

            results = [self._set_slot_battery_display(slot, mode == 1) for slot in targets]
            failed = [row["slot"] for row in results if row["status"] != "success"]
            succeeded = len(results) - len(failed)
            if not succeeded:
                status = "failed"
                message = "No target device updated"
            elif failed:
                status = "partial"
                message = f"Applied to {succeeded} device(s), {len(failed)} failed"
            else:
                status = "success"
                message = f"Battery display set for {succeeded} device(s)"

            return jsonify(
                status=status,
                mode=mode,
                target_slots=targets,
                success_count=succeeded,
                failed_count=len(failed),
                failed_slots=failed,
                results=results,
                message=message,
            )
        except Exception as exc:
            print(f"Set battery display failed: {exc}")
            return jsonify(status="failed", message=str(exc)), 500

    def _set_default_battery_display(self, mode):
        """Preserve the offline preview and the single-slot response of legacy clients."""
        enabled = mode == 1
        label = "ON" if enabled else "OFF"
        worker = self.magos.BLE_worker if self.magos else None
        if not worker or not worker.is_connected():
            print(f"[MOCK] 模拟发送指令: Set Battery Display -> {label}")
            message = f"[MOCK] Battery display set to {label}"
        else:
            # Recheck the live worker before sending, since it can disconnect after preview.
            if not self.magos or not self.magos.BLE_worker:
                return jsonify(status="failed", message="BLE worker not initialized"), 500
            if not self.magos.BLE_worker.is_connected():
                return jsonify(status="failed", message="Robot not connected"), 400
            self.magos.BLE_worker.set_battery_display_mode(enabled)
            message = f"Battery display set to {label}"

        return jsonify(
            status="success",
            mode=mode,
            target_slots=["A"],
            success_count=1,
            failed_count=0,
            failed_slots=[],
            results=[{"slot": "A", "status": "success", "message": message}],
            message=message,
        )

    def _set_slot_battery_display(self, slot: str, enabled: bool) -> dict:
        try:
            robot = self._magos_by_slot.get(slot)
            worker = robot.BLE_worker if robot else None
            if not worker:
                message = "BLE worker not initialized"
            elif not worker.is_connected():
                message = "Robot not connected"
            else:
                worker.set_battery_display_mode(enabled)
                message = f"Battery display set to {'ON' if enabled else 'OFF'}"
                return {"slot": slot, "status": "success", "message": message}
        except Exception as exc:
            message = str(exc)
        return {"slot": slot, "status": "failed", "message": message}

    def set_ai_agent(self):
        return update_device_id(self, "agent_id")
