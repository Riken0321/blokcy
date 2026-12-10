"""Prepare action frames and read or apply calibrated robot poses."""

import threading
import time

from HttpServer.mylib import Magos, action_groups, ble_angle
from HttpServer.mylib.Magos import RESET_INITIAL_POSITIONS


class ActionMotion:
    """Prepare action frames and read or apply calibrated robot poses."""

    def _normalize_action_group(self, payload, source, mag=None, preserve_raw=False, raw_output=False):
        get_default_speed = getattr(mag, "get_servo_speed_actual", Magos.get_global_servo_speed_actual)
        return action_groups.normalize_payload(
            payload, source=source, calibration=self._get_mag_server_clamp(mag),
            default_speed=get_default_speed(), preserve_raw=preserve_raw, raw_output=raw_output,
        )

    def _prepare_workbench_action(self, data, source, mag, *, raw_output=False):
        frames = data.get("frames")
        # Older workbench clients sent named slider positions and did not declare a unit.
        # Their numeric speed kept the legacy UI/actual compatibility convention.
        if "servos" in data or (
            isinstance(frames, list) and frames and isinstance(frames[0], dict)
            and "servos" in frames[0]
        ):
            frames = [data] if frames is None else frames
            if not isinstance(frames, list):
                raise ValueError("Invalid action frames")
            converted = []
            for index, frame in enumerate(frames, 1):
                servos = frame.get("servos") if isinstance(frame, dict) else None
                if not isinstance(servos, dict):
                    raise ValueError(f"{source} 第 {index} 帧缺少舵机位置")
                joint_angles = [
                    int(round(float(servos[key]))) if servos.get(key) is not None else None
                    for key in action_groups.SERVO_KEYS
                ]
                speed_input = frame.get("speed")
                converted.append({
                    "joint_angles": joint_angles,
                    "duration": float(frame.get("duration", 1.0)),
                    "speed": Magos.resolve_action_speed(speed_input) if speed_input is not None else None,
                    "emoji": Magos.normalize_action_emoji(frame.get("emoji")),
                    "action_name": frame.get("action_name") or frame.get("name"),
                })
            data = {
                **data, "frames": converted, "joint_angles_unit": "degree",
                "servo_ids": list(range(ble_angle.SERVO_COUNT)),
                "start_delay": Magos.normalize_action_start_delay(data.get("start_delay")),
            }
        return self._normalize_action_group(data, source, mag, raw_output=raw_output or data.get("joint_angles_unit") == "raw")

    def _get_mag_server_clamp(self, mag=None):
        target_mag = mag or getattr(self, "magos", None)
        if target_mag and hasattr(target_mag, "ServerClamp"):
            return target_mag.ServerClamp
        return {}

    def _angle_to_raw_value(self, servo_key: str, angle_value, mag=None) -> int:
        try:
            target = float(angle_value)
        except (TypeError, ValueError):
            raise ValueError(f"Invalid angle for {servo_key}")
        target = max(0.0, min(180.0, target))

        clamp = self._get_mag_server_clamp(mag)
        return int(round(Magos.interpolate_servo_position(target, clamp.get(servo_key, (500, 500, 500)))))

    def _default_action_joint_angles(self, mag=None):
        target_mag = mag or getattr(self, "magos", None)
        defaults = None
        try:
            if target_mag:
                defaults = target_mag.get_all_servos_positions()
        except Exception:
            defaults = None

        if isinstance(defaults, (list, tuple)):
            values = [int(v) if v is not None else 500 for v in defaults]
        else:
            values = []

        if len(values) < 10:
            values = []
            limits = []
            if target_mag and getattr(target_mag, "robotData", None):
                limits = getattr(target_mag.robotData, "raw_limits", []) or []
            for lo, hi in limits[:10]:
                values.append(int((int(lo) + int(hi)) / 2))
            while len(values) < 10:
                values.append(500)

        return values[:10]

    def _action_group_servo_mapping(self):
        return [
            {
                "payload_key": "left_shoulder",
                "clamp_key": "LeftShoulder",
                "raw_index": 5,
                "command_index": 5,
            },
            {
                "payload_key": "left_arm",
                "clamp_key": "LeftArm",
                "raw_index": 4,
                "command_index": 4,
            },
            {
                "payload_key": "left_hand",
                "clamp_key": "LeftHand",
                "raw_index": 3,
                "command_index": 3,
            },
            {
                "payload_key": "right_shoulder",
                "clamp_key": "RightShoulder",
                "raw_index": 2,
                "command_index": 2,
            },
            {
                "payload_key": "right_arm",
                "clamp_key": "RightArm",
                "raw_index": 1,
                "command_index": 1,
            },
            {
                "payload_key": "right_hand",
                "clamp_key": "RightHand",
                "raw_index": 0,
                "command_index": 0,
            },
        ]

    def _raw_to_angle_value(self, servo_key: str, raw_value, mag=None) -> int:
        try:
            raw_target = float(raw_value)
        except (TypeError, ValueError):
            return 90

        best_angle = 90
        best_error = float("inf")
        for angle in range(181):
            estimate_raw = self._angle_to_raw_value(servo_key, angle, mag=mag)
            error = abs(estimate_raw - raw_target)
            if error < best_error:
                best_error = error
                best_angle = angle
        return int(max(0, min(180, best_angle)))

    def _raw_to_ui_angle_for_action_group(
        self, mag, mapping, raw_value, prefer_robot_data=True
    ) -> int:
        raw_index = int(mapping.get("raw_index", 0))
        clamp_key = mapping.get("clamp_key", "")
        if prefer_robot_data and mag and getattr(mag, "robotData", None):
            rd = mag.robotData
            cached_angles = getattr(rd, "_last_position_angle", None)
            if isinstance(cached_angles, list) and raw_index < len(cached_angles):
                try:
                    ui_angle = int(cached_angles[raw_index])
                    return int(max(0, min(180, ui_angle)))
                except (TypeError, ValueError):
                    pass
        return self._raw_to_angle_value(clamp_key, raw_value, mag=mag)

    def _build_action_group_pose_from_reset_targets(self, mag=None):
        return {
            mapping["payload_key"]: self._raw_to_angle_value(
                mapping["clamp_key"], RESET_INITIAL_POSITIONS[mapping["raw_index"]], mag=mag,
            )
            for mapping in self._action_group_servo_mapping()
        }

    def _build_reset_mapping_debug(self, mag=None):
        rows = []
        positions = list(RESET_INITIAL_POSITIONS)
        angles = self._build_action_group_pose_from_reset_targets(mag)
        for mapping in self._action_group_servo_mapping():
            raw_index = mapping["raw_index"]
            reset_raw = positions[raw_index] if raw_index < len(positions) else None
            rows.append(
                {
                    "payload_key": mapping["payload_key"],
                    "raw_index": raw_index,
                    "reset_raw": reset_raw,
                    "ui_angle": angles[mapping["payload_key"]],
                }
            )
        return rows

    def _read_action_group_pose_snapshot(self, mag=None, timeout_ms=500):
        target_mag = mag or getattr(self, "magos", None)
        pose = self._build_action_group_pose(mag=target_mag, prefer_robot_data=False)
        worker = getattr(target_mag, "BLE_worker", None)
        if not worker or not worker.is_connected():
            return {"source": "cache", "servos": pose, "received_count": 0}

        with worker.pose_read_lock:
            ticket = worker.capture_write()
            received = {}
            done = threading.Event()
            base = worker.DEV_SERVO_BASE
            previous = worker.callbacks.get(base)
            timeout = max(0.05, float(timeout_ms) / 1000.0)

            def on_position(address, payload):
                if len(payload) != 2 or not worker.write_is_current(ticket):
                    return
                index = address - base
                value = int.from_bytes(payload, "little")
                if not 0 <= index < 10 or value == 0xFFFF:
                    return
                received[index] = value
                target_mag.robotData.update_single_angle(value, index)
                if len(received) == 10:
                    done.set()

            future = None
            try:
                worker.register_callback(base, on_position)
                future = worker.read_multiple(range(base, base + 10), ticket=ticket)
                if future.result(timeout=timeout):
                    done.wait(timeout)
            except Exception as error:
                if future is not None:
                    future.cancel()
                print(f"ActionGroup live pose refresh failed: {error}")
            finally:
                if previous is None:
                    worker.callbacks.pop(base, None)
                else:
                    worker.callbacks[base] = previous
            received = received.copy() if worker.write_is_current(ticket) else {}

        if received:
            target_mag._action_group_pose_cache_valid = True
        mapping = self._action_group_servo_mapping()
        for item in mapping:
            index = item["raw_index"]
            if index in received:
                pose[item["payload_key"]] = self._raw_to_angle_value(item["clamp_key"], received[index], mag=target_mag)
        enough = all(item["raw_index"] in received for item in mapping)
        return {"source": "live" if enough else "cache", "servos": pose, "received_count": len(received), "raw_positions": received}

    def _reset_slot_magos(self, slot, mag):
        if not mag:
            raise ValueError(f"Magos not initialized for slot {slot}")
        worker = getattr(mag, "BLE_worker", None)
        if not worker or not worker.is_connected():
            raise RuntimeError(f"BLE not connected for slot {slot}")
        mag.handle_reset()

    def _build_action_group_pose(self, mag=None, prefer_robot_data=True):
        target_mag = mag or getattr(self, "magos", None)
        joint_angles = self._default_action_joint_angles(mag=target_mag)
        if target_mag and getattr(target_mag, "robotData", None):
            try:
                raw_positions = target_mag.robotData.extractCurrent_rawPos()
                if isinstance(raw_positions, (list, tuple)) and len(raw_positions) >= 6:
                    joint_angles = [
                        int(v) if v is not None else 500 for v in raw_positions[:10]
                    ]
            except Exception:
                joint_angles = self._default_action_joint_angles(mag=target_mag)
        pose = {}
        for mapping in self._action_group_servo_mapping():
            raw_index = mapping["raw_index"]
            raw_value = joint_angles[raw_index] if raw_index < len(joint_angles) else 500
            pose[mapping["payload_key"]] = self._raw_to_ui_angle_for_action_group(
                target_mag, mapping, raw_value, prefer_robot_data=prefer_robot_data
            )
        return pose

    def _read_action_group_pose_snapshot_with_retries(
        self, mag=None, timeout_ms=1200, retries=3, interval_sec=0.4
    ):
        target_mag = mag or getattr(self, "magos", None)
        last_snapshot = None
        for attempt in range(max(1, int(retries))):
            if attempt > 0:
                time.sleep(max(0.05, float(interval_sec)))
            last_snapshot = self._read_action_group_pose_snapshot(
                mag=target_mag, timeout_ms=timeout_ms
            )
            if str(last_snapshot.get("source") or "").lower() == "live":
                return last_snapshot
        return last_snapshot or {
            "source": "cache",
            "servos": self._build_action_group_pose(mag=target_mag),
            "received_count": 0,
        }

    def _resolve_action_group_slot_magos(self, raw_slot, default="A"):
        requested = str(raw_slot or "").strip().upper()
        if requested and requested not in self.ROBOT_SLOTS:
            return requested, None
        slot = self._normalize_robot_slot(raw_slot, default)
        by_slot = getattr(self, "_magos_by_slot", {}) or {}
        mag = by_slot.get(slot) if by_slot or slot != "A" else getattr(self, "magos", None)
        return slot, mag
