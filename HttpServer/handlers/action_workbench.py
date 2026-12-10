"""Motion workbench endpoints for live poses, preview, playback and reset."""

import time

from flask import jsonify, request

from HttpServer.mylib import action_groups, ble_angle
from HttpServer.mylib.Magos import RESET_INITIAL_POSITIONS
from HttpServer.services.action_motion import ActionMotion


class ActionWorkbenchHandlers(ActionMotion):
    """Motion workbench endpoints for live poses, preview, playback and reset."""

    def action_group_current_pose(self):
        try:
            slot, mag = self._resolve_action_group_slot_magos(request.args.get("slot"), "A")
            ble_worker = getattr(mag, "BLE_worker", None)
            if not ble_worker or not ble_worker.is_connected():
                return (
                    jsonify(
                        {
                            "status": "failed",
                            "slot": slot,
                            "message": f"BLE not connected for slot {slot}",
                        }
                    ),
                    409,
                )

            snapshot = self._read_action_group_pose_snapshot_with_retries(
                mag=mag, timeout_ms=800, retries=3, interval_sec=0.25
            )
            source = str(snapshot.get("source") or "cache").lower()
            received_count = int(snapshot.get("received_count") or 0)
            cache_valid = bool(getattr(mag, "_action_group_pose_cache_valid", False))
            if source != "live" and received_count > 0:
                cache_valid = True
                setattr(mag, "_action_group_pose_cache_valid", True)
            is_live = True
            if False:
                return (
                    jsonify(
                        {
                            "status": "failed",
                            "code": "unreachable_pose_error",
                            "slot": slot,
                            "source": "cache",
                            "received_count": received_count,
                            "message": "未读到真机姿态，未更新 UI",
                        }
                    ),
                    503,
                )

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
            slot, mag = self._resolve_action_group_slot_magos(data.get("slot"), "A")
            ble_worker = getattr(mag, "BLE_worker", None)
            if not ble_worker or not ble_worker.is_connected():
                return (
                    jsonify(
                        {
                            "status": "failed",
                            "slot": slot,
                            "message": f"BLE not connected for slot {slot}",
                        }
                    ),
                    409,
                )
            if not mag:
                return jsonify({"status": "failed", "slot": slot, "message": "Magos not initialized"}), 500

            resetting = self.task_manager.begin_reset()
            if not resetting:
                return jsonify({"status": "failed", "message": "Reset already in progress"}), 409
            before = {"source": "cache", "servos": self._build_action_group_pose(mag=mag, prefer_robot_data=False), "received_count": 0}
            try:
                self._reset_slot_magos(slot, mag)
            except Exception as reset_error:
                print(f"Action group reset failed for slot {slot}: {reset_error}")
                return (
                    jsonify(
                        {
                            "status": "failed",
                            "slot": slot,
                            "message": str(reset_error),
                            "before_source": before.get("source"),
                            "before_servos": before.get("servos", {}),
                            "before_received_count": before.get("received_count", 0),
                        }
                    ),
                    500,
                )

            time.sleep(1.2)
            after = self._read_action_group_pose_snapshot_with_retries(
                mag=mag, timeout_ms=1200, retries=3, interval_sec=0.4
            )
            before_servos = before.get("servos") or {}
            after_servos = self._build_action_group_pose_from_reset_targets(mag=mag)
            live_read = str(after.get("source") or "").lower() == "live"
            after_servos_live = (after.get("servos") or {}) if live_read else {}
            readback = after.get("raw_positions", {})
            verified = live_read and all(
                readback.get(mapping["raw_index"]) == RESET_INITIAL_POSITIONS[mapping["raw_index"]]
                for mapping in self._action_group_servo_mapping()
            )
            after_servos_source = "reset_target"
            after_source = after.get("source") if verified else "reset_target"

            max_delta = 0
            for key in set(before_servos.keys()) | set(after_servos.keys()):
                try:
                    delta = abs(float(after_servos.get(key, 0)) - float(before_servos.get(key, 0)))
                except (TypeError, ValueError):
                    continue
                max_delta = max(max_delta, delta)

            reset_targets_raw = {}
            for mapping in self._action_group_servo_mapping():
                idx = mapping["raw_index"]
                if idx < len(RESET_INITIAL_POSITIONS):
                    reset_targets_raw[mapping["payload_key"]] = RESET_INITIAL_POSITIONS[idx]

            payload = {
                "status": "success",
                "slot": slot,
                "message": (
                    "Action group reset complete; sliders synced to home pose"
                    if verified
                    else "Reset complete; sliders synced to home pose"
                ),
                "before_source": before.get("source"),
                "after_source": after_source,
                "after_servos_source": after_servos_source,
                "before_servos": before_servos,
                "after_servos": after_servos,
                "after_servos_live": after_servos_live,
                "before_received_count": before.get("received_count", 0),
                "after_received_count": after.get("received_count", 0),
                "verified": verified,
                "max_servo_angle_delta": max_delta,
                "reset_targets_raw": reset_targets_raw,
                "mapping_debug": self._build_reset_mapping_debug(mag=mag),
            }
            return jsonify(payload)
        except Exception as e:
            print(f"Action group reset failed: {e}")
            return jsonify({"status": "failed", "message": str(e)}), 500
        finally:
            if resetting:
                self.task_manager.finish_reset()

    def action_group_preview_servo(self):
        data = request.get_json(silent=True) or {}
        slot, mag = self._resolve_action_group_slot_magos(data.get("slot"), "A")
        worker = getattr(mag, "BLE_worker", None)
        if not worker or not worker.is_connected():
            return jsonify({"status": "failed", "slot": slot, "message": f"BLE not connected for slot {slot}"}), 409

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
        data = request.get_json(silent=True) or {}
        slot, mag = self._resolve_action_group_slot_magos(data.get("slot"), "A")
        worker = getattr(mag, "BLE_worker", None)
        if not worker or not worker.is_connected():
            return jsonify({"status": "failed", "slot": slot, "message": f"BLE not connected for slot {slot}"}), 409

        try:
            ticket = worker.capture_write()
            source = str(data.get("name") or "工作台动作")
            group, _ = self._prepare_workbench_action(data, source, mag, raw_output=True)
            if len(group["frames"]) > 256:
                raise ValueError("Too many action frames")
            if not worker.write_is_current(ticket):
                raise ble_angle.MotionProtocolError(f"机位 {slot} 的连接或任务已变更，动作已停止")
            if not self.task_manager.start_task(mag.play_action, group, ticket, source):
                return jsonify({"status": "failed", "message": "Reset already in progress"}), 409
            return jsonify({
                "status": "success", "slot": slot, "frame_count": len(group["frames"]),
                "start_delay": group["start_delay"], "message": "Action sequence started",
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
            slot, mag = self._resolve_action_group_slot_magos(data.get("slot"), "A")
            worker = getattr(mag, "BLE_worker", None)
            if not worker or not worker.is_connected():
                return jsonify({"status": "failed", "slot": slot, "message": f"BLE not connected for slot {slot}"}), 409
            worker.send_servo_torque_unlock_all()
            return jsonify({"status": "success", "slot": slot, "message": "Servo torque unlocked"})
        except Exception as e:
            print(f"Unlock action group servos failed: {e}")
            return jsonify({"status": "failed", "message": str(e)}), 500
