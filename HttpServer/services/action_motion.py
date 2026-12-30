"""Prepare action frames and read or apply calibrated robot poses."""

import threading
import time

from HttpServer.mylib import Magos, action_groups
from HttpServer.mylib.Magos import RESET_INITIAL_POSITIONS


class ActionMotion:
    """Prepare action frames and read or apply calibrated robot poses."""

    def _action_group_servo_mapping(self):
        # UI order runs from the left shoulder to the right hand.
        return [
            {"payload_key": action_groups.SERVO_KEYS[i],
             "clamp_key": action_groups.SERVO_CLAMP_KEYS[i], "raw_index": i}
            for i in reversed(range(len(action_groups.SERVO_KEYS)))
        ]

    def _raw_to_angle_value(self, servo_key, raw_value, mag=None):
        """Use the same integer targets as playback. Missing samples start at neutral."""
        if raw_value is None:
            return 90
        calibration = getattr(mag, "ServerClamp", Magos.MagosRobot.ServerClamp)[servo_key]
        return min(range(181), key=lambda a: abs(action_groups.angle_to_raw(a, calibration) - raw_value))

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

    def _reset_pose_report(self, mag, before: dict, snapshot: dict) -> dict:
        """Keep slider targets separate from the physical positions read back over BLE."""
        targets = self._build_action_group_pose_from_reset_targets(mag=mag)
        mapping = self._action_group_servo_mapping()
        live = str(snapshot.get("source") or "").lower() == "live"
        positions = snapshot.get("raw_positions", {})
        verified = live and all(
            positions.get(item["raw_index"]) == RESET_INITIAL_POSITIONS[item["raw_index"]]
            for item in mapping
        )

        max_delta = 0
        for key in before.keys() | targets.keys():
            try:
                delta = abs(float(targets.get(key, 0)) - float(before.get(key, 0)))
            except (TypeError, ValueError):
                continue
            max_delta = max(max_delta, delta)

        return {
            "before_source": "cache",
            "after_source": snapshot.get("source") if verified else "reset_target",
            "after_servos_source": "reset_target",
            "before_servos": before,
            "after_servos": targets,
            "after_servos_live": (snapshot.get("servos") or {}) if live else {},
            "before_received_count": 0,
            "after_received_count": snapshot.get("received_count", 0),
            "verified": verified,
            "max_servo_angle_delta": max_delta,
            "reset_targets_raw": {
                item["payload_key"]: RESET_INITIAL_POSITIONS[item["raw_index"]]
                for item in mapping if item["raw_index"] < len(RESET_INITIAL_POSITIONS)
            },
            "mapping_debug": self._build_reset_mapping_debug(mag=mag),
        }

    def _read_action_group_pose_snapshot(self, mag=None, timeout_ms=500):
        target_mag = mag or getattr(self, "magos", None)
        pose = self._build_action_group_pose(mag=target_mag)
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

    def _build_action_group_pose(self, mag=None):
        """Use original positions for joints missing from a partial BLE reply."""
        target = mag or getattr(self, "magos", None)
        robot = getattr(target, "robotData", None)
        positions = robot.workbench_positions() if robot else [None] * len(action_groups.SERVO_KEYS)
        return {
            item["payload_key"]: self._raw_to_angle_value(
                item["clamp_key"], positions[item["raw_index"]], mag=target
            )
            for item in self._action_group_servo_mapping()
        }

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
