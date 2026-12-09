# -*- coding: utf-8 -*-
import logging
import asyncio
from bleak import BleakClient, BleakScanner
from bleak.backends.characteristic import BleakGATTCharacteristic
import time
from datetime import datetime
import os
import shutil
import threading
import sys
import re
from contextvars import ContextVar
from HttpServer.mylib import ble_angle, ble_debug, ble_notes
from HttpServer.mylib.ble_console import write_gatt_with_console
from HttpServer.mylib.TaskManager import task_stop_signal

reset_write_ticket = ContextVar("reset_write_ticket", default=None)
program_write_tickets = ContextVar("program_write_tickets", default=None)

# ====== 璁惧閰嶇疆 ======
# DEVICE_ADDR = "A0:DD:6C:86:47:C2"  # 鏇挎崲涓轰綘鐨凟SP32C3 MAC鍦板潃
NOTIFY_UUID = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"  # 閫氱煡鐗瑰緛
WRITE_UUID = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"  # 鍐欏叆鐗瑰緛
# 璁惧钃濈墮鍚嶇О
# DEVICE_NAME = "BLE_1"  # 鏇挎崲涓轰换鎰忚澶囧悕绉?
# ====== 鍗忚瀹氫箟 ======
HEADER = b"\xaa\x55"  # 甯уご
FOOTER = b"\x0d\x0a"  # 甯у熬


import json
from contextlib import nullcontext

_ble_logger = logging.getLogger(__name__)


def decode_b6_voice_id_report(payload: bytes):
    text = payload.decode("utf-8", errors="replace").strip()
    return text if re.fullmatch(r"\d{19}", text) else None


class MusicManager:
    def __init__(self, data_json_path=None, slot_id="A", manifest_lock=None):
        self.data_json_path = data_json_path
        self.slot_id = str(slot_id or "A").strip().upper() or "A"
        self.manifest_lock = manifest_lock
        self.current_id_counter = 1
        self.music_list = []  # List of {'name':..., 'url':...}
        self.seen_names = set()
        
        # Fallback path if not provided
        if not self.data_json_path:
            self.data_json_path = self._default_manifest_path()

    def _default_manifest_path(self):
        http_server_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        static_path = os.path.join(http_server_dir, "static", "data.json")
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(http_server_dir)))
        runtime_path = os.path.join(repo_root, "magos_runtime", "data.json")

        candidates = []
        if getattr(sys, "frozen", False):
            # 与 Flask `_music_manifest_paths` 一致；可写根由 data_paths 决定，避免写入 _MEI。
            from HttpServer.mylib import data_paths

            candidates.append(data_paths.data_json_path())
            candidates.append(runtime_path)
            candidates.append(static_path)
        else:
            candidates.append(static_path)
            candidates.append(runtime_path)

        for path in candidates:
            if os.path.exists(path):
                return path
        return candidates[0] if candidates else static_path

    def start_sync(self):
        """Reset for new sync session"""
        self.current_id_counter = 1
        self.music_list = []
        self.seen_names = set()
        print("[Music] Sync started. List reset.")
        # Write empty list immediately to clear frontend
        self.save_to_json()
        return self.music_list

    def _normalize_music_name(self, raw_name):
        clean_name = str(raw_name or "").strip()
        if clean_name.lower().endswith('.mp3'):
            clean_name = clean_name[:-4].strip()
        return clean_name

    def add_music(self, raw_name, auto_save=False):
        """Add music item with sequential ID"""
        if not raw_name:
            return self.music_list

        clean_name = self._normalize_music_name(raw_name)
        name_key = clean_name.lower()
        if not clean_name:
            return self.music_list

        # Dedup check by normalized music name (name-core strategy).
        if name_key in self.seen_names:
            print(f"[Music] Duplicate ignored by name: {clean_name}")
            return self.music_list

        self.seen_names.add(name_key)

        existing_ids = {
            int(str(item.get("url")))
            for item in self.music_list
            if isinstance(item, dict) and str(item.get("url", "")).isdigit()
        }

        # Always assign sequential IDs by receive order.
        # Do not derive ID from filename, even if filename is numeric.
        while self.current_id_counter in existing_ids:
            self.current_id_counter += 1
        music_id = str(self.current_id_counter)
        self.current_id_counter += 1
        
        # Add to list
        entry = {
            "name": clean_name,
            "url": music_id,
            # "filename": raw_name # Internal use only
        }
        self.music_list.append(entry)

        # Stabilize display/play order by numeric id to avoid tail swapping.
        self.music_list.sort(
            key=lambda item: int(str(item.get("url"))) if str(item.get("url", "")).isdigit() else 10**9
        )
        
        print(f"[Music] Added: {clean_name} (ID: {music_id})")
        
        if auto_save:
            self.save_to_json()
        return self.music_list

    def snapshot(self):
        return [dict(item) for item in self.music_list if isinstance(item, dict)]

    def save_to_json(self):
        """Atomic write to data.json"""
        try:
            lock_ctx = self.manifest_lock if self.manifest_lock is not None else nullcontext()
            with lock_ctx:
                existing_data = {}
                existing_music_map = {}
                if os.path.exists(self.data_json_path):
                    try:
                        with open(self.data_json_path, 'r', encoding='utf-8') as f:
                            existing_data = json.load(f)
                    except:
                        existing_data = {}

                if not isinstance(existing_data, dict):
                    existing_data = {}

                music_by_slot = existing_data.get("music_by_slot")
                if not isinstance(music_by_slot, dict):
                    music_by_slot = {}

                normalized_by_slot = {}
                for key, value in music_by_slot.items():
                    slot_key = str(key or "").strip().upper()
                    if not slot_key:
                        continue
                    normalized_by_slot[slot_key] = value if isinstance(value, list) else []
                music_by_slot = normalized_by_slot

                legacy_music = existing_data.get("music", [])
                if not isinstance(legacy_music, list):
                    legacy_music = []
                if (
                    self.slot_id == "A"
                    and self.slot_id not in music_by_slot
                    and legacy_music
                ):
                    # 兼容旧格式：仅将顶层 legacy music 归入 A 槽，避免 B/C 误继承 A 歌单。
                    music_by_slot[self.slot_id] = [
                        dict(item) for item in legacy_music if isinstance(item, dict)
                    ]

                existing_music = music_by_slot.get(self.slot_id, [])
                if isinstance(existing_music, list):
                    for item in existing_music:
                        if not isinstance(item, dict):
                            continue
                        name = self._normalize_music_name(item.get("name"))
                        if not name:
                            continue
                        existing_music_map[name.lower()] = dict(item)

                next_music = []
                for item in self.music_list:
                    if not isinstance(item, dict):
                        continue
                    name = self._normalize_music_name(item.get("name"))
                    if not name:
                        continue
                    merged = dict(item)
                    existing_item = existing_music_map.get(name.lower()) or {}
                    existing_url = str(existing_item.get("url") or "").strip()
                    # Keep existing playable URL when available, avoid downgrading to numeric sync IDs.
                    if existing_url and not str(existing_url).isdigit():
                        merged["url"] = existing_url
                    next_music.append(merged)

                music_by_slot[self.slot_id] = next_music
                existing_data["music_by_slot"] = music_by_slot
                # 兼容旧前端：保留 A 槽镜像在 music 顶层。
                existing_data["music"] = list(music_by_slot.get("A", []))

                # Atomic Write
                dir_name = os.path.dirname(self.data_json_path)
                if not os.path.exists(dir_name):
                    os.makedirs(dir_name)

                # Windows environments may block NamedTemporaryFile unexpectedly.
                # Use a same-directory temp path and atomic replace.
                base_name = os.path.basename(self.data_json_path)
                temp_name = os.path.join(
                    dir_name, f".{base_name}.{int(time.time() * 1000)}.{os.getpid()}.tmp"
                )
                with open(temp_name, "w", encoding="utf-8") as tf:
                    json.dump(existing_data, tf, ensure_ascii=False, indent=2)

                # Replace
                os.replace(temp_name, self.data_json_path)
                print(
                    f"[Music] Saved {len(self.music_list)} songs to {self.data_json_path} (slot={self.slot_id})"
                )
                
        except Exception as e:
            print(f"[Music] Save failed: {e}")
            if 'temp_name' in locals() and os.path.exists(temp_name):
                try:
                    os.remove(temp_name)
                except:
                    pass

class BLEController:
    OP_POWER = 0xB0  # 鐢甸噺淇℃伅鎿嶄綔鐮?
    DEV_BATTERY = 0xFF  # 鐢甸噺璁惧鍦板潃
    OP_DEVICE_CONFIG = 0xB5
    TARGET_CONN_INTERVAL = 0x11
    CONTROL_MODE_WRITE_TIMEOUT_SEC = 1.0
    ANGLE_TIMEOUT_SEC = 2.0

    def __init__(self, data_json_path=None, slot_id="A", manifest_lock=None):
        self.client = None
        self._write_lock = asyncio.Lock()
        self._write_state_lock = threading.Lock()
        self._write_generation = 0
        self._reset_ticket = None
        self._angle_client = None
        self._angle_mask = None
        self._angle_seq = 0
        self._angle_waiter = None
        self._note_catalog = ble_notes.NoteCatalog()
        self._note_query_deadline = None
        self._note_query_task = None
        self._bulk_read_callback = None
        self.received_data = bytearray()
        self.is_connected = False
        self.device_name = ""  # 瀛樺偍褰撳墠杩炴帴鐨勮澶囧悕绉?
        self.device_address = ""
        self.last_sent_time = 0
        self.send_interval = 1.0  # 榛樿鍙戦€侀棿闅?绉?
        self.ble = BleakScanner()
        self.battery_val = None  # 瀛樺偍鐢甸噺鍊?
        self.firmware_version = None # 瀛樺偍鍥轰欢鐗堟湰
        self.agent_id = None # 瀛樺偍鏅鸿兘浣揑D
        self.voice_id = None # 当前 TTS 音色 ID（内存，API 写入）
        self.speech_rate = 0  # TTS 语速缓存：0=1.0x，与 set_speech_rate 协议一致
        self.conn_interval_target_units = None
        self.conn_interval_target_ms = None
        self.conn_interval_rx_units = None
        self.conn_interval_rx_ms = None
        self.slot_id = str(slot_id or "A").strip().upper() or "A"
        self.music_manager = MusicManager(
            data_json_path,
            slot_id=self.slot_id,
            manifest_lock=manifest_lock,
        ) # 闊充箰绠＄悊鍣?
        self.music_update_callback = None # 闊充箰鍒楄〃鏇存柊鍥炶皟
        self._music_sync_lock = threading.Lock()
        self._music_sync_generation = 0
        self._music_sync_active = False
        self._music_sync_timer = None
        self._music_sync_timeout_sec = 1.2
        self._music_sync_started_at = 0.0
        
        # OTA ACK 浜嬩欢閫氱煡
        self.ota_ack_event = None # 鐢?MagosOTAManager 浼犲叆鐨?asyncio.Event
        self.ota_ack_data = None  # 瀛樺偍 ACK 鏁版嵁
        self.ota_progress = 0
        self.ota_transfer_raw_progress = 0
        self.ota_status = "idle" # idle, uploading, transferring, done, error

        # Music transfer ACK channel (0x6021 / 0x6020)
        self.music_ack_event = None
        self.music_ack_data = None

        # Generic write response ACK channel (for delete/write confirmation)
        self._write_response_event = threading.Event()
        self._write_response_lock = threading.Lock()
        self._last_write_response = None
        self._tts_completion_event = threading.Event()
        self._tts_completion_lock = threading.Lock()
        self._tts_completion_ok = None

        # Store persistent path
        self.data_json_path = data_json_path

        
        # 鏀瑰悕闃叉姈
        self._last_rename_time = 0
        self._last_rename_name = ""
        
        # 鐢甸噺骞虫粦婊ゆ尝鐩稿叧
        self._battery_history = []  # 鍘嗗彶鐢甸噺闃熷垪
        self._battery_history_len = 15 # 澧炲姞绐楀彛澶у皬鍒?5锛岃繘涓€姝ュ钩婊?
        self._last_display_battery = None # 涓婁竴娆℃樉绀虹殑鐢甸噺锛堢敤浜庤繜婊炴瘮杈冿級
        self._has_logged_empty = False # 鏄惁宸茬粡璁板綍杩囨病鐢电姸鎬?
        self._abnormal_count = 0 # 杩炵画寮傚父鍊艰鏁板櫒
        
        # 杩愬姩鐘舵€侀攣
        self._battery_update_paused = False # 鏄惁鏆傚仠鏇存柊鐢甸噺
        self._pause_resume_time = 0 # 棰勮鎭㈠鏇存柊鐨勬椂闂存埑
        self._scan_device_cache = {}
        self._last_scan_records = []


    def set_battery_update_pause(self, paused, duration=0):
        """
        璁剧疆鐢甸噺鏇存柊鏆傚仠鐘舵€?        paused: True/False
        duration: 濡傛灉鏄仮澶?paused=False)锛屽彲浠ユ寚瀹氶澶栫殑寤惰繜鏃堕棿(绉?锛岀瓑寰呯數鍘嬪洖鍗?        """
        self._battery_update_paused = paused
        if not paused and duration > 0:
            self._pause_resume_time = time.time() + duration
        else:
            self._pause_resume_time = 0
            
        status = "PAUSED" if paused else ("RESUMING in {}s".format(duration) if duration > 0 else "RESUMED")
        _ble_logger.debug("[BLE] Battery Update: %s", status)

    def reset_battery_state(self):
        """Clear cached battery readings (connect/disconnect). Does not touch pause locks."""
        self.battery_val = None
        self._battery_history.clear()
        self._last_display_battery = None
        self._abnormal_count = 0
        self._has_logged_empty = False

    def _consume_battery_frame(self):
        """Parse one OP_POWER notify frame (8-byte or 9-byte with checksum). Returns True if consumed."""
        if len(self.received_data) < 8 or self.received_data[2] != self.OP_POWER:
            return False

        consumed = 0
        battery = None
        if self.received_data[6:8] == FOOTER:
            consumed = 8
            battery = self.received_data[5]
        elif len(self.received_data) >= 9 and self.received_data[7:9] == FOOTER:
            consumed = 9
            battery = self.received_data[5]
        else:
            _ble_logger.debug(
                "Invalid battery frame footer (slot=%s): %s",
                self.slot_id,
                self.received_data[: min(16, len(self.received_data))].hex(),
            )
            self.received_data.pop(0)
            return True

        if self._battery_update_paused:
            self.received_data = self.received_data[consumed:]
            return True

        if self._pause_resume_time > 0:
            if time.time() < self._pause_resume_time:
                self.received_data = self.received_data[consumed:]
                return True
            self._pause_resume_time = 0

        if battery is None or not (0 <= battery <= 255):
            _ble_logger.debug("Invalid battery value ignored: %s", battery)
            self.received_data = self.received_data[consumed:]
            return True

        is_abnormal = False
        if self.battery_val is not None:
            diff = abs(battery - self.battery_val)
            if diff > 15:
                self._abnormal_count += 1
                if self._abnormal_count < 3:
                    _ble_logger.debug(
                        "Battery Spike Ignored: %s (Current: %s, Count: %s)",
                        battery,
                        self.battery_val,
                        self._abnormal_count,
                    )
                    is_abnormal = True
                else:
                    _ble_logger.debug(
                        "Battery Spike ACCEPTED: %s (Persistent change)", battery
                    )
                    self._abnormal_count = 0
                    self._battery_history.clear()
            else:
                self._abnormal_count = 0

        if not is_abnormal:
            self._battery_history.append(battery)
            if len(self._battery_history) > self._battery_history_len:
                self._battery_history.pop(0)

            if len(self._battery_history) >= 5:
                sorted_hist = sorted(self._battery_history)
                trim_cnt = int(len(sorted_hist) * 0.2)
                valid_data = sorted_hist[trim_cnt : len(sorted_hist) - trim_cnt]
                if not valid_data:
                    valid_data = sorted_hist
                avg_battery = int(sum(valid_data) / len(valid_data))
            else:
                avg_battery = int(
                    sum(self._battery_history) / len(self._battery_history)
                )

            display_val = min(100, max(0, int(avg_battery)))

            if display_val == 0:
                if not self._has_logged_empty:
                    try:
                        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        log_msg = f"[{timestamp}] Battery is DEAD (0%)\n"
                        with open("battery_log.txt", "a", encoding="utf-8") as f:
                            f.write(log_msg)
                        self._has_logged_empty = True
                    except Exception as e:
                        _ble_logger.debug("Failed to log battery status: %s", e)
            elif display_val > 5:
                self._has_logged_empty = False

            prev_display = self.battery_val
            if self._last_display_battery is None:
                self._last_display_battery = display_val
                self.battery_val = display_val
            else:
                diff = abs(display_val - self._last_display_battery)
                if diff >= 3:
                    self._last_display_battery = display_val
                    self.battery_val = display_val

            if self.battery_val != prev_display:
                print(
                    f"[Battery] slot={self.slot_id} raw={battery} display={self.battery_val}%"
                )

        self.received_data = self.received_data[consumed:]
        return True

    def update_music_json(self):
        """鏇存柊 static/data.json 涓殑闊充箰鍒楄〃 (Deprecated, delegated to MusicManager)"""
        try:
            self.music_manager.save_to_json()
            if self.music_update_callback:
                print("Triggering music update callback...")
                self._notify_music_update(
                    "music_sync_done",
                    {"music": self.music_manager.snapshot(), "count": len(self.music_manager.music_list)},
                )
        except Exception as e:
            print(f"Failed to update data.json: {e}")

    def _notify_music_update(self, event_name, payload=None):
        if not self.music_update_callback:
            return
        event = str(event_name or "music_sync_progress")
        payload_dict = payload if isinstance(payload, dict) else {}
        payload_dict.setdefault("event", event)
        payload_dict.setdefault("slot", self.slot_id)
        payload_dict.setdefault("music", self.music_manager.snapshot())
        payload_dict.setdefault("count", len(payload_dict.get("music", [])))
        try:
            self.music_update_callback(payload_dict)
        except TypeError:
            try:
                self.music_update_callback(payload_dict.get("music", []))
            except Exception as callback_exc:
                print(f"[Music] callback error: {callback_exc}")
        except Exception as callback_exc:
            print(f"[Music] callback error: {callback_exc}")

    def _prepare_write_response_wait(self):
        with self._write_response_lock:
            self._last_write_response = None
            self._write_response_event.clear()

    def _set_last_write_response(self, success, code, op_type, device_addr, data):
        with self._write_response_lock:
            self._last_write_response = {
                "success": bool(success),
                "code": int(code),
                "op_type": int(op_type),
                "device_addr": int(device_addr),
                "data": bytes(data or b""),
            }
            self._write_response_event.set()

    def wait_for_write_response(self, timeout=3.0):
        if not self._write_response_event.wait(timeout):
            return None
        with self._write_response_lock:
            return dict(self._last_write_response or {})

    def prepare_tts_completion(self):
        with self._tts_completion_lock:
            self._tts_completion_ok = None
            self._tts_completion_event.clear()

    def _set_tts_completion(self, ok):
        with self._tts_completion_lock:
            self._tts_completion_ok = bool(ok)
            self._tts_completion_event.set()

    def wait_tts_completion(self, timeout):
        if not self._tts_completion_event.wait(timeout):
            return None
        with self._tts_completion_lock:
            return self._tts_completion_ok

    def _cancel_music_sync_timer_locked(self):
        if self._music_sync_timer is not None:
            try:
                self._music_sync_timer.cancel()
            except Exception:
                pass
            self._music_sync_timer = None

    def _schedule_music_sync_finalize_locked(self, generation):
        self._cancel_music_sync_timer_locked()
        timeout = max(0.3, float(self._music_sync_timeout_sec))
        timer = threading.Timer(
            timeout,
            lambda: self._finalize_music_sync(generation=generation, reason="silence_timeout"),
        )
        timer.daemon = True
        self._music_sync_timer = timer
        timer.start()

    def _start_music_sync_session(self, source="device"):
        with self._music_sync_lock:
            self._music_sync_generation += 1
            generation = self._music_sync_generation
            self._music_sync_active = True
            self._music_sync_started_at = time.time()
            self.music_manager.start_sync()
            self._schedule_music_sync_finalize_locked(generation)
        print(
            f"[Music] Sync session started slot={self.slot_id} generation={generation} "
            f"path={self.music_manager.data_json_path}"
        )

        self._notify_music_update(
            "music_sync_start",
            {"source": str(source or "device"), "music": [], "count": 0, "generation": generation},
        )

    def _on_music_sync_item(self, music_name):
        started_implicitly = False
        with self._music_sync_lock:
            if not self._music_sync_active:
                self._music_sync_generation += 1
                self._music_sync_active = True
                self._music_sync_started_at = time.time()
                generation = self._music_sync_generation
                self.music_manager.start_sync()
                started_implicitly = True
            else:
                generation = self._music_sync_generation

            self.music_manager.add_music(music_name, auto_save=False)
            self._schedule_music_sync_finalize_locked(generation)
            snapshot = self.music_manager.snapshot()

        if started_implicitly:
            self._notify_music_update(
                "music_sync_start",
                {"source": "implicit", "music": [], "count": 0, "generation": generation},
            )

        self._notify_music_update(
            "music_sync_progress",
            {
                "source": "device",
                "music": snapshot,
                "count": len(snapshot),
                "generation": generation,
                "last_name": str(music_name or ""),
            },
        )

    def _finalize_music_sync(self, generation, reason="silence_timeout"):
        with self._music_sync_lock:
            if generation != self._music_sync_generation or not self._music_sync_active:
                return
            self._music_sync_active = False
            self._cancel_music_sync_timer_locked()

            try:
                self.music_manager.save_to_json()
                snapshot = self.music_manager.snapshot()
                duration_ms = int(max(0.0, (time.time() - self._music_sync_started_at) * 1000))
                print(
                    f"[Music] Sync finalized slot={self.slot_id} generation={generation} "
                    f"reason={reason} count={len(snapshot)} duration_ms={duration_ms}"
                )
            except Exception as sync_exc:
                print(
                    f"[Music] Sync finalize failed slot={self.slot_id} generation={generation} "
                    f"reason={reason} error={sync_exc}"
                )
                self._notify_music_update(
                    "music_sync_error",
                    {
                        "error": str(sync_exc),
                        "generation": generation,
                        "reason": str(reason or "unknown"),
                    },
                )
                return

        self._notify_music_update(
            "music_sync_done",
            {
                "source": "device",
                "music": snapshot,
                "count": len(snapshot),
                "generation": generation,
                "reason": str(reason or "unknown"),
            },
        )

    def notification_handler(
        self, characteristic: BleakGATTCharacteristic, data: bytearray
    ):
        """澶勭悊鎺ユ敹鍒扮殑鍘熷鏁版嵁骞惰В鏋愬崗璁抚"""
        # 鎵撳嵃鍘熷鏁版嵁
        # print(f"Raw RX: {bytes(data).hex()}")

        # === 1. 浼樺厛澶勭悊 OTA ACK 閫氶亾 (UUID: 00008020...) ===
        if str(characteristic.uuid).upper().startswith("00008020"):
            print(f"[OTA RX] ACK Received: {bytes(data).hex()}")
            if self.ota_ack_event:
                self.ota_ack_data = data
                self.ota_ack_event.set()
            return

        # === 2. 浼樺厛澶勭悊 OTA Command ACK (UUID: 00008022...) ===
        if str(characteristic.uuid).upper().startswith("00008022"):
            print(f"[OTA CMD RX] ACK Received: {bytes(data).hex()}")
            if self.ota_ack_event:
                self.ota_ack_data = data
                self.ota_ack_event.set()
            return

        # === 3. Music upload ACK channel (UUID: 0x6021 / 0x6020) ===
        uuid_upper = str(characteristic.uuid).upper()
        if (
            uuid_upper.startswith("00006021")
            or uuid_upper.startswith("00006020")
            or uuid_upper == "6021"
            or uuid_upper == "6020"
        ):
            print(f"[MUSIC RX] ACK Received: {bytes(data).hex()}")
            if self.music_ack_event:
                self.music_ack_data = data
                self.music_ack_event.set()
            return

        # === 4. 甯歌鍗忚澶勭悊 (UUID: 6E400003...) ===
        # 鍗忚瑙ｆ瀽
        self.received_data.extend(data)
        while len(self.received_data) >= 3:  # 鏈€灏忔鏌ラ暱搴︽敼涓?
            # 鏌ユ壘甯уご
            start_idx = self.received_data.find(HEADER)
            if start_idx == -1:
                self.received_data.clear()
                return

            # 绉婚櫎甯уご鍓嶇殑鏃犳晥鏁版嵁
            if start_idx > 0:
                self.received_data = self.received_data[start_idx:]
                continue

            # 妫€鏌ユ槸鍚︽湁瓒冲鐨勯暱搴︽潵鍒ゆ柇鎿嶄綔鐮?(鑷冲皯3瀛楄妭: HEADER + OP)
            if len(self.received_data) < 3:
                return

            op_code = self.received_data[2]
            if op_code == ble_notes.OP_CATALOG:
                if len(self.received_data) < 5:
                    return
                frame_size = 7 + self.received_data[4]
                if len(self.received_data) < frame_size:
                    return
                frame = self.received_data[:frame_size]
                if frame[-2:] != FOOTER:
                    self._note_catalog.discard_fragments()
                    self.received_data.pop(0)
                    continue
                del self.received_data[:frame_size]
                if (
                    self._note_query_deadline is not None
                    and frame[3] == ble_notes.TARGET_CATALOG_REPORT
                    and self._note_catalog.accept(frame[5:-2])
                ):
                    self._cancel_note_query()
                continue
            
            # 鐗规畩澶勭悊锛氱數閲忎俊鎭?(鏃犳牎楠?
            if op_code == self.OP_POWER:
                if len(self.received_data) < 8:
                    return
                self._consume_battery_frame()
                continue
            if op_code == self.OP_DEVICE_CONFIG:
                # 鑷冲皯闇€瑕?Header(2)+OP(1)+Target(1)+Len(1)+Footer(2) = 7瀛楄妭
                if len(self.received_data) < 7:
                    return

                payload_len = self.received_data[4]
                total_len = 5 + payload_len + 2
                if len(self.received_data) < total_len:
                    return

                frame = self.received_data[:total_len]
                if frame[-2:] != FOOTER:
                    print("Invalid device config frame footer!")
                    self.received_data.pop(0)
                    continue

                target = frame[3]
                payload = frame[5 : 5 + payload_len]

                if target == self.TARGET_CONN_INTERVAL:
                    if payload_len != 2:
                        print(
                            f"[BLE][WARN] Conn interval frame invalid len={payload_len}, raw={frame.hex()}"
                        )
                    else:
                        interval_units = int.from_bytes(payload, "little")
                        interval_ms = interval_units * 1.25
                        self.conn_interval_rx_units = interval_units
                        self.conn_interval_rx_ms = interval_ms
                        print(
                            "[BLE][INFO] Conn interval frame recognized: "
                            f"units={interval_units}, ms={interval_ms}"
                        )
                else:
                    print(
                        f"[BLE][WARN] Unknown device config target=0x{target:02X}, "
                        f"len={payload_len}, raw={frame.hex()}"
                    )

                # Remove processed frame bytes.
                self.received_data = self.received_data[total_len:]
                continue

            # 鏈哄櫒鐗堟湰淇℃伅 (鏃犳牎楠?
            # OpCode: 0xB6
            # 缁撴瀯: [AA 55][B6][Target][Len][Data...][0D 0A]
            # Target: 0x01 (鍥轰欢鐗堟湰)
            if op_code == 0xB6:
                # 鑷冲皯闇€瑕?Header(2)+OP(1)+Target(1)+Len(1)+Footer(2) = 7瀛楄妭
                if len(self.received_data) < 7:
                    return # 绛夊緟鏇村鏁版嵁
                
                payload_len = self.received_data[4] # Offset 4
                total_len = 5 + payload_len + 2
                
                if len(self.received_data) < total_len:
                    return # 绛夊緟瀹屾暣鏁版嵁
                
                # 楠岃瘉甯у熬
                if self.received_data[total_len-2:total_len] != FOOTER:
                    print("Invalid firmware version frame footer!")
                    self.received_data.pop(0)
                    continue

                target = self.received_data[3]
                if target == 0x01: # 鍥轰欢鐗堟湰
                    try:
                        version_bytes = self.received_data[5:5+payload_len]
                        self.firmware_version = version_bytes.decode('utf-8')
                        print(f"Firmware Version Received: {self.firmware_version}")
                    except Exception as e:
                        print(f"Failed to decode firmware version: {e}")

                elif target == 0x02: # 鏅鸿兘浣揑D
                    try:
                        id_bytes = self.received_data[5:5+payload_len]
                        self.agent_id = id_bytes.decode('utf-8')
                        print(f"Agent ID Received: {self.agent_id}")
                    except Exception as e:
                        print(f"Failed to decode Agent ID: {e}")

                elif target == 0x03: # 闊充箰鍚嶇О
                    try:
                        music_bytes = self.received_data[5:5+payload_len]
                        music_name = music_bytes.decode('utf-8')
                        self._on_music_sync_item(music_name)
                             
                    except Exception as e:
                        print(f"Failed to decode Music Name: {e}")
                
                elif target == 0x04:
                    try:
                        if payload_len == 0:
                            print("[Music] Start Sync Command Received")
                            self._start_music_sync_session(source="device")
                        else:
                            payload = bytes(self.received_data[5:5 + payload_len])
                            voice_id = decode_b6_voice_id_report(payload)
                            if voice_id:
                                self.voice_id = voice_id
                                print(f"Voice ID Received: {self.voice_id}")
                            else:
                                print(
                                    f"[BLE][WARN] B6 0x04 payload ignored: {payload!r}"
                                )
                    except Exception as e:
                        print(f"Failed to handle B6 0x04 frame: {e}")

                elif target == 0x05:
                    payload = bytes(self.received_data[5:5 + payload_len])
                    if payload_len == 1 and payload[0] in (0, 1):
                        self._set_tts_completion(payload[0] == 1)
                        print(f"[BLE][TTS] B6 0x05 completion ok={payload[0]}")
                    else:
                        print(f"[BLE][WARN] Invalid B6 0x05 payload: {payload!r}")
                
                # Remove processed frame bytes.
                self.received_data = self.received_data[total_len:]
                continue
            
            # 鍏煎鏃у崗璁抚澶勭悊 (0x81, 0x82, 0xF0 绛?
            # 鏈€灏忛暱搴? Header(2) + OP(1) + Addr(1) + Len(1) + Footer(2) = 7
            if len(self.received_data) < 7:
                 return # 绛夊緟鏇村鏁版嵁

            # 鑾峰彇鏁版嵁闀垮害
            payload_len = self.received_data[4]
            total_len = 5 + payload_len + 2  # 澶?B + 鏁版嵁 + 灏?B

            if len(self.received_data) < total_len:
                return  # 绛夊緟瀹屾暣甯?
            # Extract full frame.
            full_frame = self.received_data[:total_len]
            
            # 楠岃瘉甯у熬
            if full_frame[-2:] != FOOTER:
                print("Invalid footer!")
                self.received_data.pop(0)  # Drop one byte and re-sync.
                continue
                
            # Remove processed frame bytes.
            self.received_data = self.received_data[total_len:]

            # 灏嗚В鏋愬悗鐨勬暟鎹浆鍙戠粰 BLEWorker
            # 娉ㄦ剰锛氳繖閲岀殑閫昏緫鏄ā浠?BLEWorker._notification_handler 鐨勮涓?            # 浣嗙敱浜?BLEController 鍜?BLEWorker 鏄垎灞傜殑锛岃繖閲屽彲鑳介渶瑕佸洖璋冩垨鑰呬簨浠跺垎鍙?            # 绠€鍗曡捣瑙侊紝鎴戜滑鎵撳嵃涓€涓嬶紝璇佹槑瑙ｆ瀽鎴愬姛
            op_type = full_frame[2]
            device_addr = full_frame[3]
            payload = full_frame[5 : 5 + payload_len] if payload_len > 0 else b""
            if op_type == ble_angle.OP:
                pending = self._angle_waiter
                if pending and len(payload) == ble_angle.REPLY_BYTES.get(device_addr):
                    target, seq, client, waiting = pending
                    if (
                        device_addr == target
                        and int.from_bytes(payload[:2], "little") == seq
                        and client is self.client
                        and not waiting.done()
                    ):
                        waiting.set_result(bytes(payload))
                continue
            if op_type == 0x82 and device_addr == 0xFF and self._bulk_read_callback is not None:
                self._bulk_read_callback(device_addr, payload)
                continue
            if op_type in (0x02, 0x04):
                code = payload[0] if len(payload) > 0 else 0
                if code != 0:
                    print(f"[BLE] Write operation failed with code {code}")
                    self._set_last_write_response(False, code, op_type, device_addr, payload)
                else:
                    self._set_last_write_response(True, 0, op_type, device_addr, payload)

            _ble_logger.debug("Valid Legacy Frame: %s", full_frame.hex())
            
            # TODO: 濡傛灉闇€瑕佷笌 BLEWorker 鑱斿姩锛岄渶瑕佸湪杩欓噷璋冪敤鍥炶皟
            continue
            
            # --- 浠ヤ笅鏄師鏈殑"甯︽牎楠?閫昏緫锛岀湅鏉ユ槸涓嶅鐨勶紝鏆傛椂娉ㄩ噴鎺?---
            """
            # 甯歌鍗忚澶勭悊 (甯︽牎楠?
            # 妫€鏌ュ畬鏁村抚 (甯уご2瀛楄妭 + 闀垮害1瀛楄妭 + 鏁版嵁N瀛楄妭 + 鏍￠獙1瀛楄妭 + 甯у熬2瀛楄妭)
            if len(self.received_data) < 5:
                return  # 绛夊緟鏇村鏁版嵁

            payload_len = self.received_data[2]
            total_len = 2 + 1 + payload_len + 1 + 2  # 甯уご+闀垮害+鏁版嵁+鏍￠獙+甯у熬
            # ... (鐪佺暐)
            """

    def create_frame(self, data: bytes) -> bytearray:
        """Create protocol frame."""
        # 甯х粨鏋? [HEADER][LEN][DATA][CHECKSUM][FOOTER]
        frame = bytearray(HEADER)
        frame.append(len(data))  # 闀垮害瀛楄妭
        frame.extend(data)

        # 璁＄畻鏍￠獙鍜?(鏁版嵁閮ㄥ垎寮傛垨)
        checksum = 0
        for b in data:
            checksum ^= b
        frame.append(checksum)
        frame.extend(FOOTER)
        return frame

    @staticmethod
    def _safe_text(value):
        if value is None:
            return ""
        return str(value).strip()

    @staticmethod
    def _normalize_address(address):
        text = str(address or "").strip()
        return text.upper()

    def _build_scan_record(self, device=None, advertisement_data=None, fallback_address=""):
        address = self._normalize_address(
            getattr(device, "address", None) or fallback_address
        )
        adv_name = self._safe_text(getattr(advertisement_data, "local_name", None))
        device_name = self._safe_text(getattr(device, "name", None))
        name = adv_name or device_name
        display_name = f"{name} ({address})" if name else address

        rssi = getattr(advertisement_data, "rssi", None)
        if rssi is None:
            rssi = getattr(device, "rssi", None)
        try:
            rssi = int(rssi) if rssi is not None else None
        except (TypeError, ValueError):
            rssi = None

        if not address and not name:
            return None

        if not address:
            # Fallback for unusual backends that may hide address.
            address = name
            display_name = name

        return {
            "address": address,
            "name": name,
            "display_name": display_name,
            "rssi": rssi,
        }

    def get_cached_scan_device(self, address):
        key = self._normalize_address(address)
        if not key:
            return None
        return self._scan_device_cache.get(key)

    def get_last_scan_records(self):
        return list(self._last_scan_records)

    async def connect_directly(self, target_name=None, target_address=None, callback=None):
        """鐩存帴杩炴帴钃濈墮璁惧 (priority: address -> name)."""
        target_name = self._safe_text(target_name)
        target_address = self._normalize_address(target_address)
        device = None

        if target_address:
            device = self.get_cached_scan_device(target_address)
            if device is None:
                find_by_address = getattr(BleakScanner, "find_device_by_address", None)
                if callable(find_by_address):
                    try:
                        device = await find_by_address(target_address)
                    except TypeError:
                        try:
                            device = await find_by_address(target_address, timeout=8.0)
                        except Exception as e:
                            print(f"[BLE] find_device_by_address failed: {e}")
                    except Exception as e:
                        print(f"[BLE] find_device_by_address failed: {e}")

        if device is None and target_name:
            try:
                device = await BleakScanner.find_device_by_name(target_name)
            except Exception as e:
                print(f"[BLE] find_device_by_name failed: {e}")

        if device is None and target_address:
            try:
                await self.BLE_scan()
                device = self.get_cached_scan_device(target_address)
            except Exception as e:
                print(f"[BLE] fallback scan before connect failed: {e}")

        if device is None and target_name and self._scan_device_cache:
            name_lower = target_name.lower()
            for cached_device in self._scan_device_cache.values():
                cached_name = self._safe_text(getattr(cached_device, "name", None))
                if cached_name.lower() == name_lower:
                    device = cached_device
                    break

        if not device:
            print(f"Device not found (address={target_address}, name={target_name})")
            return False

        self._clear_note_state()
        client = BleakClient(device, disconnected_callback=self.on_disconnect)
        self.client = client
        await client.connect()
        deadline = time.monotonic() + ble_notes.QUERY_WINDOW_SECONDS
        if self.client is not client:
            return False
        self._note_query_deadline = deadline

        def notify_current(characteristic, data):
            if self.client is client:
                self.notification_handler(characteristic, data)

        self.received_data.clear()
        try:
            await client.start_notify(NOTIFY_UUID, notify_current)
        except Exception:
            if self.client is client:
                self._clear_note_state()
            raise

        if self.client is not client or self._note_query_deadline is None:
            return False
        self.is_connected = True
        if self.note_list is None and time.monotonic() < deadline:
            self._note_query_task = asyncio.create_task(self._query_note_catalog(client, deadline))
        resolved_name = self._safe_text(getattr(device, "name", None)) or target_name
        resolved_address = self._normalize_address(getattr(device, "address", None)) or target_address
        self.device_name = resolved_name or resolved_address  # 璁板綍璁惧鍚?
        self.device_address = resolved_address
        print("Connected successfully!")
        return True

    @property
    def note_list(self):
        return self._note_catalog.notes

    @property
    def note_list_pending(self):
        deadline = self._note_query_deadline
        return self.note_list is None and deadline is not None and time.monotonic() < deadline

    def _cancel_note_query(self):
        if self._note_query_task is not None:
            self._note_query_task.cancel()
            self._note_query_task = None

    def _clear_note_state(self):
        self._cancel_note_query()
        self._note_query_deadline = None
        self._note_catalog = ble_notes.NoteCatalog()

    async def _query_note_catalog(self, client, deadline):
        started_at = time.monotonic()
        spacing = (deadline - started_at) / ble_notes.QUERY_ATTEMPTS
        for attempt in range(1, ble_notes.QUERY_ATTEMPTS + 1):
            if self.client is not client or not self.is_connected or self.note_list is not None:
                return
            attempt_end = min(started_at + attempt * spacing, deadline)
            remaining = attempt_end - time.monotonic()
            if remaining > 0:
                try:
                    await asyncio.wait_for(
                        self._write_note_query(self._capture_write(), attempt_end),
                        timeout=remaining,
                    )
                except Exception:
                    _ble_logger.debug("Note catalog query failed (slot=%s, attempt=%s)", self.slot_id, attempt, exc_info=True)
            if attempt < ble_notes.QUERY_ATTEMPTS:
                delay = attempt_end - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)

    async def _write_note_query(self, ticket, deadline):
        async with self._write_lock:
            if (
                self._connection_write_is_current(ticket, None)
                and self.note_list is None
                and time.monotonic() < deadline
            ):
                await self._write_data(ble_notes.QUERY_FRAME, ticket[2], False)

    async def BLE_scan(self):
        discovered = None
        scan_items = []
        cached_devices = {}

        try:
            discovered = await BleakScanner.discover(return_adv=True)
        except TypeError:
            discovered = await BleakScanner.discover()

        if isinstance(discovered, dict):
            for key, value in discovered.items():
                if isinstance(value, tuple) and len(value) >= 2:
                    device, advertisement_data = value[0], value[1]
                    fallback_address = key
                else:
                    device, advertisement_data = key, value
                    fallback_address = getattr(key, "address", "")

                record = self._build_scan_record(
                    device=device,
                    advertisement_data=advertisement_data,
                    fallback_address=fallback_address,
                )
                if not record:
                    continue
                scan_items.append(record)
                if device is not None:
                    cached_devices[record["address"]] = device
        else:
            for device in discovered or []:
                record = self._build_scan_record(device=device)
                if not record:
                    continue
                scan_items.append(record)
                cached_devices[record["address"]] = device

        deduped = {}
        for item in scan_items:
            address = self._normalize_address(item.get("address"))
            if not address:
                continue
            old = deduped.get(address)
            if old is None:
                deduped[address] = item
                continue
            old_rssi = old.get("rssi")
            new_rssi = item.get("rssi")
            if new_rssi is not None and (old_rssi is None or new_rssi > old_rssi):
                deduped[address] = item

        records = list(deduped.values())
        records.sort(
            key=lambda item: (
                str(item.get("display_name", "")).lower(),
                str(item.get("address", "")).lower(),
            )
        )

        self._scan_device_cache = cached_devices
        self._last_scan_records = records
        return records

    def on_disconnect(self, client):
        """鏂紑杩炴帴鍥炶皟"""
        if client is not self.client:
            return
        print("Device disconnected!")
        self.reset_battery_state()
        with self._write_state_lock:
            self.is_connected = False
            self._write_generation += 1
        self._clear_note_state()
        self._angle_client = None
        self._angle_mask = None
        self.device_name = ""
        self.device_address = ""
        with self._music_sync_lock:
            was_syncing = self._music_sync_active
            self._music_sync_active = False
            self._cancel_music_sync_timer_locked()
        if was_syncing:
            self._notify_music_update(
                "music_sync_error",
                {"error": "BLE disconnected during music sync"},
            )

    async def disconnectBLE(self):
        if (
            self.client
            and self.client.is_connected
        ):
            print("涓诲姩鏂紑钃濈墮杩炴帴")
            try:
                exit_frame = BLEWorker.build_control_mode_frame("llm")
                await asyncio.wait_for(
                    self.send_data(exit_frame),
                    timeout=self.CONTROL_MODE_WRITE_TIMEOUT_SEC,
                )
                print(f"[BLE] Blockly exit sent before disconnect: {exit_frame.hex()}")
            except Exception as e:
                print(f"[BLE] Blockly exit write failed; continuing disconnect: {e}")
            try:
                await self.client.disconnect()
            except Exception as e:
                print(f"鏂紑杩炴帴鏃跺彂鐢熼敊璇? {e}")
            print("Over")
        else:
            print("BLE client is already disconnected")

    def reserve_reset(self):
        with self._write_state_lock:
            self._write_generation += 1
            self._reset_ticket = (
                self, self._write_generation, self.client if self.is_connected else None,
            )
            return self._reset_ticket

    def release_reset(self, ticket, *, invalidate=False):
        with self._write_state_lock:
            if self._reset_ticket is ticket:
                if invalidate:
                    self._write_generation += 1
                self._reset_ticket = None

    def _capture_write(self):
        with self._write_state_lock:
            ticket = reset_write_ticket.get()
            if ticket is not None and ticket[0] is self:
                return ticket
            generation = self._write_generation if self._reset_ticket is None else None
            return self, generation, self.client if self.is_connected else None

    def _write_is_current(self, ticket, stop_signal):
        with self._write_state_lock:
            return (
                ticket[0] is self
                and ticket[1] == self._write_generation
                and (self._reset_ticket is None or self._reset_ticket is ticket)
                and (stop_signal is None or not stop_signal.is_set())
            )

    def send_data(self, data: bytes, *, motion_candidate=False, ticket=None):
        # Capture the connection and reset generation before submitting to the BLE loop.
        return self._send_data(
            data, self._capture_write() if ticket is None else ticket,
            task_stop_signal.get(), motion_candidate,
        )

    async def _send_data(self, data, ticket, stop_signal, motion_candidate=False):
        if not self._write_is_current(ticket, stop_signal):
            return False
        async with self._write_lock:
            if not self._write_is_current(ticket, stop_signal):
                return False
            return await self._write_data(data, ticket[2], motion_candidate)

    def _connection_write_is_current(self, ticket, stop_signal):
        return (
            self._write_is_current(ticket, stop_signal)
            and self.is_connected
            and ticket[2] is not None
            and ticket[2] is self.client
        )

    async def _play_notes(self, note_ids, ticket, stop_signal):
        frame = ble_notes.play_frame(note_ids)
        async with self._write_lock:
            if not self._connection_write_is_current(ticket, stop_signal):
                return False
            if note_ids:
                catalog = self.note_list
                if catalog is None:
                    raise ble_notes.NoteProtocolError(f"机位 {self.slot_id} 尚未取得音符清单")
                missing = sorted(set(note_ids) - {item["n"] for item in catalog})
                if missing:
                    numbers = "、".join(str(number) for number in missing)
                    raise ble_notes.NoteProtocolError(f"机位 {self.slot_id} 缺少音符 {numbers}")
            return await self._write_data(frame, ticket[2], False)

    async def _exchange_angle(self, target, data, ticket, stop_signal):
        client = ticket[2]
        self._angle_seq = self._angle_seq % 65535 + 1
        seq = self._angle_seq
        frame = ble_angle.packet(target, seq.to_bytes(2, "little") + data)
        loop = asyncio.get_running_loop()
        reply = loop.create_future()
        self._angle_waiter = (target, seq, client, reply)
        try:
            async def write():
                if not self._connection_write_is_current(ticket, stop_signal):
                    return False
                return await self._write_data(frame, client, target == ble_angle.WRITE, response=True)

            if not await asyncio.wait_for(write(), timeout=self.ANGLE_TIMEOUT_SEC):
                return None
            written_at = time.monotonic()
            deadline = loop.time() + self.ANGLE_TIMEOUT_SEC
            while self._connection_write_is_current(ticket, stop_signal):
                if reply.done():
                    payload = reply.result()
                    print(f"[角度协议 RX] 机位 {self.slot_id} 序号 {seq} {ble_angle.packet(target, payload).hex(' ').upper()}", flush=True)
                    return payload, written_at
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise TimeoutError()
                await asyncio.wait((reply,), timeout=min(remaining, 0.05))
            return None
        except TimeoutError as exc:
            if target == ble_angle.CAPABILITIES:
                message = "没有收到 0B FE v1 应答，需要支持角度协议的固件"
            else:
                message = "没有收到匹配的 0B FF 应答，停止本次动作"
            raise ble_angle.AngleProtocolError(f"机位 {self.slot_id} 序号 {seq} {message}") from exc
        except Exception as exc:
            raise ble_angle.AngleProtocolError(f"机位 {self.slot_id} 序号 {seq} 蓝牙写入失败：{exc}") from exc
        finally:
            self._angle_waiter = None
            reply.cancel()

    async def _send_angles(self, addresses, item_count, data, ticket, stop_signal):
        async with self._write_lock:
            if not self._connection_write_is_current(ticket, stop_signal):
                return False
            client = ticket[2]
            try:
                mtu = client.mtu_size
            except (AttributeError, RuntimeError):
                mtu = None
            if not isinstance(mtu, int) or mtu - 3 < ble_angle.frame_size(item_count):
                required = ble_angle.frame_size(item_count)
                raise ble_angle.AngleProtocolError(f"机位 {self.slot_id} 的蓝牙连接容量不足，角度帧需要一次写入 {required} 字节")
            if self._angle_client is not client:
                self._angle_client = client
                self._angle_mask = None
                self._angle_seq = 0
            if self._angle_mask is None:
                answer = await self._exchange_angle(ble_angle.CAPABILITIES, b"", ticket, stop_signal)
                if answer is None:
                    return False
                payload, _ = answer
                mask = int.from_bytes(payload[4:6], "little")
                if payload[2:4] != bytes((0, ble_angle.VERSION)) or mask & ~ble_angle.SERVO_MASK:
                    raise ble_angle.AngleProtocolError(f"机位 {self.slot_id} 需要支持角度协议 v1 的固件")
                self._angle_mask = mask
            missing = [address for address in addresses if not (self._angle_mask & (1 << (address - 1)))]
            if missing:
                raise ble_angle.AngleProtocolError(f"机位 {self.slot_id} 的舵机 {missing} 缺少角度写入能力")
            if data is None:
                return True
            answer = await self._exchange_angle(ble_angle.WRITE, data, ticket, stop_signal)
            if answer is None:
                return False
            payload, written_at = answer
            seq = int.from_bytes(payload[:2], "little")
            status, address = payload[2:]
            if status != 0 or address != 0:
                raise ble_angle.AngleProtocolError(
                    f"机位 {self.slot_id} 角度写入失败，序号 {seq} 状态 {status:02X} 舵机 {address}"
                )
            return written_at

    async def _write_data(self, data, client, motion_candidate, **write_options):
        """Send bytes to BLE characteristic."""
        try:
            ble_debug.record(self.slot_id, "sending", data, motion_candidate)
        except Exception:
            _ble_logger.exception("BLE debug recording failed")
        # print("manbo")
        if not self.is_connected or client is None or self.client is not client:
            _ble_logger.debug("Not connected!")
            try:
                ble_debug.record(self.slot_id, "disconnected", data, motion_candidate)
            except Exception:
                _ble_logger.exception("BLE debug recording failed")
            return False

        _ble_logger.debug("Sending data: %s", data.hex())
        try:
            await write_gatt_with_console(
                client, WRITE_UUID, data, target=f"机位 {self.slot_id}", **write_options,
            )
        except Exception:
            try:
                ble_debug.record(self.slot_id, "failed", data, motion_candidate)
            except Exception:
                _ble_logger.exception("BLE debug recording failed")
            raise
        try:
            ble_debug.record(self.slot_id, "sent", data, motion_candidate)
        except Exception:
            _ble_logger.exception("BLE debug recording failed")
        _ble_logger.debug("Data sent successfully!")
        return True

    async def set_name(self, new_name: str):
        """淇敼钃濈墮璁惧鍚嶇О (Custom Protocol)"""
        if not self.is_connected or not self.client:
            print("Not connected!")
            return False
            
        try:
            # 闃叉姈妫€鏌ワ細闃叉鍓嶇閲嶅璋冪敤
            now = time.time()
            if new_name == self._last_rename_name and (now - self._last_rename_time) < 3.0:
                print(f"Rename '{new_name}' ignored (Debounce: {now - self._last_rename_time:.1f}s)")
                return True # 鍋囪鎴愬姛
                
            # Protocol: [HEADER][OP][ADDR][LEN][DATA][FOOTER]
            # OP_RENAME = 0xB2 (Custom defined)
            # ADDR = 0xFF (System/Broadcast)
            
            name_bytes = new_name.encode('utf-8')
            length = len(name_bytes)
            
            if length > 255:
                print(f"Name too long: {length} bytes")
                return False

            frame = bytearray()
            frame.extend(HEADER)
            frame.append(0xB2)  # OP_RENAME
            frame.append(0xE0)  # ADDR changed to E0 per user request
            frame.append(length)
            frame.extend(name_bytes)
            frame.extend(FOOTER)

            print(f"Sending Rename Frame: {frame.hex()}")
            
            # Reuse send_data logic but await it directly since we are async
            # Note: send_data is async in BLEController
            await self.send_data(frame)
            
            self.device_name = new_name # Update local cache
            self._last_rename_name = new_name
            self._last_rename_time = now
            
            return True
        except Exception as e:
            print(f"Failed to update device name: {e}")
            return False


class BLEWorker:
    # 甯уご 甯у熬
    HEADER = b"\xaa\x55"
    FOOTER = b"\x0d\x0a"
    # 长 TTS 多 GATT 片时片间间隔（秒）
    TTS_GATT_CHUNK_PACE_SEC = 0.01

    # 璁惧绫诲瀷瀹氫箟
    DEV_SERVO_BASE = 0x01  # 鑸垫満鍩哄湴鍧€ 鑸垫満1鍦板潃 (瀵瑰簲 MagosRobot.RightHand)
    DEV_SERVO_1 = 0x01  # 鑸垫満1鍦板潃 (瀵瑰簲 MagosRobot.RightHand)
    DEV_SERVO_2 = 0x02  # 鑸垫満2鍦板潃 (瀵瑰簲 MagosRobot.RightArm)
    DEV_SERVO_3 = 0x03  # 鑸垫満3鍦板潃 (瀵瑰簲 MagosRobot.RightShoulder)
    DEV_SERVO_4 = 0x04  # 鑸垫満4鍦板潃 (瀵瑰簲 MagosRobot.LeftHand)
    DEV_SERVO_5 = 0x05  # 鑸垫満5鍦板潃 (瀵瑰簲 MagosRobot.LeftArm)
    DEV_SERVO_6 = 0x06  # 鑸垫満6鍦板潃 (瀵瑰簲 MagosRobot.LeftShoulder)
    DEV_SERVO_7 = 0x07  # 鑸垫満7鍦板潃 (瀵瑰簲 MagosRobot.Header)
    DEV_SERVO_8 = 0x08  # 鑸垫満8鍦板潃 (瀵瑰簲 MagosRobot.Base)
    DEV_SERVO_9 = 0x09  # 鑸垫満9鍦板潃 (瀵瑰簲 MagosRobot.Body)
    DEV_SERVO_10 = 0x0A  # 鑸垫満10鍦板潃

    servo_multiple_read_addrs = [
        0x01,
        0x02,
        0x03,
        0x04,
        0x05,
        0x06,
        0x07,
        0x08,
        0x09,
        0x0A,
    ]  # 鎵归噺璇诲彇鑸垫満鍦板潃

    DEV_Servo_UNlock = [0xA5, 0xF5, 0x5F, 0x5A]  # 瑙ｉ櫎鑸垫満閿佹寚浠?    DEV_Servo_lock = [0x5A, 0x5F, 0xF5, 0xA5]  # 寮€鍚埖鏈洪攣鎸囦护

    DEV_CAP_KEY_BASE = 0xA1  # 鐢靛寮忔寜閿熀鍦板潃
    DEV_CAP_KEY_1 = 0xA1  # 鐢靛寮忔寜閿?鍦板潃
    DEV_CAP_KEY_2 = 0xA2  # 鐢靛寮忔寜閿?鍦板潃

    key_multiple_read_addrs = [0xA1, 0xA2]  # 鎵归噺璇诲彇鐢靛寮忔寜閿湴鍧€

    DEV_VOICE_BASE = 0xB1  # 璇煶璁惧鍩哄湴鍧€
    
    # 鏂板鐢甸噺鐩稿叧瀹氫箟
    OP_POWER = 0xB0
    DEV_BATTERY = 0xFF
    OP_RENAME = 0xB2 # 淇敼钃濈墮鍚嶇О
    OP_WIFI = 0xB3 # WIFI
    OP_CONTROL_MODE = 0xB8
    TARGET_CONTROL_MODE_LLM = 0x01
    TARGET_CONTROL_MODE_BLOCKLY = 0x02
    
    # OTA Trigger Command
    OP_BLE_CMD = 0xB2
    target_BLE_OTA = 0xB0

    WIFI_Rset = 0xE1 # 閲嶇疆WIFI
    WIFI_ssid = 0xE2 # WIFI鐨勫悕瀛?
    WIFI_password = 0xE3 # WIFI鐨勫瘑鐮?
    # # 淇″彿瀹氫箟 鎵弿鍒扮殑璁惧鍒楄〃
    # devices_found = pyqtSignal(list)
    # # 娣诲姞杩炴帴鐘舵€佷唬鐮?    # connection_staus_changed = pyqtSignal(bool)

    def __init__(self, ble_handle, loop):
        super().__init__()
        self.ble_handle = ble_handle  # BLE澶勭悊绫诲疄渚?
        self.loop = loop  # 浜嬩欢寰幆 鐢ㄤ簬杩炴帴鍜屾壂鎻忥紙涓昏鏄敤浜庤摑鐗欒祫婧愮殑寮傛璁块棶锛?
        self.callbacks = {}  # 璁惧绫诲瀷鍒板洖璋冨嚱鏁扮殑鏄犲皠
        self.pose_read_lock = threading.Lock()
        self.ble_handle._bulk_read_callback = self._parse_bulk_data
        self.buffer = bytearray()  # 鐢ㄤ簬瀛樺偍鎺ユ敹鐨勬暟鎹紦鍐插尯
        self._write_response_event = threading.Event()
        self._write_response_lock = threading.Lock()
        self._last_write_response = None

    def prepare_tts_completion(self):
        return self.ble_handle.prepare_tts_completion()

    def wait_tts_completion(self, timeout):
        return self.ble_handle.wait_tts_completion(timeout)

    async def scan(self):
        devices = await self.ble_handle.BLE_scan()
        return devices

    async def connect(self, target):
        if isinstance(target, dict):
            return await self.ble_handle.connect_directly(
                target_name=target.get("name"),
                target_address=target.get("address"),
            )
        return await self.ble_handle.connect_directly(
            target_name=target,
            target_address=target,
        )

    async def set_name(self, new_name):
        return await self.ble_handle.set_name(new_name)

    async def disconnect(self):
        print(self.is_connected())
        if self.is_connected():
            await self.ble_handle.disconnectBLE()

    def capture_write(self):
        return self.ble_handle._capture_write()

    def program_write_ticket(self):
        tickets = program_write_tickets.get()
        if tickets is not None and self in tickets:
            return tickets[self]
        return self.capture_write()

    def write_is_current(self, ticket):
        return self.ble_handle._connection_write_is_current(ticket, task_stop_signal.get())

    def prepare_angles(self, addresses, item_count, ticket):
        return asyncio.run_coroutine_threadsafe(
            self.ble_handle._send_angles(addresses, item_count, None, ticket, task_stop_signal.get()),
            self.loop,
        )

    def write_angles(self, commands, *, ticket=None):
        addresses, payload = ble_angle.encode_items(commands)
        if ticket is None:
            ticket = self.program_write_ticket()
        return asyncio.run_coroutine_threadsafe(
            self.ble_handle._send_angles(addresses, len(addresses), payload, ticket, task_stop_signal.get()),
            self.loop,
        )

    def write_notes(self, note_ids):
        stop_signal = task_stop_signal.get()
        if stop_signal is not None and stop_signal.is_set():
            raise SystemExit("Task stopped")
        return asyncio.run_coroutine_threadsafe(
            self.ble_handle._play_notes(tuple(note_ids), self.program_write_ticket(), stop_signal),
            self.loop,
        )

    def send_data(self, data, *, motion_candidate=False, ticket=None):
        stop_signal = task_stop_signal.get()
        if stop_signal is not None and stop_signal.is_set():
            raise SystemExit("Task stopped")
        options = {"motion_candidate": True} if motion_candidate else {}
        tickets = program_write_tickets.get()
        if ticket is None and tickets is not None:
            ticket = tickets.get(self)
        if ticket is not None:
            options["ticket"] = ticket
        coroutine = self.ble_handle.send_data(data, **options)
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop)

    def register_callback(self, device_type, callback):
        self.callbacks[device_type] = callback

    def is_connected(self):
        """Check BLE connection state."""
        return self.ble_handle.is_connected

    def read_single(self, device_addr):
        """Read single device status."""
        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(0x01)  # 鍗曡澶囪
        frame.append(device_addr)
        frame.append(0x00)  # 鏁版嵁闀垮害0
        frame.extend(self.FOOTER)
        self.send_data(frame)

    def set_battery_display_mode(self, enabled: bool):
        """
        鎺у埗鏈鸿韩鐢甸噺鏄剧ず寮€鍏?        鍗忚: [AA 55] [B0] [FC] [01] [00/01] [0D 0A]
        娉ㄦ剰锛氬凡绉婚櫎鏍￠獙鍜?        """
        op_code = 0xB0
        addr = 0xFC
        data_val = 0x01 if enabled else 0x00
        
        frame = bytearray()
        frame.extend(self.HEADER)     # AA 55
        frame.append(op_code)         # B0
        frame.append(addr)            # FC
        frame.append(0x01)            # Len = 1
        frame.append(data_val)        # Data
        
        # 绉婚櫎鏍￠獙鍜?        # checksum = op_code ^ addr ^ 0x01 ^ data_val
        # frame.append(checksum)        # CheckSum
        
        frame.extend(self.FOOTER)     # 0D 0A
        
        print(f"Set Battery Display: {'ON' if enabled else 'OFF'}, Frame: {frame.hex()}")
        return self.send_data(frame)

    def set_battery_update_pause(self, paused, duration=0):
        """
        璁剧疆鐢甸噺鏇存柊鏆傚仠鐘舵€?(浠ｇ悊鏂规硶)
        """
        self.ble_handle.set_battery_update_pause(paused, duration)

    def send_ota_start_command(self):
        """鍙戦€?OTA 鍚姩鎸囦护"""
        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(self.OP_BLE_CMD)
        frame.append(self.target_BLE_OTA)
        frame.append(0x01) # Length
        frame.append(0x01) # Data: 1 to Start
        frame.extend(self.FOOTER)
        print(f"Sending OTA Start: {frame.hex()}")
        self.send_data(frame)

    def send_wifi_reset(self):
        """鍙戦€乄IFI閲嶇疆鎸囦护"""
        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(self.OP_WIFI)
        frame.append(self.WIFI_Rset)
        frame.append(0x01) # Length
        frame.append(0x01) # Data: 1 to trigger
        frame.extend(self.FOOTER)
        print(f"Sending WIFI Reset: {frame.hex()}")
        self.send_data(frame)

    def send_wifi_config(self, ssid, password):
        """鍙戦€乄IFI璐﹀彿瀵嗙爜閰嶇疆"""
        import time
        # 1. Send SSID
        ssid_bytes = ssid.encode('utf-8')
        frame_ssid = bytearray()
        frame_ssid.extend(self.HEADER)
        frame_ssid.append(self.OP_WIFI)
        frame_ssid.append(self.WIFI_ssid)
        frame_ssid.append(len(ssid_bytes))
        frame_ssid.extend(ssid_bytes)
        frame_ssid.extend(self.FOOTER)
        print(f"Sending WIFI SSID: {ssid} (Hex: {frame_ssid.hex()})")
        self.send_data(frame_ssid)
        
        time.sleep(0.2) # Avoid packet loss
        
        # 2. Send Password
        pwd_bytes = password.encode('utf-8')
        frame_pwd = bytearray()
        frame_pwd.extend(self.HEADER)
        frame_pwd.append(self.OP_WIFI)
        frame_pwd.append(self.WIFI_password)
        frame_pwd.append(len(pwd_bytes))
        frame_pwd.extend(pwd_bytes)
        frame_pwd.extend(self.FOOTER)
        # Mask password in log
        print(f"Sending WIFI Password: {'*' * len(password)} (len={len(pwd_bytes)})")
        self.send_data(frame_pwd)

    def send_custom_frame(self, frame):
        """Send custom protocol frame."""
        print(f"[BLE] Sending Custom Frame: {frame.hex()}")
        return self.send_data(frame)

    @classmethod
    def build_control_mode_frame(cls, mode):
        """Build the 7-byte no-data/no-XOR control-mode frame."""
        normalized = str(mode or "").strip().lower()
        targets = {
            "llm": cls.TARGET_CONTROL_MODE_LLM,
            "blockly": cls.TARGET_CONTROL_MODE_BLOCKLY,
        }
        if normalized not in targets:
            raise ValueError("mode must be 'llm' or 'blockly'")
        return bytearray(
            [0xAA, 0x55, cls.OP_CONTROL_MODE, targets[normalized], 0x00, 0x0D, 0x0A]
        )

    def send_control_mode(self, mode):
        """Send Op=0xB8 over NUS Write; no device ACK is required."""
        frame = self.build_control_mode_frame(mode)
        print(f"[BLE] Sending Control Mode: mode={mode} frame={frame.hex()}")
        return self.send_custom_frame(frame)

    def write_single(self, device_addr, data):
        """Write single device command."""
        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(0x02)  # 鍗曡澶囧啓
        frame.append(device_addr)
        frame.append(len(data))
        frame.extend(data)
        frame.extend(self.FOOTER)
        # 语音 0xB1：打印真正送入 send_data 的原始帧（与 access 日志同走 stderr）
        if int(device_addr) == 0xB1:
            print(
                f"[BLE_TX] addr=0xB1 frame={bytes(frame).hex()}",
                file=sys.stderr,
                flush=True,
            )
        return self.send_data(frame, motion_candidate=1 <= int(device_addr) <= 10)

    def write_tts(self, data):
        """
        TTS 专用下发（Addr=0xB1）。
        帧：[AA 55] [02] [B1] [Len u16 LE] [UTF-8 Data] [0D 0A]
        Data 最大 1024 字节。若整帧超过 ATT 可写长度(mtu-3)，按字节切 GATT 片，
        由固件组包后一次播报。多片时片间短暂停顿（TTS_GATT_CHUNK_PACE_SEC）。
        """
        payload = bytes(data or b"")
        if len(payload) > 1024:
            raise ValueError(f"TTS payload too long: {len(payload)} > 1024")
        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(0x02)
        frame.append(0xB1)
        frame.extend(len(payload).to_bytes(2, "little"))
        frame.extend(payload)
        frame.extend(self.FOOTER)

        pace_sec = float(getattr(self, "TTS_GATT_CHUNK_PACE_SEC", 0.01) or 0.0)

        stop_signal = task_stop_signal.get()
        if stop_signal is not None and stop_signal.is_set():
            raise SystemExit("Task stopped")
        ticket = self.ble_handle._capture_write()

        async def _send_tts_chunks():
            client = ticket[2]
            mtu = getattr(client, "mtu_size", None) if client else None
            if not isinstance(mtu, int) or mtu < 23:
                mtu = 23
            att_max = max(20, int(mtu) - 3)
            total = len(frame)
            n_chunks = (total + att_max - 1) // att_max if total else 1
            pace_ms = int(round(pace_sec * 1000)) if n_chunks > 1 and pace_sec > 0 else 0
            print(
                f"[BLE_TX] addr=0xB1 mtu={mtu} att_max={att_max} "
                f"frame_len={total} chunks={n_chunks} pace_ms={pace_ms} "
                f"frame={bytes(frame).hex()}",
                file=sys.stderr,
                flush=True,
            )
            first = True
            for i in range(0, total, att_max):
                if not first and pace_sec > 0:
                    await asyncio.sleep(pace_sec)
                first = False
                chunk = bytes(frame[i : i + att_max])
                if not await self.ble_handle._send_data(chunk, ticket, stop_signal):
                    return False
            return True

        try:
            return asyncio.run_coroutine_threadsafe(
                _send_tts_chunks(), self.loop
            )
        except Exception as e:
            raise RuntimeError(
                f"TTS BLE write failed (check ATT MTU for ~{len(frame)}B frame): {e}"
            ) from e

    def request_music_sync(self):
        """
        Request device to publish a full music list snapshot.
        Frame: [AA 55] [B6] [04] [00] [0D 0A]
        """
        if not self.is_connected():
            raise RuntimeError("BLE device is not connected")

        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(0xB6)
        frame.append(0x04)
        frame.append(0x00)
        frame.extend(self.FOOTER)
        print(f"[Music] Request sync frame: {frame.hex()}")
        self.send_data(frame)

    def set_speech_rate(self, rate):
        """
        Set TTS speech rate.
        rate: int in [-50, 100]; 0 = default (1.0x), 100 = 2.0x.
        Frame: [AA 55] [B5] [20] [LEN] [<ASCII rate>] [0D 0A]
        """
        if not self.is_connected():
            raise RuntimeError("BLE device is not connected")
        if not isinstance(rate, int) or isinstance(rate, bool):
            raise TypeError("rate must be int")
        if rate < -50 or rate > 100:
            raise ValueError("rate out of range [-50, 100]")
        payload = str(rate).encode("ascii")
        if len(payload) > 0xFF:
            raise ValueError("rate ascii payload too long")

        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(0xB5)
        frame.append(0x20)
        frame.append(len(payload))
        frame.extend(payload)
        frame.extend(self.FOOTER)
        print(f"[Speech] set_speech_rate {rate} frame={frame.hex()}")
        self.ble_handle.speech_rate = rate
        return self.send_data(frame)

    def read_multiple(self, device_addrs, *, ticket=None):
        """
        鎵归噺璇诲彇璁惧鐘舵€?        device_addrs: [device_addr1, device_addr2, ...]
        """
        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(0x03)  # bulk read opcode
        frame.append(0xFF)  # bulk marker (must be own line; do not merge into comment above)

        # 鏁版嵁闀垮害 = 璁惧鏁伴噺
        frame.append(len(device_addrs))

        # 娣诲姞璁惧鍦板潃
        for device_addr in device_addrs:
            frame.append(device_addr)

        frame.extend(self.FOOTER)
        return self.send_data(frame, ticket=ticket) if ticket is not None else self.send_data(frame)

    def write_multiple(self, commands, *, ticket=None):
        """
        鎵归噺鎺у埗璁惧
        commands: [(device_addr, data), ...] 
        娉ㄦ剰锛歞ata 蹇呴』鏄彲杩唬瀵硅薄(濡?list, bytes, bytearray)锛屽鏋滄槸鏁存暟闇€瑕佸厛杞崲
        """
        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(0x04)  # bulk write opcode
        frame.append(0xFF)  # bulk marker (must be own line; was swallowed by # comment)

        # 楠岃瘉杈撳叆鏍煎紡
        if not commands:
            print("write_multiple: Empty commands")
            return

        # 澶勭悊涓ょ鍙傛暟鏍煎紡
        if isinstance(commands[0], tuple):
            # 鏍煎紡1: [(device_addr, data), ...]
            
            # 棰勫鐞嗭細纭繚 data 鏄?bytes/list 鏍煎紡锛屽鏋滄槸 int 鍒欒浆涓?2 瀛楄妭灏忕
            processed_commands = []
            for device_addr, data in commands:
                if isinstance(data, int):
                    # 鍋囪鏄埖鏈鸿搴︾瓑 int 鏁版嵁锛岄粯璁よ浆涓?2 瀛楄妭灏忕
                    # 娉ㄦ剰锛氭牴鎹疄闄呭崗璁皟鏁村瓧鑺傚簭鍜岄暱搴?                    data_bytes = data.to_bytes(2, 'little')
                    processed_commands.append((device_addr, data_bytes))
                else:
                    processed_commands.append((device_addr, data))
            
            # 璁＄畻鎬婚暱搴? 姣忎釜鍛戒护鍖呭惈 1瀛楄妭鍦板潃 + 1瀛楄妭闀垮害 + N瀛楄妭鏁版嵁
            data_len = sum(1 + 1 + len(data) for _, data in processed_commands)
            
            # 闀垮害闄愬埗妫€鏌?(濡傛灉鍗忚鐢?瀛楄妭琛ㄧず闀垮害锛屾渶澶?55)
            if data_len > 255:
                print(f"write_multiple: Data too long ({data_len} > 255)")
                # 杩欓噷鍙兘闇€瑕佹媶鍖呭彂閫侊紝鎴栬€呭崗璁敮鎸佹洿闀匡紵鍋囪鐩墠涓嶅仛鎷嗗寘锛屼粎鎵撳嵃璀﹀憡
            
            frame.append(data_len & 0xFF)
            
            for device_addr, data in processed_commands:
                frame.append(device_addr)
                frame.append(len(data))
                frame.extend(data)
        else:
            # 鏍煎紡2: [device_addr1, device_addr2, ...]
            # 杩欓噷鐨勯€昏緫鐪嬭捣鏉ヤ笉瀹屾暣鎴栨湁鐗瑰畾鐢ㄩ€旓紝鏆傛椂淇濇寔鍘熸牱锛屼絾娣诲姞绫诲瀷妫€鏌?            # 涔嬪墠鐨勪唬鐮侊細data_len = len(commands) ... for device_addr in commands: frame.append(device_addr)
            # 杩欎技涔庡彧鏄彂閫佷簡涓€涓插湴鍧€锛熻繖绗﹀悎 "鎵归噺鍐? 鍗忚鍚楋紵
            # 鍋囪杩欐槸涓轰簡鏌愮鐗规畩鐨勬棤鏁版嵁鎸囦护
            
            data_len = len(commands) 
            frame.append(data_len & 0xFF)
            for device_addr in commands:
                frame.append(device_addr)
                # frame.append(2)  # 鏁版嵁闀垮害鍥哄畾涓?
                # frame.extend([0, 0])  # 榛樿鏁版嵁

        frame.extend(self.FOOTER)
        # print("BLE.py 314鍙戦€佹暟鎹?", frame.hex())
        if ticket is not None:
            return self.send_data(frame, motion_candidate=True, ticket=ticket)
        return self.send_data(frame, motion_candidate=True)

    def write_voice(self, commands):
        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(0x05)  # 璇煶璁惧鎺у埗
        frame.append(0xFF)  # 鎵归噺鏍囪瘑
        frame.append(len(commands))
        for device_addr in commands:
            frame.append(device_addr)
        frame.extend(self.FOOTER)
        print(frame)
        self.send_data(frame)

    def write_voices_actions(self, commands):
        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(0x06)
        frame.append(0xFF)  # 鎵归噺鏍囪瘑
        frame.append(len(commands))
        frame.extend(commands)
        frame.extend(self.FOOTER)
        print(frame)
        self.send_data(frame)

    def return_voices_actions(self, commands):
        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(0x07)
        frame.append(0xFF)  # 鎵归噺鏍囪瘑
        frame.append(1)
        frame.append(commands)
        frame.extend(self.FOOTER)
        print(frame)
        self.send_data(frame)

    def write_background_voice(self, music):
        """
        鑳屾櫙闊充箰鎾斁鍗忚:
        鎾斁: [AA 55] [08] [FF] [LEN] [UTF-8鏂囦欢鍚峕 [0D 0A]
        鍋滄: [AA 55] [08] [01] [01] [01] [0D 0A]

        鍏朵腑 DATA 涓?UTF-8 鏂囦欢鍚嶏紝缁熶竴寮哄埗涓?*.mp3銆?        int 浠呭厑璁稿仠姝㈠摠鍏?0xFF銆?        """
        if isinstance(music, int):
            if (music & 0xFF) != 0xFF:
                raise ValueError("int payload only supports stop sentinel 0xFF")
            frame = bytearray()
            frame.extend(self.HEADER)
            frame.append(0x08)
            frame.append(0x01)
            frame.append(0x01)
            frame.append(0x01)
            frame.extend(self.FOOTER)
            return self.send_data(frame)
        else:
            payload = self._normalize_mp3_filename(music).encode("utf-8")

        if len(payload) > 0xFF:
            raise ValueError("music payload too long, max 255 bytes")

        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(0x08)
        frame.append(0xFF)  # 鎵归噺鏍囪瘑
        frame.append(len(payload))
        frame.extend(payload)
        frame.extend(self.FOOTER)
        self.send_data(frame)

    def _normalize_mp3_filename(self, music_name):
        if isinstance(music_name, (bytes, bytearray)):
            raw_name = bytes(music_name).decode("utf-8", errors="ignore").strip()
        else:
            raw_name = str(music_name or "").strip()

        if not raw_name:
            raise ValueError("music filename is empty")

        file_name = os.path.basename(raw_name).strip()
        if not file_name:
            raise ValueError("music filename is empty")
        if not file_name.lower().endswith(".mp3"):
            file_name = f"{file_name}.mp3"
        return file_name

    def _prepare_write_response_wait(self):
        with self._write_response_lock:
            self._last_write_response = None
            self._write_response_event.clear()

    def _set_last_write_response(self, success, code, op_type, device_addr, data):
        with self._write_response_lock:
            self._last_write_response = {
                "success": bool(success),
                "code": int(code),
                "op_type": int(op_type),
                "device_addr": int(device_addr),
                "data": bytes(data or b""),
            }
            self._write_response_event.set()

    def wait_for_write_response(self, timeout=3.0):
        if not self._write_response_event.wait(timeout):
            return None
        with self._write_response_lock:
            return dict(self._last_write_response or {})

    def write_background_voice_delete(self, music_name, timeout=3.0, wait_ack=True):
        """
        鍒犻櫎鑳屾櫙闊充箰鏂囦欢鍗忚:
        [AA 55] [08] [02] [LEN] [UTF-8 鏂囦欢鍚峕 [0D 0A]
        """
        if not self.is_connected():
            raise RuntimeError("BLE device is not connected")

        file_name = self._normalize_mp3_filename(music_name)
        payload = file_name.encode("utf-8")
        if len(payload) > 0xFF:
            raise ValueError("music delete payload too long, max 255 bytes")

        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(0x08)
        frame.append(0x02)
        frame.append(len(payload))
        frame.extend(payload)
        frame.extend(self.FOOTER)

        if not wait_ack:
            self.send_data(frame)
            return {"success": True, "file_name": file_name, "ack": None}

        ack_owner = self.ble_handle if hasattr(self.ble_handle, "_prepare_write_response_wait") else self
        ack_owner._prepare_write_response_wait()
        send_future = self.send_data(frame)
        send_future.result(timeout=max(float(timeout), 0.5))

        ack = ack_owner.wait_for_write_response(timeout=timeout)
        if not ack:
            raise TimeoutError(f"delete ack timeout for {file_name}")
        if not ack.get("success"):
            code = int(ack.get("code", -1))
            raise RuntimeError(f"delete nack for {file_name}, code={code}")

        return {"success": True, "file_name": file_name, "ack": ack}

    def write_emoji(self, commands, *, ticket=None):
        """
        鍙戦€佽〃鎯?(甯歌琛ㄦ儏浣跨敤鏂板崗璁?
        鍗忚: [AA 55] [09] [FF] [01] [Data] [0D 0A]
        """
        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(0x09)        # 09
        frame.append(0xFF)        # FF
        frame.append(0x01)        # 01
        frame.append(commands)    # 琛ㄦ儏 ID
        frame.extend(self.FOOTER)
        print(f"[TX] Sending Emoji ID: {commands}, Frame: {frame.hex()}")
        if ticket is not None:
            self.send_data(frame, ticket=ticket)
        else:
            self.send_data(frame)

    def write_special_emoji(self, emoji_id):
        """
        鍙戦€佺壒娈婅〃鎯?        鍗忚: [AA 55] [B4] [01] [01] [Data] [0D 0A]
        Data: 0=鐚埜鐖? 1=鐚濡? 2=鐚効瀛?        """
        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(0xB4)        # 鎿嶄綔鐮?B4 (鏄剧ず灞?
        frame.append(0x01)        # 鐩爣鍦板潃 01
        frame.append(0x01)        # 鏁版嵁闀垮害 01
        frame.append(emoji_id)    # 鏁版嵁 (0, 1, 2)
        frame.extend(self.FOOTER)
        
        print(f"Sending Special Emoji ID: {emoji_id}, Frame: {frame.hex()}")
        self.send_data(frame)

    def write_dance(self, commands):
        """Send dance-mode command."""
        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(0x0A)
        frame.append(0xFF)  # 鎵归噺鏍囪瘑
        frame.append(commands)
        frame.extend(self.FOOTER)
        print(frame)
        self.send_data(frame)

    def write_Servo_lock(self, commands):
        """
        鎺у埗鑸垫満閿?        commands: [(device_addr, data), ...] 鎴?[device_addr1, device_addr2, ...]
        """
        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(0xA5)  # servo lock batch opcode
        frame.append(0xFF)  # bulk marker (must be own line)

        # 澶勭悊涓ょ鍙傛暟鏍煎紡
        if isinstance(commands[0], tuple):
            # 鏍煎紡1: [(device_addr, data), ...]
            data_len = sum(2 + len(data) for _, data in commands)
            frame.append(data_len)
            for device_addr, data in commands:
                frame.append(device_addr)
                frame.append(len(data))
                frame.extend(data)
        else:
            # 鏍煎紡2: [device_addr1, device_addr2, ...]
            # 涓烘瘡涓澶囧湴鍧€娣诲姞榛樿鏁版嵁[0,0]
            data_len = len(commands)  # 姣忎釜璁惧: 1瀛楄妭鍦板潃 + 1瀛楄妭闀垮害 + 1瀛楄妭鏁版嵁
            frame.append(data_len)
            for device_addr in commands:
                frame.append(device_addr)
                # frame.append(2)  # 鏁版嵁闀垮害鍥哄畾涓?
                # frame.extend([0, 0])  # 榛樿鏁版嵁

        frame.extend(self.FOOTER)
        print("BLE.py 348鍙戦€佹暟鎹?", frame.hex())
        self.send_data(frame)

    def send_servo_torque_unlock_all(self):
        """发送 0xA5 全舵机解锁命令；载荷必须是裸 4 字节魔数。"""
        frame = bytearray()
        frame.extend(self.HEADER)
        frame.extend([0xA5, 0xFF, 0x04])
        frame.extend(self.DEV_Servo_UNlock)
        frame.extend(self.FOOTER)
        print("Sending servo torque unlock-all:", frame.hex())
        self.send_data(frame)
        return bytes(frame)

    '''def write_multiple(self,commands):
        """
        鎵归噺鎺у埗璁惧
        commands: [(device_addr, data), ...]
        """
        frame = bytearray()
        frame.extend(self.HEADER)
        frame.append(0x04)  # 鎵归噺鍐?        frame.append(0xFF)  # 鎵归噺鏍囪瘑

        # 璁＄畻鏁版嵁鎬婚暱搴?        data_len = sum(1 + len(data) for _, data in commands)
        frame.append(data_len)

        # 娣诲姞鍛戒护鍒楄〃
        for device_addr, data in commands:
            frame.append(device_addr)
            frame.append(len(data))
            frame.extend(data)

        frame.extend(self.FOOTER)
        self.send_data(frame)'''

    def _notification_handler(
        self, characteristic: BleakGATTCharacteristic, data: bytearray
    ):
        self.buffer.extend(data)
        print(f"ble.376 Received data: {data.hex()}")
        while len(self.buffer) >= 7:  # 鏈€灏忓抚闀垮害
            # 鏌ユ壘甯уご
            start_idx = self.buffer.find(self.HEADER)
            if start_idx == -1:
                self.buffer.clear()
                return

            if start_idx > 0:
                self.buffer = self.buffer[start_idx:]
                continue

            # 妫€鏌ユ渶灏忛暱搴?            if len(self.buffer) < 7:
                return

            # 鑾峰彇鏁版嵁闀垮害
            data_len = self.buffer[4]
            total_len = 5 + data_len + 2  # 澶?B + 鏁版嵁 + 灏?B

            if len(self.buffer) < total_len:
                return  # 绛夊緟瀹屾暣甯?
            # 鎻愬彇瀹屾暣甯?            frame = bytes(self.buffer[:total_len])
            self.buffer = self.buffer[total_len:]

            # 楠岃瘉甯у熬
            if frame[-2:] != self.FOOTER:
                print("Invalid frame footer")
                return

            # 瑙ｆ瀽甯?            self._parse_frame(frame)

    def _parse_frame(self, frame):
        op_type = frame[2]
        device_addr = frame[3]
        data_len = frame[4]
        data = frame[5 : 5 + data_len] if data_len > 0 else b""
        print(f"ble.416 data: {data.hex()}")

        # Single device response
        if op_type == 0x81:
            if device_addr in self.callbacks:
                self.callbacks[device_addr](device_addr, data)
            else:
                print(f"Received data from device {device_addr:02X}: {data.hex()}")

        # 鎵归噺鍝嶅簲
        elif op_type == 0x82:
            self._parse_bulk_data(device_addr, data)

        # 浜嬩欢涓婃姤
        elif op_type == 0xF0:
            print(f"Event from device {device_addr:02X}: {data.hex()}")
            if device_addr in self.callbacks:
                self.callbacks[device_addr](data)

        # 鍐欐搷浣滃搷搴?        elif op_type in (0x02, 0x04):
            code = data[0] if len(data) > 0 else 0
            if code != 0:
                print(f"Write operation failed with code {code}")
                self._set_last_write_response(False, code, op_type, device_addr, data)
            else:
                print("Write operation succeeded")
                self._set_last_write_response(True, 0, op_type, device_addr, data)

    def _parse_bulk_data(self, bulk_type, data):
        index = 0
        while index < len(data):
            if index + 2 > len(data):
                return
            dev_addr = data[index]
            index += 1
            dev_data_len = data[index]
            index += 1
            if index + dev_data_len > len(data):
                return
            dev_data = data[index : index + dev_data_len]
            index += dev_data_len

            # 妫€鏌ユ槸鍚︽湁鍥炶皟鍑芥暟
            if dev_addr in self.servo_multiple_read_addrs:
                if self.DEV_SERVO_BASE in self.callbacks:
                    self.callbacks[self.DEV_SERVO_BASE](dev_addr, dev_data)
            elif dev_addr in self.key_multiple_read_addrs:
                if self.DEV_CAP_KEY_BASE in self.callbacks:
                    self.callbacks[self.DEV_CAP_KEY_BASE](dev_addr, dev_data)
            else:
                print(f"Bulk data from device {dev_addr:02X}: {dev_data.hex()}")
