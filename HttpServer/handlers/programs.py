"""Blockly task execution, slot selection and input-key handling."""

import inspect
import re
import threading
import time
from contextvars import copy_context

from flask import jsonify, request

from HttpServer.access_log import _access_logger
from HttpServer.handlers.shortcuts import ShortcutHandlers
from HttpServer.mylib import BLE, Magos, ble_angle, ble_notes
from HttpServer.mylib.InputKeys import KeyPressTracker, normalize_input_key


class SlotMagosMap:
    """exec 环境中的 magos：按槽位下标访问，如 magos['A']。"""

    __slots__ = ("_by",)

    def __init__(self, magos_by_slot):
        self._by = dict(magos_by_slot or {})

    def __getitem__(self, key):
        k = str(key).strip().upper()
        if k not in self._by:
            raise KeyError(k)
        return self._by[k]

    def _default_robot(self):
        # 兼容旧代码：优先回退到 A 槽；若不存在则取第一个可用槽位
        if "A" in self._by:
            return self._by["A"]
        for _, robot in self._by.items():
            return robot
        return None

    def __getattr__(self, name):
        # 兼容旧脚本：关节下标等类常量（LeftHand、Header…）来自 MagosRobot 类；方法绑定到默认槽位实例
        MagosRobot = Magos.MagosRobot
        robot = self._default_robot()
        if hasattr(MagosRobot, name):
            cls_attr = getattr(MagosRobot, name)
            if isinstance(cls_attr, property):
                if robot is None:
                    raise AttributeError(f"'SlotMagosMap' object has no attribute '{name}'")
                return getattr(robot, name)
            if inspect.isroutine(cls_attr):
                if robot is None:
                    raise AttributeError(f"'SlotMagosMap' object has no attribute '{name}'")
                return getattr(robot, name)
            return cls_attr
        if robot is not None and hasattr(robot, name):
            return getattr(robot, name)
        raise AttributeError(f"'SlotMagosMap' object has no attribute '{name}'")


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
        key = self._input_key_from_request()
        tracker = getattr(self, "input_key_tracker", None)
        if not key:
            return jsonify({"status": "failed", "message": "unsupported key"}), 400
        if tracker is None:
            return jsonify({"status": "failed", "message": "input tracker unavailable"}), 503
        tracker.feed_key_press(key, source="dom")
        return jsonify({"status": "accepted", "key": key})

    def input_key_release(self):
        key = self._input_key_from_request()
        tracker = getattr(self, "input_key_tracker", None)
        if not key:
            return jsonify({"status": "failed", "message": "unsupported key"}), 400
        if tracker is None:
            return jsonify({"status": "failed", "message": "input tracker unavailable"}), 503
        tracker.feed_key_release(key)
        return jsonify({"status": "accepted", "key": key})

    def input_key_clear(self):
        key = self._input_key_from_request()
        tracker = getattr(self, "input_key_tracker", None)
        if not key:
            return jsonify({"status": "failed", "message": "unsupported key"}), 400
        if tracker is None:
            return jsonify({"status": "failed", "message": "input key tracker unavailable"}), 503
        tracker.clear_key(key)
        return jsonify({"status": "accepted", "key": key})

    def _init_input_keys_runtime(self):
        self.input_key_tracker = KeyPressTracker(
            stop_checker=lambda: self.task_manager.check_status(),
            consume_callback=self._log_input_key_consumed,
        )
        self.input_key_tracker.start()

    def _extract_slots_from_execution_code(self, execution_code: str):
        code = str(execution_code or "")
        matches = re.findall(r"""magos\[\s*['"]([A-Za-z])['"]\s*\]""", code)
        slots = []
        for raw in matches:
            slot = self._normalize_robot_slot(raw, "")
            if slot and slot not in slots:
                slots.append(slot)
        return slots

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

    def _build_python_task_runner(
        self,
        code: str,
        source: str = "manual",
        root_shortcut_id: str = "",
        target_slots=None,
        slot_remap=None,
        execution_override_code: str = "",
    ):
        execution_code = str(code or "")
        execution_to_run = str(execution_override_code or "").strip()
        if not execution_to_run:
            execution_to_run = self._remap_slots_in_execution_code(
                execution_code, slot_remap
            )
        root_sid = str(root_shortcut_id or "").strip()

        def run_code():
            output_lines = []
            call_stack = []
            if root_sid:
                call_stack.append(root_sid)

            def custom_print(*args, **kwargs):
                sep = kwargs.get("sep", " ")
                end = kwargs.get("end", "\n")
                if not self.task_manager.check_status():
                    raise SystemExit("Task stopped by user")
                output_lines.append(sep.join(map(str, args)) + end)

            class TimeWrapper:
                def __init__(self, original_time, task_mgr):
                    self._original_time = original_time
                    self._task_mgr = task_mgr

                def sleep(self, seconds):
                    if not self._task_mgr.smart_sleep(seconds):
                        raise SystemExit("Task stopped")

                def __getattr__(self, name):
                    return getattr(self._original_time, name)

            magos_source = getattr(self, "_magos_by_slot", {}) or {}
            if target_slots:
                try:
                    allowed = {
                        self._normalize_robot_slot(s, "")
                        for s in (target_slots or [])
                        if str(s or "").strip()
                    }
                except Exception:
                    allowed = set()
                if allowed:
                    magos_source = {
                        k: v for k, v in magos_source.items() if k in allowed
                    }

            env = {
                "__builtins__": __builtins__,
                "print": custom_print,
                "magos": SlotMagosMap(magos_source),
                "time": TimeWrapper(time, self.task_manager),
            }

            input_tracker = getattr(self, "input_key_tracker", None)

            def magos_key_pressed(key):
                if input_tracker is None:
                    return False
                return input_tracker.pressed(key)

            def magos_wait_key(key):
                if input_tracker is None:
                    return False
                return input_tracker.wait(key)

            env["magos_key_pressed"] = magos_key_pressed
            env["magos_wait_key"] = magos_wait_key

            def magos_parallel_wait_all(branch_functions):
                if not isinstance(branch_functions, (list, tuple)):
                    raise TypeError("magos_parallel_wait_all expects list/tuple")
                task_mgr = self.task_manager
                if not task_mgr.check_status():
                    raise SystemExit("Task stopped by user")

                errors = []
                err_lock = threading.Lock()

                class _ParallelBranchThread(threading.Thread):
                    def __init__(self, idx, fn):
                        super().__init__(daemon=True)
                        self.idx = idx
                        self.fn = fn
                        self.context = copy_context()

                    def run(self):
                        self.context.run(self._run_branch)

                    def _run_branch(self):
                        if not task_mgr.check_status():
                            return
                        try:
                            self.fn()
                        except SystemExit as e:
                            with err_lock:
                                errors.append(("stopped", self.idx, e))
                        except Exception as e:
                            with err_lock:
                                errors.append(("error", self.idx, e))

                threads = []
                for idx, fn in enumerate(branch_functions):
                    if not callable(fn):
                        raise TypeError(
                            f"magos_parallel_wait_all branch {idx} is not callable"
                        )
                    threads.append(_ParallelBranchThread(idx, fn))

                for t in threads:
                    if not task_mgr.check_status():
                        raise SystemExit("Task stopped by user")
                    t.start()
                for t in threads:
                    t.join()

                if errors:
                    for kind, _idx, err in errors:
                        if kind == "stopped":
                            raise SystemExit(str(err) or "Task stopped by user")
                    first = errors[0]
                    if isinstance(first[2], (ble_angle.MotionProtocolError, ble_notes.NoteProtocolError)):
                        raise first[2]
                    raise RuntimeError(
                        f"Parallel branch {first[1]} failed: {first[2]}"
                    )
                return True

            def shortcut_action_start(shortcut_id):
                sid = str(shortcut_id or "").strip()
                if not sid:
                    return
                if not getattr(self, "shortcut_repo", None):
                    raise RuntimeError("Shortcut runtime is not available")
                if sid in call_stack:
                    raise RuntimeError(f"Recursive shortcut action detected: {sid}")
                if not self.task_manager.check_status():
                    raise SystemExit("Task stopped by user")

                nested = self.shortcut_repo.get_item(sid)
                if not nested:
                    raise RuntimeError(f"Shortcut action not found: {sid}")

                call_stack.append(sid)
                try:
                    exec(nested.execution_code, env)
                finally:
                    call_stack.pop()

            def program_end_all():
                return Magos.program_end_all(
                    getattr(self, "_magos_by_slot", {}) or {},
                    self.task_manager,
                )

            env["shortcut_action_start"] = shortcut_action_start
            env["magos_parallel_wait_all"] = magos_parallel_wait_all
            env["program_end_all"] = program_end_all

            workers = [getattr(robot, "BLE_worker", None) for robot in magos_source.values()]
            tickets = {worker: worker.capture_write() for worker in workers if isinstance(worker, BLE.BLEWorker)}
            context = BLE.program_write_tickets.set(tickets)
            try:
                exec(execution_to_run, env)
            except SystemExit:
                print(f"[{source}] code execution stopped by user")
            except (ble_angle.MotionProtocolError, ble_notes.NoteProtocolError):
                raise
            except Exception as e:
                print(f"[{source}] code execution error: {e}")
            finally:
                BLE.program_write_tickets.reset(context)

            return "".join(output_lines)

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
