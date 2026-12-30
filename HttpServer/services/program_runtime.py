"""Run Blockly-generated Python with one namespace and one BLE context per task."""

import inspect
import threading
import time
from contextvars import copy_context

from HttpServer.mylib import BLE, Magos, ble_angle, ble_notes


_PROTOCOL_ERRORS = (ble_angle.MotionProtocolError, ble_notes.NoteProtocolError)


class SlotMagosMap:
    """Support both magos["H"].play_note(...) and legacy magos.play_note(...)."""

    __slots__ = ("_by",)

    def __init__(self, magos_by_slot):
        self._by = dict(magos_by_slot or {})

    def __getitem__(self, key):
        return self._by[str(key).strip().upper()]

    def _default_robot(self):
        if "A" in self._by:
            return self._by["A"]
        return next(iter(self._by.values()), None)

    def __getattr__(self, name):
        robot = self._default_robot()
        if hasattr(Magos.MagosRobot, name):
            member = getattr(Magos.MagosRobot, name)
            if not isinstance(member, property) and not inspect.isroutine(member):
                return member
            if robot is not None:
                return getattr(robot, name)
        elif robot is not None and hasattr(robot, name):
            return getattr(robot, name)
        raise AttributeError(f"'SlotMagosMap' object has no attribute '{name}'")


class _TaskTime:
    """Expose normal time functions, but let the task manager pause or cancel sleep."""

    def __init__(self, task_manager):
        self._task_mgr = task_manager
        self._original_time = time

    def sleep(self, seconds):
        if not self._task_mgr.smart_sleep(seconds):
            raise SystemExit("Task stopped")

    def __getattr__(self, name):
        return getattr(self._original_time, name)


def _run_parallel(branches, task_manager):
    if not isinstance(branches, (list, tuple)):
        raise TypeError("magos_parallel_wait_all expects list/tuple")
    if not task_manager.check_status():
        raise SystemExit("Task stopped by user")

    errors = []
    error_lock = threading.Lock()

    def run_branch(index, function):
        if not task_manager.check_status():
            return
        try:
            function()
        except (SystemExit, Exception) as exc:
            with error_lock:
                errors.append((index, exc))

    # Validate all branches before starting any. Each thread needs its own copy
    # of the parent's connection tickets and task stop signal.
    threads = []
    for index, function in enumerate(branches):
        if not callable(function):
            raise TypeError(f"magos_parallel_wait_all branch {index} is not callable")
        threads.append(threading.Thread(
            target=copy_context().run, args=(run_branch, index, function), daemon=True
        ))

    for thread in threads:
        if not task_manager.check_status():
            raise SystemExit("Task stopped by user")
        thread.start()
    for thread in threads:
        thread.join()

    if not errors:
        return True
    # Stopping takes priority over branch errors. Protocol failures must reach TaskManager.
    for _, error in errors:
        if isinstance(error, SystemExit):
            raise SystemExit(str(error) or "Task stopped by user")
    index, error = errors[0]
    if isinstance(error, _PROTOCOL_ERRORS):
        raise error
    raise RuntimeError(f"Parallel branch {index} failed: {error}")


class ProgramRuntime:
    """One execution, including nested shortcuts in the same Python namespace."""

    def __init__(
        self,
        task_manager,
        robots,
        *,
        input_tracker,
        shortcut_repo,
        root_shortcut_id,
        program_end_all,
    ):
        self._tasks = task_manager
        self._robots = robots
        self._input = input_tracker
        self._shortcuts = shortcut_repo
        self._call_stack = [root_shortcut_id] if root_shortcut_id else []
        self._output = []
        self._namespace = {
            "__builtins__": __builtins__,
            "print": self.custom_print,
            "magos": SlotMagosMap(robots),
            "time": _TaskTime(task_manager),
            "magos_key_pressed": self.magos_key_pressed,
            "magos_wait_key": self.magos_wait_key,
            "shortcut_action_start": self.shortcut_action_start,
            "magos_parallel_wait_all": self.magos_parallel_wait_all,
            "program_end_all": program_end_all,
        }

    def custom_print(self, *args, **kwargs):
        if not self._tasks.check_status():
            raise SystemExit("Task stopped by user")
        sep = kwargs.get("sep", " ")
        end = kwargs.get("end", "\n")
        self._output.append(sep.join(map(str, args)) + end)

    def magos_key_pressed(self, key):
        return self._input.pressed(key) if self._input is not None else False

    def magos_wait_key(self, key):
        return self._input.wait(key) if self._input is not None else False

    def magos_parallel_wait_all(self, branch_functions):
        return _run_parallel(branch_functions, self._tasks)

    def shortcut_action_start(self, shortcut_id):
        shortcut_id = str(shortcut_id or "").strip()
        if not shortcut_id:
            return
        if not self._shortcuts:
            raise RuntimeError("Shortcut runtime is not available")
        if shortcut_id in self._call_stack:
            raise RuntimeError(f"Recursive shortcut action detected: {shortcut_id}")
        if not self._tasks.check_status():
            raise SystemExit("Task stopped by user")

        nested = self._shortcuts.get_item(shortcut_id)
        if not nested:
            raise RuntimeError(f"Shortcut action not found: {shortcut_id}")
        self._call_stack.append(shortcut_id)
        try:
            exec(nested.execution_code, self._namespace)
        finally:
            self._call_stack.pop()

    def run(self, code: str, source: str) -> str:
        workers = [getattr(robot, "BLE_worker", None) for robot in self._robots.values()]
        tickets = {
            worker: worker.capture_write()
            for worker in workers if isinstance(worker, BLE.BLEWorker)
        }
        context = BLE.program_write_tickets.set(tickets)
        try:
            exec(code, self._namespace)
        except SystemExit:
            print(f"[{source}] code execution stopped by user")
        except _PROTOCOL_ERRORS:
            raise
        except Exception as exc:
            print(f"[{source}] code execution error: {exc}")
        finally:
            BLE.program_write_tickets.reset(context)
        return "".join(self._output)
