import threading
import time
from threading import Thread

from HttpServer.mylib import robot_data, BLE, ESP_BLE
import asyncio
import json
import os
import re
import sys
import math

from opencc import OpenCC

# 获取当前脚本的绝对路径
current_script_path = os.path.abspath(__file__)
# 获取当前脚本所在的目录（mylib 文件夹）
current_dir = os.path.dirname(current_script_path)
# 向上移动一级到 HttpServer 文件夹
http_server_dir = os.path.dirname(current_dir)
# 构建 actions_group 文件夹的完整路径（源码模式 / PyInstaller 出厂 seed 源）
actions_group_path = os.path.join(http_server_dir, "actions_group")

GLOBAL_SERVO_SPEED_UI_DEFAULT = 30
MOTION_FRAME_SETTLE_SECONDS = 0.3
_global_servo_speed_ui = GLOBAL_SERVO_SPEED_UI_DEFAULT
_global_servo_speed_lock = threading.Lock()


def normalize_global_servo_speed_ui(value):
    """Validate the user-facing integer speed range without silently clamping."""
    if isinstance(value, bool):
        raise ValueError("ui_speed must be an integer between 1 and 100")
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        raise ValueError("ui_speed must be an integer between 1 and 100")
    if not numeric.is_integer():
        raise ValueError("ui_speed must be an integer between 1 and 100")
    ui_speed = int(numeric)
    if not 1 <= ui_speed <= 100:
        raise ValueError("ui_speed must be between 1 and 100")
    return ui_speed


def servo_speed_actual_from_ui(value):
    """Single source of truth: UI 1..100 maps to servo speed 10..1000."""
    return normalize_global_servo_speed_ui(value) * 10


def resolve_action_speed(value=None):
    """Resolve action JSON speed using UI-speed/actual-speed compatibility rules."""
    if value is None or value == "":
        return 300
    if isinstance(value, bool):
        raise ValueError("action speed must be numeric")
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        raise ValueError("action speed must be numeric")
    if not math.isfinite(numeric):
        raise ValueError("action speed must be finite")
    if numeric <= 100:
        ui_speed = max(1, min(100, int(math.floor(numeric + 0.5))))
        return ui_speed * 10
    return max(10, min(1000, int(math.floor(numeric + 0.5))))


def normalize_action_start_delay(value=None):
    """Validate the action-group pre-roll delay in seconds."""
    if value is None or value == "":
        return 0.0
    if isinstance(value, bool):
        raise ValueError("start_delay must be numeric")
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        raise ValueError("start_delay must be numeric")
    if not math.isfinite(numeric) or not 0.0 <= numeric <= 120.0:
        raise ValueError("start_delay must be between 0 and 120 seconds")
    return numeric


def parse_action_group_payload(payload):
    """Return (start_delay, frames) for a legacy array or wrapped action group."""
    if isinstance(payload, list):
        return 0.0, payload
    if isinstance(payload, dict):
        frames = payload.get("frames")
        if not isinstance(frames, list):
            raise ValueError("action group frames must be a list")
        return normalize_action_start_delay(payload.get("start_delay")), frames
    raise ValueError("action group payload must be an array or object")


def normalize_action_emoji(value=None):
    """Return an optional action-face id; missing/null/empty means unchanged."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("emoji must be an integer between 0 and 7")
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        raise ValueError("emoji must be an integer between 0 and 7")
    if not math.isfinite(numeric) or not numeric.is_integer() or not 0 <= numeric <= 7:
        raise ValueError("emoji must be an integer between 0 and 7")
    return int(numeric)


def set_global_servo_speed_ui(value):
    global _global_servo_speed_ui
    ui_speed = normalize_global_servo_speed_ui(value)
    with _global_servo_speed_lock:
        _global_servo_speed_ui = ui_speed
    return ui_speed


def get_global_servo_speed_ui():
    with _global_servo_speed_lock:
        return _global_servo_speed_ui


def get_global_servo_speed_actual():
    return servo_speed_actual_from_ui(get_global_servo_speed_ui())

# 复位下发目标 raw（逻辑索引 0-9，与 handle_reset 一致）
RESET_INITIAL_POSITIONS = [
    587,
    381,
    531,
    521,
    594,
    492,
    518,
    1000,
    591,
    591,
]


def resolve_actions_group_dir():
    """运行时可写的动作组目录；frozen 时与 exe 同目录，避免读 _MEI 临时路径。"""
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable)
        if exe_dir:
            return os.path.join(exe_dir, "actions_group")
    return actions_group_path


# TTS：整段组帧后可按 ATT MTU 分片下发；Data ≤1024 UTF-8。
TTS_MAX_UTF8 = 1024
TTS_WRITE_TIMEOUT_SEC = 3.0
_tts_tw2sp = OpenCC("tw2sp")
RESET_TORQUE_UNLOCK_DELAY_SEC = 3.0


def _tts_write_timeout_sec(payload_bytes: int) -> float:
    """按载荷放大写超时（多 GATT 片往返，不含整段朗读时间）。"""
    n = max(0, int(payload_bytes))
    # ~253B/片 @ MTU256 → 每片预留余量；下限保持原 3s
    return max(TTS_WRITE_TIMEOUT_SEC, 3.0 + (n / 200.0) * 1.5)


def _truncate_utf8_bytes(payload: bytes, max_bytes: int) -> tuple:
    """按 UTF-8 字符边界截断到 max_bytes；返回 (bytes, truncated: bool)。"""
    if max_bytes < 0:
        raise ValueError("max_bytes must be >= 0")
    if len(payload) <= max_bytes:
        return payload, False
    truncated = payload[:max_bytes]
    while truncated:
        try:
            truncated.decode("utf-8")
            break
        except UnicodeDecodeError:
            truncated = truncated[:-1]
    return truncated, True


def _split_tts_utf8_chunks(text: str, max_bytes: int = TTS_MAX_UTF8) -> list:
    """按句末、逗号、UTF-8 字符边界的优先级切成不超过 max_bytes 的块。"""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be > 0")
    remaining = str(text or "")
    chunks = []
    while remaining:
        raw = remaining.encode("utf-8")
        if len(raw) <= max_bytes:
            chunks.append(raw)
            break

        window, _ = _truncate_utf8_bytes(raw, max_bytes)
        window_text = window.decode("utf-8")
        strong_cut = max((window_text.rfind(mark) for mark in "。？！.!?"), default=-1)
        comma_cut = max((window_text.rfind(mark) for mark in "，,"), default=-1)
        cut = strong_cut if strong_cut >= 0 else comma_cut
        chunk_text = window_text[:cut + 1] if cut >= 0 else window_text
        chunks.append(chunk_text.encode("utf-8"))
        remaining = remaining[len(chunk_text):]
    return chunks


def _tts_playback_timeout_sec(payload: bytes) -> float:
    """固件播完通知超时：按 UTF-8 字节/3 估算字符数。"""
    return (len(payload) / 3.0) * 0.25 + 5.0


def _tts_frame_preview_hex(payload: bytes) -> str:
    """与 BLEWorker.write_tts 组帧一致的预览（u16 LE Len）。"""
    if len(payload) > TTS_MAX_UTF8:
        return f"N/A (payload_bytes={len(payload)}>{TTS_MAX_UTF8})"
    frame = bytearray()
    frame.extend(b"\xaa\x55")
    frame.append(0x02)
    frame.append(0xB1)
    frame.extend(len(payload).to_bytes(2, "little"))
    frame.extend(payload)
    frame.extend(b"\x0d\x0a")
    return frame.hex()


def program_end_all(magos_by_slot, task_manager=None):
    """等待一次后，解除所有当前已连接机器人舵机扭矩。"""
    if task_manager:
        if not task_manager.smart_sleep(3.0):
            print("[Magos] Task stopped before program_end_all unlock.")
            return []
    else:
        time.sleep(3.0)

    unlocked_slots = []
    for slot, robot in (magos_by_slot or {}).items():
        worker = getattr(robot, "BLE_worker", None)
        try:
            is_connected = bool(worker and worker.is_connected())
        except Exception:
            is_connected = False
        if not is_connected:
            continue
        worker.send_servo_torque_unlock_all()
        unlocked_slots.append(str(slot))
    return unlocked_slots


class MagosRobot:
    # region 常量设置
    RightHand = 0  # 对应一号舵机 (DEV_SERVO_1)
    RightArm = 1  # 对应二号舵机 (DEV_SERVO_2)
    RightShoulder = 2  # 对应三号舵机 (DEV_SERVO_3)
    LeftHand = 3  # 对应四号舵机 (DEV_SERVO_4)
    LeftArm = 4  # 对应五号舵机 (DEV_SERVO_5)
    LeftShoulder = 5  # 对应六号舵机 (DEV_SERVO_6)
    Header = 6  # 对应七号舵机 (DEV_SERVO_7)
    Base = 7  # 对应八号舵机 (DEV_SERVO_8)
    Body = 8  # 对应九号舵机 (DEV_SERVO_9)

    ServerClamp = {
        "RightHand": (647, 392, 137),       # 1号舵机 DEV_SERVO_1
        "RightArm": (279, 534, 789),        # 2号舵机 DEV_SERVO_2
        "RightShoulder": (317, 572, 827),   # 3号舵机 DEV_SERVO_3
        "LeftHand": (417, 672, 927),        # 4号舵机 DEV_SERVO_4
        "LeftArm": (708, 453, 198),         # 5号舵机 DEV_SERVO_5
        "LeftShoulder": (706, 451, 196),    # 6号舵机 DEV_SERVO_6
        "Header": (460, 500, 540),          # 7号舵机 DEV_SERVO_7；8号底座/9号身体无独立表，复用此项
    }

    # endregion
    def __init__(self, _BLE_worker, _task_manager=None, slot_id="A"):
        self.BLE_worker = _BLE_worker
        self.slot_id = str(slot_id or "A").strip().upper() or "A"
        self.task_manager = _task_manager  # 注入任务管理器
        self.index_mapping = {
            # 0: 3,  # 界面右手 -> 实际左手
            # 1: 4,  # 界面右肩 -> 实际左肩
            # 2: 5,  # 界面右臂 -> 实际左臂
            # 3: 0,  # 界面左手 -> 实际右手
            # 4: 1,  # 界面左肩 -> 实际右肩
            # 5: 2   # 界面左臂 -> 实际右臂
        }

        # 机器人数据(数据管理类)
        self.robotData = robot_data.RobotData()
        self.robotData_upper = robot_data.RobotData()

        # 创建反向映射字典（实际索引->界面索引）
        self.reverse_mapping = {v: k for k, v in self.index_mapping.items()}
        # 添加错误处理相关属性
        self.connection_retry_count = 0
        self.max_connection_retries = 3
        self.working_servos = [True] * self.robotData.num_servos  # 跟踪哪些舵机正常工作
        self.communication_errors = [
            0
        ] * self.robotData.num_servos  # 每个舵机的通信错误次数
        self.max_errors = 5  # 舵机连续错误容忍次数
        self._play_audio_lock = threading.Lock()
        self._reset_unlock_timer_lock = threading.Lock()
        self._reset_unlock_timer = None

    def _cancel_reset_torque_unlock(self):
        with self._reset_unlock_timer_lock:
            timer = self._reset_unlock_timer
            self._reset_unlock_timer = None
            if timer is not None:
                timer.cancel()
        if timer is not None:
            print(f"[SYSTEM] slot={self.slot_id} 已取消旧的复位解锁定时器。")

    def _run_reset_torque_unlock(self, timer):
        with self._reset_unlock_timer_lock:
            if self._reset_unlock_timer is not timer:
                return
            self._reset_unlock_timer = None
            worker = self.BLE_worker
            try:
                is_connected = bool(worker and worker.is_connected())
            except Exception as e:
                print(f"[SYSTEM] slot={self.slot_id} 复位解锁连接检查失败，已跳过: {e}")
                return
            if not is_connected:
                print(f"[SYSTEM] slot={self.slot_id} BLE 已断开，跳过复位解锁帧。")
                return
            try:
                worker.send_servo_torque_unlock_all()
                print(f"[SYSTEM] slot={self.slot_id} 已发送复位解锁帧。")
            except Exception as e:
                print(f"[SYSTEM] slot={self.slot_id} 复位解锁帧发送失败: {e}")

    def _schedule_reset_torque_unlock(self):
        timer = None
        timer = threading.Timer(
            RESET_TORQUE_UNLOCK_DELAY_SEC,
            lambda: self._run_reset_torque_unlock(timer),
        )
        timer.daemon = True
        with self._reset_unlock_timer_lock:
            previous = self._reset_unlock_timer
            if previous is not None:
                previous.cancel()
            self._reset_unlock_timer = timer
        if previous is not None:
            print(f"[SYSTEM] slot={self.slot_id} 已替换旧的复位解锁定时器。")
        timer.start()
        print(
            f"[SYSTEM] slot={self.slot_id} 已调度归位后 "
            f"{RESET_TORQUE_UNLOCK_DELAY_SEC:.1f}s 解锁。"
        )

    def wifi_reset(self):
        """发送机器人WIFI重置指令"""
        if self.BLE_worker:
            self.BLE_worker.send_wifi_reset()
            return True
        return False

    def send_wifi_config(self, ssid, password):
        """发送WIFI账号密码配置"""
        if self.BLE_worker:
            self.BLE_worker.send_wifi_config(ssid, password)
            return True
        return False

    def apply_reset_positions_to_cache(self):
        """将复位目标 raw 写回 robotData，供动作组 UI 读姿与缓存一致。"""
        if not getattr(self, "robotData", None):
            return
        for i, raw in enumerate(RESET_INITIAL_POSITIONS):
            actual_index = self.index_mapping.get(i, i)
            try:
                self.robotData.update_single_angle(int(raw), int(actual_index))
            except Exception as e:
                print(f"[SYSTEM] apply_reset_positions_to_cache index={i}: {e}")

    # 复位逻辑
    def handle_reset(self):
        """处理复位逻辑，强制停止当前任务并复位舵机"""
        # 连续复位只保留最后一次：新复位开始时先取消上次尚未触发的解锁。
        self._cancel_reset_torque_unlock()

        # 复位开始，锁定电量
        if self.BLE_worker:
            self.BLE_worker.set_battery_update_pause(True)

        initial_positions = list(RESET_INITIAL_POSITIONS)
        duration = 1.0 # 复位动作耗时1秒
        
        # 如果有正在运行的任务，先强制停止它
        if self.task_manager and self.task_manager.is_running:
             print("[SYSTEM] 发现正在运行的任务，正在停止...")
             self.task_manager.stop_task()
             # 给一点时间让线程退出
             time.sleep(0.5)

        try:
            # 简单复位：直接发送目标位置，避免调用 _execute_motion_frame 导致在停止状态下直接返回而不执行
            print("[SYSTEM] 执行快速复位...")
            
            if self.BLE_worker:
                bulk_list = []
                # 获取舵机基地址，默认为1
                base_addr = getattr(self.BLE_worker, 'DEV_SERVO_BASE', 1)
                
                # 设定复位速度 (步/s)，假设最大行程1000，1秒完成，则速度约1000。保守取800。
                reset_speed = 800
                
                for i, angle in enumerate(initial_positions):
                     actual_index = self.index_mapping.get(i, i)
                     
                     # 构建 4 字节数据: 角度(2B) + 速度(2B)
                     angle_bytes = int(angle).to_bytes(2, "little")
                     speed_bytes = int(reset_speed).to_bytes(2, "little")
                     data = list(angle_bytes + speed_bytes)
                     
                     # 加上基地址偏移
                     bulk_list.append((actual_index + base_addr, data))
                
                self.BLE_worker.write_multiple(bulk_list)
                
                # 增加短暂延时，避免指令冲突
                time.sleep(0.2)
                
                # 关闭音乐
                self.stop_background_audio()
                
                time.sleep(duration) # 给一点时间让舵机归位
                self.apply_reset_positions_to_cache()
                self._schedule_reset_torque_unlock()
        except Exception as e:
            print(f"[SYSTEM] 复位过程中舵机控制出错: {e}")

        # 3. 状态变更 (如果需要修改全局 status，需确认 status 定义位置，这里假设在 RobotData 或自身属性中)
        # self.status = 0 # IDLE
        
        # 复位结束，恢复电量更新（延迟3秒）
        if self.BLE_worker:
            self.BLE_worker.set_battery_update_pause(False, duration=3.0)
        
        print("[SYSTEM] 复位指令发送完毕，系统已回到 IDLE 状态。")

    # 设置AI智能体ID
    def set_ai_agent_id(self, id_str):
        """发送设置AI智能体ID指令
        协议: Header(AA 55) + OpCode(B5) + Target(10) + Length + ID_String + Footer(0D 0A)
        """
        if not self.BLE_worker:
            print("[Magos] BLE Worker not initialized")
            return False
            
        try:
            # 转换ID字符串为UTF-8字节
            id_bytes = id_str.encode('utf-8')
            length = len(id_bytes)
            
            # 构建数据包
            # Header: AA 55 (在 write_multiple 或 write_single 内部可能会处理，但这里是自定义协议帧)
            # 注意：BLEWorker.write_single 通常封装了 AA 55 ... 0D 0A，
            # 但这里是变长数据，可能需要直接构造完整帧或使用 write_multiple 的透传模式
            # 查看 BLE.py 的 write_single 实现，它通常封装了 Header/Footer
            
            # 假设我们使用 write_single 发送自定义指令
            # OpCode = 0xB5
            # Data = Target(0x10) + Length + ID_Bytes
            
            target = 0x10
            payload = bytearray([target, length]) + id_bytes
            
            # 调用 write_single (OpCode, Data)
            # BLE.py 的 create_frame 会封装成: AA 55 Len OpCode Data Checksum 0D 0A (这是通用协议)
            # 但根据用户描述的协议: AA 55 B5 10 Len ID... 0D 0A
            # 这与 BLE.py 默认的 create_frame 格式可能不同。
            # 如果 BLE.py 的 create_frame 是: AA 55 Len Data Checksum 0D 0A，那么 OpCode 只是 Data 的一部分。
            # 让我们检查 BLE.py 的 create_frame 实现。
            
            # 假设直接调用底层 write 方法发送原始数据
            # 构造完整帧
            frame = bytearray([0xAA, 0x55, 0xB5, 0x10, length]) + id_bytes + bytearray([0x0D, 0x0A])
            
            # 使用 BLE_worker 的 raw_write 方法（如果存在）或者通过 write_characteristic 发送
            # 这里假设 BLE_worker 有一个 send_raw_data 方法，如果没有，我们需要在 BLEWorker 中添加
            # 或者复用现有的 write_single，如果它支持自定义 OpCode 且不强制特定格式
            
            # 暂时使用 BLE_worker.ble_handle.write_data(frame) 如果它是公开的
            # 或者在 BLEWorker 中添加 send_custom_frame
            
            self.BLE_worker.send_custom_frame(frame)
            print(f"[Magos] Sent AI Agent ID: {id_str}")
            return True
        except Exception as e:
            print(f"[Magos] Failed to set AI Agent ID: {e}")
            return False

    def set_voice_id(self, id_str):
        """发送切换 TTS 音色指令
        协议: Header(AA 55) + OpCode(B5) + Target(11) + Length + ID_String + Footer(0D 0A)
        """
        if not self.BLE_worker:
            print("[Magos] BLE Worker not initialized")
            return False

        try:
            id_bytes = id_str.encode("utf-8")
            length = len(id_bytes)
            frame = bytearray([0xAA, 0x55, 0xB5, 0x11, length]) + id_bytes + bytearray(
                [0x0D, 0x0A]
            )
            self.BLE_worker.send_custom_frame(frame)
            print(f"[Magos] Sent Voice ID: {id_str} frame={frame.hex()}")
            return True
        except Exception as e:
            print(f"[Magos] Failed to set Voice ID: {e}")
            return False

    # 播放語言
    def _music_manifest_paths(self):
        paths = []

        # Packaged mode: data.json is expected beside the executable.
        if getattr(sys, "frozen", False):
            exe_dir = os.path.dirname(sys.executable)
            if exe_dir:
                paths.append(os.path.join(exe_dir, "data.json"))

        # Workspace runtime fallback: <repo_root>/magos_runtime/data.json
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(http_server_dir)))
        paths.append(os.path.join(repo_root, "magos_runtime", "data.json"))

        # Source mode path.
        paths.append(os.path.join(http_server_dir, "static", "data.json"))

        unique_paths = []
        seen = set()
        for path in paths:
            norm = os.path.normcase(os.path.abspath(path))
            if norm in seen:
                continue
            seen.add(norm)
            unique_paths.append(path)
        return unique_paths

    def _load_music_manifest_entries(self):
        slot_key = getattr(self, "slot_id", "A") or "A"
        for path in self._music_manifest_paths():
            if not os.path.exists(path):
                continue

            try:
                with open(path, "r", encoding="utf-8") as f:
                    payload = json.load(f)
            except Exception:
                continue

            if isinstance(payload, dict):
                music_by_slot = payload.get("music_by_slot")
                if isinstance(music_by_slot, dict):
                    slot_music = music_by_slot.get(slot_key, [])
                    if isinstance(slot_music, list) and slot_music:
                        return slot_music
                music = payload.get("music", [])
                if isinstance(music, list):
                    return music
            elif isinstance(payload, list):
                return payload

        return []

    def _normalize_music_name(self, name):
        raw = str(name or "").strip()
        if not raw:
            return ""
        base = os.path.basename(raw)
        stem, _ = os.path.splitext(base)
        cleaned = re.sub(r"\s+", " ", (stem or base)).strip()
        return cleaned

    def _normalize_music_filename(self, name):
        raw = str(name or "").strip()
        if not raw:
            return ""
        base = os.path.basename(raw)
        if not base:
            return ""
        if not base.lower().endswith(".mp3"):
            base = f"{base}.mp3"
        return base

    def _resolve_background_music_selector(self, selector):
        if isinstance(selector, (bytes, bytearray)):
            selector = bytes(selector).decode("utf-8", errors="ignore")

        raw = str(selector or "").strip()
        if not raw:
            raise ValueError("music name is empty")

        # Name-core mode: always treat input as song name, never as numeric index.
        target = self._normalize_music_name(raw).lower()
        if not target:
            raise ValueError("music name is empty")

        for item in self._load_music_manifest_entries():
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()
            elif isinstance(item, str):
                name = item.strip()
            else:
                name = ""
            if not name:
                continue
            if self._normalize_music_name(name).lower() == target:
                resolved = self._normalize_music_filename(name)
                if resolved:
                    return resolved

        resolved = self._normalize_music_filename(raw)
        if not resolved:
            raise ValueError("music name is empty")
        return resolved

    def play_audio(self, voice):
        text = _tts_tw2sp.convert("" if voice is None else str(voice))
        full_payload = text.encode("utf-8")
        chunks = _split_tts_utf8_chunks(text)
        slot = getattr(self, "slot_id", "A")

        def _tts_log(msg):
            print(msg, file=sys.stderr, flush=True)

        _tts_log(f"[TTS_TX] slot={slot} text={text}")
        _tts_log(
            f"[TTS_TX] utf8_bytes={len(full_payload)} chunks={len(chunks)} "
            f"truncated=False hex={full_payload.hex()}"
        )

        if not full_payload:
            _tts_log(f"[TTS_TX] frame={_tts_frame_preview_hex(full_payload)}")
            _tts_log(f"[TTS_TX] result=skip detail=empty_text")
            return
        if not self.BLE_worker:
            _tts_log(f"[TTS_TX] result=skip detail=ble_worker_not_initialized")
            return
        write_tts = getattr(self.BLE_worker, "write_tts", None)
        if not callable(write_tts):
            _tts_log(f"[TTS_TX] result=fail detail=write_tts_not_available")
            return

        relay = len(chunks) > 1
        prepare_completion = getattr(self.BLE_worker, "prepare_tts_completion", None)
        wait_completion = getattr(self.BLE_worker, "wait_tts_completion", None)
        if relay and (
            not callable(prepare_completion) or not callable(wait_completion)
        ):
            _tts_log(f"[TTS_TX] result=fail detail=tts_completion_event_not_available")
            return

        with self._play_audio_lock:
            for index, payload in enumerate(chunks):
                last = index == len(chunks) - 1
                if relay:
                    prepare_completion()
                frame_label = (
                    f"frame[{index + 1}/{len(chunks)}]" if relay else "frame"
                )
                _tts_log(f"[TTS_TX] {frame_label}={_tts_frame_preview_hex(payload)}")
                try:
                    fut = write_tts(payload)
                    if fut is not None:
                        fut.result(timeout=_tts_write_timeout_sec(len(payload)))
                except Exception as e:
                    _tts_log(
                        f"[TTS_TX] result=fail chunk={index + 1}/{len(chunks)} "
                        f"detail={e}"
                    )
                    return

                if not last:
                    timeout = _tts_playback_timeout_sec(payload)
                    completion_ok = wait_completion(timeout)
                    if completion_ok is None:
                        _tts_log(
                            f"[TTS_TX] result=fail chunk={index + 1}/{len(chunks)} "
                            f"detail=completion_timeout timeout={timeout:.3f}s"
                        )
                        return
                    if completion_ok is not True:
                        _tts_log(
                            f"[TTS_TX] result=fail chunk={index + 1}/{len(chunks)} "
                            "detail=firmware_playback_failed"
                        )
                        return

            _tts_log(
                f"[TTS_TX] result=ok detail=bytes={len(full_payload)} "
                f"chunks={len(chunks)}"
            )

    # 播放背景音乐
    def play_background_audio(self, music_name):
        if not self.BLE_worker or not self.BLE_worker.is_connected():
            raise RuntimeError(
                f"Robot not connected (slot={getattr(self, 'slot_id', 'A')})"
            )
        print("播放音乐")
        resolved_name = self._resolve_background_music_selector(music_name)
        self.BLE_worker.write_background_voice(resolved_name)

    # 暂停背景音乐
    def stop_background_audio(self):
        print("关闭音乐")
        self.BLE_worker.write_background_voice(0xFF)

    # 删除背景音乐（按文件名）
    def delete_background_audio(self, music_name, timeout=3.0, wait_ack=True):
        resolved_name = self._resolve_background_music_selector(music_name)
        return self.BLE_worker.write_background_voice_delete(
            resolved_name, timeout=timeout, wait_ack=wait_ack
        )

    # 改变表情
    def change_emoji(self, index):
        # 映射特殊表情 ID (前端 8,9,10 -> 协议 0,1,2)
        # 8: 猪爸爸 -> 0
        # 9: 猪妈妈 -> 1
        # 10: 猪儿子 -> 2
        val = int(index)
        if val == 8:
            self.BLE_worker.write_special_emoji(0) # 猪爸爸
        elif val == 9:
            self.BLE_worker.write_special_emoji(1) # 猪妈妈
        elif val == 10:
            self.BLE_worker.write_special_emoji(2) # 猪儿子
        else:
            # 其他表情，使用新协议 (AA 55 09 FF 01 ...)
            self.BLE_worker.write_emoji(index)

    # 延时
    def magos_time(self, _time):
        if self.task_manager:
            if not self.task_manager.smart_sleep(_time):
                # 抛出异常以中断上层逻辑，或者仅返回
                # 这里抛出 SystemExit 比较直接
                print("[Magos] Task stopped signal received during magos_time.")
                return # 改为 return，避免崩溃
        else:
            time.sleep(_time)

    def program_end(self):
        """程序结束后等待 3 秒，再解除当前机器人全部舵机扭矩。"""
        if self.task_manager:
            if not self.task_manager.smart_sleep(3.0):
                print("[Magos] Task stopped before program_end unlock.")
                return False
        else:
            time.sleep(3.0)
        self.BLE_worker.send_servo_torque_unlock_all()
        return True

    # 设置单个舵机值
    def set_robot_server(self, index, angle, speed=None):
        actual_index = self.index_mapping.get(index, index)  # 获取映射后的索引
        # 同步动作到机器人
        v0, v90, v180 = 0, 0, 0
        if index == 0:
            v0, v90, v180 = self.ServerClamp["RightHand"]
        elif index == 1:
            v0, v90, v180 = self.ServerClamp["RightArm"]
        elif index == 2:
            v0, v90, v180 = self.ServerClamp["RightShoulder"]
        elif index == 3:
            v0, v90, v180 = self.ServerClamp["LeftHand"]
        elif index == 4:
            v0, v90, v180 = self.ServerClamp["LeftArm"]
        elif index == 5:
            v0, v90, v180 = self.ServerClamp["LeftShoulder"]
        elif index == 6:
            v0, v90, v180 = self.ServerClamp["Header"]
        else:
            v0, v90, v180 = self.ServerClamp["Header"]

        targetValue = max(0, min(180, angle))

        if targetValue <= 90:
            angle = v0 + (v90 - v0) * (targetValue / 90)
        else:
            angle = v90 + (v180 - v90) * ((targetValue - 90) / 90)
        print("目标角度：", targetValue, "目标舵机值：", angle)
        # 将 new_position 转换为 int16 小端字节数组
        try:
            value = int(angle) & 0xFFFF  # 转为uint16

            servo_addr = actual_index + self.BLE_worker.DEV_SERVO_BASE
            if speed is None:
                speed_value = get_global_servo_speed_actual()
            else:
                # 遗留第三参按“实际舵机速度”处理，并锁在 10..1000。
                speed_value = min(max(int(speed), 10), 1000)
            data_bytes = value.to_bytes(
                2, byteorder="little", signed=False
            ) + speed_value.to_bytes(2, byteorder="little", signed=False)
            self.BLE_worker.write_multiple([(servo_addr, data_bytes)])
            self.robotData.update_single_angle(int(angle), actual_index)
            return int(angle)
            # 增加舵机命令发送反馈
            # print(f"851已发送命令到舵机 {actual_index}，位置: {angle}")
        except Exception as e:
            print(f"发送命令到舵机 {actual_index} 时出错: {str(e)}")
            self.communication_errors[actual_index] += 1

            # 如果连续错误次数过多，标记为不可用
            if self.communication_errors[actual_index] > self.max_errors:
                self.working_servos[actual_index] = False
                # print(f"舵机 {actual_index} 通信失败次数过多，已标记为不可用")
            return None

    # 执行一个动作组
    def animations_start(self, animations_name):
        # print("蓝牙连接状态:",self.BLE_worker.is_connected())
        actions_dir = resolve_actions_group_dir()

        if os.path.exists(actions_dir):
            json_files = [
                f for f in os.listdir(actions_dir) if f.endswith(".json")
            ]
            print("找到的 JSON 文件:", json_files)
        else:
            print("错误：actions_group 路径不存在", actions_dir)

        try:
            # 锁定电量更新，并在动作结束后延迟 5秒 恢复（等待电压回升）
            if self.BLE_worker:
                self.BLE_worker.set_battery_update_pause(True)
            
            file_path = os.path.join(actions_dir, animations_name + ".json")
            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                start_delay, frames = parse_action_group_payload(data)
            if self.task_manager:
                if not self.task_manager.smart_sleep(start_delay):
                    raise SystemExit("Task stopped during action start delay")
            else:
                time.sleep(start_delay)
            for i in frames:
                emoji = normalize_action_emoji(i.get("emoji"))
                if emoji is not None:
                    self.change_emoji(emoji)
                data1 = i["joint_angles"]
                data2 = i["duration"]
                self._execute_motion_frame(data1, data2)

            # 动作执行完毕，恢复电量更新（带延迟）
            if self.BLE_worker:
                self.BLE_worker.set_battery_update_pause(False, duration=5.0)

            return "None"
        except Exception as e:
            print(
                f"出现错误: {e} (actions_dir={resolve_actions_group_dir()}, "
                f"file={animations_name}.json)"
            )
            # 出错也要恢复，避免死锁
            if self.BLE_worker:
                self.BLE_worker.set_battery_update_pause(False, duration=1.0)

    # 更新舵机值
    def update_upper_single_angle(self, new_position, index):
        self.robotData.update_single_angle(new_position, index - 1)

    # 获取下位机所有舵机位置
    def get_all_servos_positions(self):
        """获取所有舵机的当前位置"""
        try:
            # 从robotData中获取当前关节角度
            return self.robotData.extractCurrent_rawPos()
        except Exception as e:
            print(f"获取舵机位置时出错: {e}")
            return None

    # 给下位机发送该信息
    def _execute_motion_frame(self, angles, duration, speed=None):
        """给下位机发送该信息"""
        positions = list(self.get_all_servos_positions())
        if speed is None:
            speed = get_global_servo_speed_actual()
        else:
            speed = max(10, min(1000, int(round(float(speed)))))
        frame_delay = max(float(duration), 0.0)
        print(f"[debug] 初始所有舵机位置: {positions}")

        commands = [
            (i, angles[i])
            for i in range(len(angles))
            if angles[i] is not None and self.working_servos[i]
        ]

        batch_size = 10
        max_retries = 3

        for start in range(0, len(commands), batch_size):
            batch = commands[start : start + batch_size]
            retry_flags = [0] * len(batch)
            sent_flags = [False] * len(batch)

            for retry in range(max_retries):
                bulk_list = []

                for idx, (logic_index, pos) in enumerate(batch):
                    if sent_flags[idx]:
                        continue

                    actual_index = self.index_mapping.get(logic_index, logic_index)

                    try:
                        self.update_upper_single_angle(pos, actual_index + 1)

                        angle_bytes = int(pos).to_bytes(2, "little")
                        speed_bytes = int(speed).to_bytes(2, "little")
                        data = list(angle_bytes + speed_bytes)  # 4 字节

                        device_addr = actual_index + 1  # 确保是 1~10 的设备地址
                        bulk_list.append((device_addr, data))

                        positions[actual_index] = pos
                        sent_flags[idx] = True

                        print(
                            f"[batch] 舵机 {actual_index + 1} → 目标 {pos}, 速度 {speed}, 用时 {duration}s"
                        )

                    except Exception as e:
                        retry_flags[idx] += 1
                        print(
                            f"命令构建失败: 舵机 {actual_index}（第 {retry_flags[idx]} 次）错误：{e}"
                        )
                        if retry_flags[idx] >= max_retries:
                            print(f"舵机 {actual_index} 命令发送失败，跳过")
                            self.communication_errors[actual_index] += 1
                            if (
                                self.communication_errors[actual_index]
                                > self.max_errors
                            ):
                                self.working_servos[actual_index] = False
                                print(f"舵机 {actual_index} 已标记为不可用")
                if bulk_list:
                    try:
                        self.BLE_worker.write_multiple(bulk_list)
                        
                        # 使用 smart_sleep 替代 time.sleep
                        if self.task_manager:
                            if not self.task_manager.smart_sleep(MOTION_FRAME_SETTLE_SECONDS):
                                raise SystemExit("Task stopped")
                        else:
                            time.sleep(MOTION_FRAME_SETTLE_SECONDS)
                            
                        # await asyncio.sleep(1)
                    except SystemExit:
                        raise # 继续向上抛出
                    except Exception as e:
                        print(f"[x] 批量发送失败：{e}")
            
            # duration 只负责帧间等待；下发速度由本帧 speed 决定。
            if self.task_manager:
                if not self.task_manager.smart_sleep(frame_delay):
                    raise SystemExit("Task stopped")
            else:
                time.sleep(frame_delay)
            # await asyncio.sleep(1)

    def test(self, index):
        print(index)

    # 读取数据
    def load_data(self, file_path):
        """读取数据 file_path:目标地址"""
        try:
            data = []
            with open(file_path, "r") as f:
                actions_data = json.load(f)
            for i, action_data in enumerate(actions_data):
                # 鸿亮 ：只需要给item添加data，然后通过update_listitem即可完成添加字幕方法
                # print(data)
                temps = {
                    "joint_angles": action_data["joint_angles"],
                    "duration": action_data["duration"],
                }
                data.append(temps)
            print("读取成功")
            return data
        except Exception as e:
            print("读取失败", e)
            return None


if __name__ == "__main__":
    myloop = asyncio.new_event_loop()
    threading.Thread(target=myloop.run_forever, daemon=True).start()
    BLE_handle = BLE.BLEController()
    BLE_worker = BLE.BLEWorker(BLE_handle, myloop)
    Magos = MagosRobot(BLE_worker)
    asyncio.run(Magos.BLE_worker.connect("test_ble"))
    Magos.animations_start("三个动作组")

    asyncio.run(Magos.BLE_worker.disconnect())
