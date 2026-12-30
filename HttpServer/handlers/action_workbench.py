"""Motion workbench endpoints for live poses, preview, playback and reset."""

import time

from flask import jsonify, request

from HttpServer.mylib import action_groups, ble_angle
from HttpServer.services.action_motion import ActionMotion


def _not_connected(slot):
    return jsonify(status="failed", slot=slot, message=f"BLE not connected for slot {slot}"), 409


class ActionWorkbenchHandlers(ActionMotion):
    """Motion workbench endpoints for live poses, preview, playback and reset."""

    def _workbench_target(self, raw_slot):
        slot, robot = self._resolve_action_group_slot_magos(raw_slot, "A")
        worker = getattr(robot, "BLE_worker", None)
        if not worker or not worker.is_connected():
            return slot, robot, None
        return slot, robot, worker

    def action_group_current_pose(self):
        try:
            slot, mag, worker = self._workbench_target(request.args.get("slot"))
            if worker is None:
                return _not_connected(slot)

            snapshot = self._read_action_group_pose_snapshot_with_retries(
                mag=mag, timeout_ms=800, retries=3, interval_sec=0.25
            )
            source = str(snapshot.get("source") or "cache").lower()
            received_count = int(snapshot.get("received_count") or 0)
            if source != "live" and received_count > 0:
                mag._action_group_pose_cache_valid = True

            return jsonify(
                {
                    "status": "success",
                    "slot": slot,
                    "source": "live" if source == "live" else "cache",
                    "servos": snapshot.get("servos", {}),
                    "received_count": received_count,
                }
            )
        except Exception as e:
            print(f"Get action group current pose failed: {e}")
            return jsonify({"status": "failed", "message": str(e)}), 500

    def action_group_reset(self):
        resetting = False
        try:
            data = request.get_json(silent=True) or {}
            slot, mag, worker = self._workbench_target(data.get("slot"))
            if worker is None:
                return _not_connected(slot)
            if not mag:
                return jsonify({"status": "failed", "slot": slot, "message": "Magos not initialized"}), 500

            resetting = self.task_manager.begin_reset()
            if not resetting:
                return jsonify({"status": "failed", "message": "Reset already in progress"}), 409
            before = self._build_action_group_pose(mag=mag)
            try:
                self._reset_slot_magos(slot, mag)
            except Exception as reset_error:
                print(f"Action group reset failed for slot {slot}: {reset_error}")
                return jsonify(
                    status="failed",
                    slot=slot,
                    message=str(reset_error),
                    before_source="cache",
                    before_servos=before,
                    before_received_count=0,
                ), 500

            time.sleep(1.2)
            snapshot = self._read_action_group_pose_snapshot_with_retries(
                mag=mag, timeout_ms=1200, retries=3, interval_sec=0.4
            )
            report = self._reset_pose_report(mag, before or {}, snapshot)
            message = (
                "Action group reset complete; sliders synced to home pose"
                if report["verified"] else "Reset complete; sliders synced to home pose"
            )
            return jsonify(status="success", slot=slot, message=message, **report)
        except Exception as e:
            print(f"Action group reset failed: {e}")
            return jsonify({"status": "failed", "message": str(e)}), 500
        finally:
            if resetting:
                self.task_manager.finish_reset()

    def action_group_preview_servo(self):
        data = request.get_json(silent=True) or {}
        slot, mag, worker = self._workbench_target(data.get("slot"))
        if worker is None:
            return _not_connected(slot)

        single = "servos" not in data
        servo = str(data.get("servo") or "").strip()
        servos = {servo: data.get("angle")} if single else data["servos"]
        try:
            if not isinstance(servos, dict) or not servos or not set(servos).issubset(action_groups.SERVO_KEYS):
                raise ValueError("Invalid servo key")
            angles = {
                key: action_groups.integer(value, 0, 180, f"{key} 角度")
                for key, value in servos.items()
            }
            mag.preview_servo_angles(angles)
        except ValueError as error:
            return jsonify({"status": "failed", "slot": slot, "message": str(error)}), 400
        except ble_angle.MotionProtocolError as error:
            return jsonify({"status": "failed", "slot": slot, "message": str(error)}), 409
        except Exception as error:
            print(f"Preview action group servo failed: {error}")
            return jsonify({"status": "failed", "slot": slot, "message": str(error)}), 500
        result = {"status": "success", "slot": slot}
        if single:
            result.update(servo=servo, angle=angles[servo])
        else:
            result["servos"] = angles
        return jsonify(result)

    def action_group_execute(self):
        """Queue a validated local action sequence for the selected robot slot."""
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(status="failed", message="仅支持 MagosAction V2"), 400
        slot, mag, worker = self._workbench_target(data.get("slot"))
        if worker is None:
            return _not_connected(slot)

        try:
            ticket = worker.capture_write()
            source = str(data.get("name") or "工作台动作")
            group = action_groups.validate_group({k: v for k, v in data.items() if k != "slot"}, source)
            if len(group["frames"]) > 256:
                raise ValueError("Too many action frames")
            if not worker.write_is_current(ticket):
                raise ble_angle.MotionProtocolError(f"机位 {slot} 的连接或任务已变更，动作已停止")
            if not self.task_manager.start_task(mag.play_action, group, ticket, source):
                return jsonify({"status": "failed", "message": "Reset already in progress"}), 409
            return jsonify({
                "status": "success", "slot": slot, "frame_count": len(group["frames"]),
                "start_delay_s": group["start_delay_s"], "message": "Action sequence started",
            })
        except (ValueError, OverflowError) as error:
            return jsonify({"status": "failed", "message": str(error)}), 400
        except ble_angle.MotionProtocolError as error:
            return jsonify({"status": "failed", "slot": slot, "message": str(error)}), 409
        except Exception as error:
            print(f"Execute action group failed: {error}")
            return jsonify({"status": "failed", "message": str(error)}), 500

    def action_group_unlock(self):
        """Release servo torque through the existing BLE worker command."""
        try:
            data = request.get_json(silent=True) or {}
            slot, _, worker = self._workbench_target(data.get("slot"))
            if worker is None:
                return _not_connected(slot)
            worker.send_servo_torque_unlock_all()
            return jsonify({"status": "success", "slot": slot, "message": "Servo torque unlocked"})
        except Exception as e:
            print(f"Unlock action group servos failed: {e}")
            return jsonify({"status": "failed", "message": str(e)}), 500
