import threading
import time
import ctypes
import inspect
from contextvars import ContextVar

from HttpServer.mylib.ble_angle import MotionProtocolError
from HttpServer.mylib.ble_notes import NoteProtocolError

task_stop_signal = ContextVar("task_stop_signal", default=None)

class TaskManager:
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super(TaskManager, cls).__new__(cls)
                cls._instance._init()
            return cls._instance

    def _init(self):
        self.current_thread = None
        self._state_lock = threading.Lock()
        self._reset_in_progress = False
        self.pause_event = threading.Event()
        self.stop_event = threading.Event()
        self.pause_event.set() # 初始状态为非暂停（set为True表示放行）
        self.is_running = False
        self.status_code = "idle" # 新增状态码：idle, running, paused, done, error
        self.motion_error = ""

    def start_task(self, target_func, *args, **kwargs):
        """启动新任务，如果已有任务在运行，先停止它"""
        self.stop_task()
        with self._state_lock:
            if self._reset_in_progress:
                return False
            self.stop_event.set()
            self.stop_event = threading.Event()
            self.pause_event.set()
            self.is_running = True
            self.status_code = "running"
            self.motion_error = ""
            self.current_thread = threading.Thread(
                target=self._run_wrapper,
                args=(self.stop_event, target_func, args, kwargs),
                daemon=True,
            )
            self.current_thread.start()
        return True

    def _run_wrapper(self, stop_event, target_func, args, kwargs):
        context = task_stop_signal.set(stop_event)
        status = "done"
        motion_error = ""
        try:
            target_func(*args, **kwargs)
        except SystemExit:
            print("任务被强制终止")
            status = "idle"
        except Exception as e:
            print(f"任务执行出错: {e}")
            status = "error"
            if isinstance(e, (MotionProtocolError, NoteProtocolError)):
                motion_error = str(e)
        finally:
            task_stop_signal.reset(context)
            with self._state_lock:
                if self.current_thread is threading.current_thread():
                    self.status_code = "idle" if stop_event.is_set() else status
                    self.motion_error = "" if stop_event.is_set() else motion_error
                    self.is_running = False
                    self.current_thread = None

    def pause_task(self):
        """暂停当前任务"""
        with self._state_lock:
            if not self.is_running:
                return False
            self.pause_event.clear()
            self.status_code = "paused"
            return True

    def resume_task(self):
        """恢复当前任务"""
        with self._state_lock:
            if not self.is_running:
                return False
            self.pause_event.set()
            self.status_code = "running"
            return True

    def stop_task(self):
        """停止当前任务"""
        with self._state_lock:
            thread = self._request_stop_locked()
        if thread and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        return thread is not None

    def _request_stop_locked(self):
        thread = self.current_thread if self.is_running else None
        self.stop_event.set()
        self.pause_event.set()
        if thread:
            self.is_running = False
            self.status_code = "idle"
        return thread

    def begin_reset(self):
        with self._state_lock:
            if self._reset_in_progress:
                return False
            self._reset_in_progress = True
            self._request_stop_locked()
            self.motion_error = ""
            return True

    def finish_reset(self):
        with self._state_lock:
            self._reset_in_progress = False

    def check_status(self):
        """
        在耗时操作中调用此方法，用于响应暂停和停止
        返回: True 继续执行, False 应停止执行
        """
        stop_event = task_stop_signal.get() or self.stop_event
        if stop_event.is_set():
            # 抛出异常以中断执行流，或者返回False由调用者处理
            # 这里选择返回False，由调用者决定如何退出
            return False
            
        # 如果暂停了，这里会阻塞，直到resume
        self.pause_event.wait()
        
        # 再次检查停止，因为在暂停期间可能被停止
        if stop_event.is_set():
            return False
            
        return True

    def smart_sleep(self, duration):
        """
        可中断的睡眠，支持暂停和停止
        """
        start_time = time.time()
        while time.time() - start_time < duration:
            if not self.check_status():
                return False
            # 短暂睡眠以保持响应性
            time.sleep(0.1) 
        return True

    # 辅助方法：强制终止线程（慎用）
    def _async_raise(self, tid, exctype):
        tid = ctypes.c_long(tid)
        if not inspect.isclass(exctype):
            exctype = type(exctype)
        res = ctypes.pythonapi.PyThreadState_SetAsyncExc(tid, ctypes.py_object(exctype))
        if res == 0:
            return # 无效的线程ID
        elif res != 1:
            ctypes.pythonapi.PyThreadState_SetAsyncExc(tid, None)
            raise SystemError("PyThreadState_SetAsyncExc failed")
