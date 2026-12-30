"""Blockly task execution, slot selection and input-key handling."""

import re

from flask import jsonify, request

from HttpServer.access_log import _access_logger
from HttpServer.handlers.shortcuts import ShortcutHandlers
from HttpServer.mylib import Magos
from HttpServer.mylib.InputKeys import KeyPressTracker, normalize_input_key
from HttpServer.services.program_runtime import ProgramRuntime, SlotMagosMap

__all__ = ["ProgramHandlers", "SlotMagosMap"]


class ProgramHandlers(ShortcutHandlers):
    """Blockly task execution, slot selection and input-key handling."""

    def pause_task(self):
        if self.task_manager.pause_task():
            # Stop background music when pausing
            if hasattr(self, "magos") and self.magos:
                self._stop_music_on_connected_slots()
            return jsonify({"status": "success", "message": "Task paused"})
        return jsonify({"status": "failed", "message": "No running task or already paused"})

    def resume_task(self):
        if self.task_manager.resume_task():
            return jsonify({"status": "success", "message": "Task resumed"})
        return jsonify({"status": "failed", "message": "No running task or already running"})

    def stop_task(self):
        if self.task_manager.stop_task():
            if hasattr(self, "magos") and self.magos:
                self._stop_music_on_connected_slots()
            return jsonify({"status": "success", "message": "Task stopped"})
        return jsonify({"status": "failed", "message": "No running task"})

    def _log_input_key_consumed(self, key: str, source: str, consumer: str) -> None:
        _access_logger.info(
            "Input key consumed key=%s source=%s consumer=%s",
            key,
            source or "tracker",
            consumer,
        )

    def _input_key_from_request(self):
        payload = request.get_json(silent=True) or {}
        return normalize_input_key(payload.get("key"))

    def input_key_press(self):
        return self._handle_input_key("press")

    def input_key_release(self):
        return self._handle_input_key("release")

    def input_key_clear(self):
        return self._handle_input_key("clear")

    def _handle_input_key(self, action: str):
        key = self._input_key_from_request()
        if not key:
            return jsonify(status="failed", message="unsupported key"), 400
        tracker = getattr(self, "input_key_tracker", None)
        if tracker is None:
            message = "input key tracker unavailable" if action == "clear" else "input tracker unavailable"
            return jsonify(status="failed", message=message), 503

        if action == "press":
            tracker.feed_key_press(key, source="dom")
        elif action == "release":
            tracker.feed_key_release(key)
        elif action == "clear":
            tracker.clear_key(key)
        return jsonify(status="accepted", key=key)

    def _init_input_keys_runtime(self):
        self.input_key_tracker = KeyPressTracker(
            stop_checker=lambda: self.task_manager.check_status(),
            consume_callback=self._log_input_key_consumed,
        )
        self.input_key_tracker.start()

    def _extract_slots_from_execution_code(self, execution_code: str):
        code = str(execution_code or "")
        matches = re.findall(r"""magos\[\s*['"]([A-Za-z])['"]\s*\]""", code)
        return self._unique_robot_slots(matches)

    def _remap_slots_in_execution_code(self, execution_code: str, slot_map):
        code = str(execution_code or "")
        mapping = dict(slot_map or {})
        if not mapping:
            return code

        def _replace(match):
            quote = match.group(1)
            src = str(match.group(2) or "").upper()
            dst = mapping.get(src, src)
            return f'magos[{quote}{dst}{quote}]'

        return re.sub(
            r"""magos\[\s*(['"])([A-Za-z])\1\s*\]""",
            _replace,
            code,
        )

    def _program_robots(self, target_slots):
        robots = getattr(self, "_magos_by_slot", {}) or {}
        if not target_slots:
            return robots
        try:
            allowed = {
                self._normalize_robot_slot(slot, "")
                for slot in target_slots if str(slot or "").strip()
            }
        except Exception:
            return robots
        if not allowed:
            return robots
        return {slot: robot for slot, robot in robots.items() if slot in allowed}

    def _build_python_task_runner(
        self,
        code: str,
        source: str = "manual",
        root_shortcut_id: str = "",
        target_slots=None,
        slot_remap=None,
        execution_override_code: str = "",
    ):
        execution = str(execution_override_code or "").strip()
        if not execution:
            execution = self._remap_slots_in_execution_code(str(code or ""), slot_remap)
        root_id = str(root_shortcut_id or "").strip()

        def program_end_all():
            # Even a slot-limited shortcut can request a stop for the whole fleet.
            return Magos.program_end_all(
                getattr(self, "_magos_by_slot", {}) or {}, self.task_manager
            )

        def run_code():
            runtime = ProgramRuntime(
                self.task_manager,
                self._program_robots(target_slots),
                input_tracker=getattr(self, "input_key_tracker", None),
                shortcut_repo=getattr(self, "shortcut_repo", None),
                root_shortcut_id=root_id,
                program_end_all=program_end_all,
            )
            return runtime.run(execution, source)

        return run_code

    def _run_python_code_task(
        self,
        code: str,
        source: str = "manual",
        root_shortcut_id: str = "",
        target_slots=None,
        slot_remap=None,
        execution_override_code: str = "",
    ):
        runner = self._build_python_task_runner(
            code=code,
            source=source,
            root_shortcut_id=root_shortcut_id,
            target_slots=target_slots,
            slot_remap=slot_remap,
            execution_override_code=execution_override_code,
        )
        return self.task_manager.start_task(runner)

    def RunPythonCode(self):
        """运行传来的Python代码"""
        if self._is_blockly_mode_locked():
            return jsonify(
                {
                    "status": "failed",
                    "reason": "control_mode_llm",
                    "message": "Blockly execution is locked while a connected robot is in LLM mode",
                }
            ), 423
        code = request.json.get("code")
        if not code:
            return jsonify({"status": "failed", "message": "No code provided"}), 400

        if self._run_python_code_task(code=code, source="manual"):
            return jsonify({"status": "success", "message": "Task started"})
        else:
            return jsonify({"status": "failed", "message": "Failed to start task"}), 500
