"""Keyboard shortcuts, execution confirmations and event subscriptions."""

import json
import re
import threading
import time
import uuid

from flask import Response, jsonify, request

from HttpServer.mylib.ShortcutActions import (
    GlobalShortcutListener,
    ShortcutActionRepository,
    macos_accessibility_hint,
    normalize_key_binding,
)


class ShortcutHandlers:
    """Resolve shortcut bindings and dispatch confirmed actions to the task runner."""

    def _init_shortcut_actions_runtime(self):
        self.shortcut_repo = None
        self.shortcut_listener = None
        self._shortcut_stream_lock = threading.Lock()
        self._shortcut_stream_changed = threading.Condition(self._shortcut_stream_lock)
        self._shortcut_stream_version = 0
        init_error = ""
        store_path = ""
        try:
            self.shortcut_repo = ShortcutActionRepository(self.current_dir)
            store_path = getattr(self.shortcut_repo, "store_path", "")
        except Exception as e:
            init_error = str(e)
            self.shortcut_repo = None

        init_message = "Shortcut runtime ready" if not init_error else "Shortcut runtime disabled"
        self._shortcut_stream_payload = {
            "event_type": "init",
            "message": init_message,
            "error": init_error,
            "ts": time.time(),
        }
        self._shortcut_pending_events = {}
        self._shortcut_binding_last_trigger = {}
        self._shortcut_listener_status = {
            "enabled": False,
            "error": init_error,
            "permissions_hint": macos_accessibility_hint(),
            "store_path": store_path,
        }

    def _start_shortcut_listener(self):
        if not getattr(self, "shortcut_repo", None):
            return
        if getattr(self, "shortcut_listener", None):
            try:
                self.shortcut_listener.stop()
            except Exception:
                pass

        bindings = []
        for item in self.shortcut_repo.list_items():
            kb = item.key_binding if isinstance(item.key_binding, dict) else {}
            normalized = str(kb.get("normalized") or "").strip().lower()
            if normalized:
                bindings.append(normalized)

        self.shortcut_listener = GlobalShortcutListener(
            on_trigger=self._on_shortcut_binding_trigger
        )
        ok = self.shortcut_listener.start(bindings)
        self._shortcut_listener_status["enabled"] = bool(ok)
        self._shortcut_listener_status["error"] = (
            "" if ok else str(getattr(self.shortcut_listener, "last_error", "") or "")
        )
        self._emit_shortcut_event(
            {
                "event_type": "listener_status",
                "enabled": self._shortcut_listener_status["enabled"],
                "error": self._shortcut_listener_status["error"],
                "permissions_hint": self._shortcut_listener_status["permissions_hint"],
            }
        )

    def _refresh_shortcut_listener_bindings(self):
        if not getattr(self, "shortcut_listener", None):
            return
        if not getattr(self, "shortcut_repo", None):
            return
        bindings = []
        for item in self.shortcut_repo.list_items():
            kb = item.key_binding if isinstance(item.key_binding, dict) else {}
            normalized = str(kb.get("normalized") or "").strip().lower()
            if normalized:
                bindings.append(normalized)
        self.shortcut_listener.update_bindings(bindings)

    def _emit_shortcut_event(self, payload: dict):
        with self._shortcut_stream_changed:
            next_payload = dict(payload or {})
            next_payload["ts"] = time.time()
            self._shortcut_stream_payload = next_payload
            self._shortcut_stream_version += 1
            self._shortcut_stream_changed.notify_all()

    def _cleanup_shortcut_pending_events(self, now_ts=None):
        if now_ts is None:
            now_ts = time.time()
        expires = now_ts - 120.0
        stale_ids = [
            event_id
            for event_id, item in self._shortcut_pending_events.items()
            if float(item.get("created_at", 0.0)) < expires
        ]
        for event_id in stale_ids:
            self._shortcut_pending_events.pop(event_id, None)

    def _build_shortcut_slot_mapping(self, source_slots, target_slots):
        src = [self._normalize_robot_slot(s, "") for s in (source_slots or [])]
        src = [s for s in src if s]
        tgt = [self._normalize_robot_slot(s, "") for s in (target_slots or [])]
        tgt = [t for t in tgt if t]
        src = list(dict.fromkeys(src))
        tgt = list(dict.fromkeys(tgt))
        if not src or not tgt:
            return {}, None
        if len(src) != len(tgt):
            return {}, (
                f"Slot count mismatch: script uses {len(src)} slot(s), "
                f"but {len(tgt)} target slot(s) selected"
            )
        slot_map = {}
        for idx, src_slot in enumerate(src):
            slot_map[src_slot] = tgt[idx]
        return slot_map, None

    def _build_shortcut_fanout_execution_code(
        self, execution_code: str, source_slot: str, target_slots
    ):
        source = self._normalize_robot_slot(source_slot, "")
        targets = [
            self._normalize_robot_slot(s, "")
            for s in (target_slots or [])
            if str(s or "").strip()
        ]
        targets = list(dict.fromkeys([s for s in targets if s]))
        if not source or not targets:
            return str(execution_code or "")

        base_code = str(execution_code or "")
        blocks = []
        funcs = []
        for idx, dst in enumerate(targets):
            remapped = self._remap_slots_in_execution_code(base_code, {source: dst})
            fn_name = f"_magos_shortcut_branch_{idx}"
            lines = remapped.splitlines() or [""]
            body = "\n".join(f"    {line}" if line.strip() else "    pass" for line in lines)
            blocks.append(f"def {fn_name}():\n{body}")
            funcs.append(fn_name)

        funcs_expr = ", ".join(funcs)
        return (
            "\n".join(blocks)
            + "\n"
            + f"magos_parallel_wait_all([{funcs_expr}])\n"
        )

    def _parse_actions_from_code(self, execution_code: str):
        lines = execution_code.splitlines()
        actions = []
        for line in lines:
            raw_line = str(line or "").strip()
            if not raw_line:
                continue
            if raw_line.startswith("#"):
                continue

            action_type = "python"
            label = raw_line

            m = re.search(r'magos\.animations_start\(["\'](.+?)["\']\)', raw_line)
            if m:
                action_type = "motion"
                label = f"动作组: {m.group(1)}"
            else:
                m = re.search(r'magos\.play_audio\(["\'](.+?)["\']\)', raw_line)
                if m:
                    action_type = "audio"
                    label = f"语音: {m.group(1)}"
                else:
                    m = re.search(
                        r'magos\.play_background_audio\(["\'](.+?)["\']\)', raw_line
                    )
                    if m:
                        action_type = "music"
                        label = f"背景音乐: {m.group(1)}"
                    elif "magos.stop_background_audio(" in raw_line:
                        action_type = "music"
                        label = "停止背景音乐"
                    else:
                        m = re.search(r"magos\.change_emoji\((.+?)\)", raw_line)
                        if m:
                            action_type = "emoji"
                            label = f"表情: {m.group(1)}"
                        else:
                            m = re.search(r"magos\.magos_time\((.+?)\)", raw_line)
                            if m:
                                action_type = "wait"
                                label = f"暂停: {m.group(1)}s"
                            else:
                                m = re.search(
                                    r'shortcut_action_start\(["\'](.+?)["\']\)',
                                    raw_line,
                                )
                                if m:
                                    action_type = "shortcut_ref"
                                    label = f"快捷键动作: {m.group(1)}"
            actions.append({"type": action_type, "label": label, "raw": raw_line})
            if len(actions) >= 200:
                break
        return actions

    def _serialize_shortcut_action(self, item, include_code=False):
        data = item.to_dict() if hasattr(item, "to_dict") else dict(item or {})
        if not include_code:
            data.pop("execution_code", None)
        return data

    def _on_shortcut_binding_trigger(self, normalized_binding: str):
        if not getattr(self, "shortcut_repo", None):
            return None
        normalized = str(normalized_binding or "").strip().lower()
        shortcut = self.shortcut_repo.find_by_binding(normalized)
        if not shortcut:
            return None

        # 节流检查、busy 判断、事件创建、pending 注册与节流缓存写入必须在
        # 同一个临界区内完成：pynput 全局监听线程与 Flask 请求线程可能对
        # 同一次按键并发触发，若检查与写入分离（TOCTOU），双方都会通过节流
        # 检查并各自生成 event_id，导致前端出现两个确认弹窗、执行两次。
        # _emit_shortcut_event 内部会获取同一把非重入锁，只能在锁外调用。
        throttle_sec = 0.45
        now_mono = time.monotonic()
        with self._shortcut_stream_changed:
            last = (getattr(self, "_shortcut_binding_last_trigger", None) or {}).get(
                normalized
            )
            if last and (now_mono - float(last[0])) < throttle_sec:
                cached = last[1]
                if isinstance(cached, dict) and cached.get("event_id"):
                    return dict(cached)

            status = str(getattr(self.task_manager, "status_code", "") or "").lower()
            if status in {"running", "paused"}:
                payload = {
                    "event_type": "rejected_busy",
                    "shortcut_id": shortcut.id,
                    "shortcut_name": shortcut.name,
                    "key_binding_display": shortcut.key_binding.get("display", ""),
                    "message": "Robot is busy",
                }
            else:
                event_id = uuid.uuid4().hex
                self._cleanup_shortcut_pending_events()
                self._shortcut_pending_events[event_id] = {
                    "event_id": event_id,
                    "shortcut_id": shortcut.id,
                    "created_at": time.time(),
                }
                payload = {
                    "event_type": "trigger",
                    "event_id": event_id,
                    "shortcut_id": shortcut.id,
                    "shortcut_name": shortcut.name,
                    "key_binding_display": shortcut.key_binding.get("display", ""),
                    "triggered_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                }
                self._shortcut_binding_last_trigger[normalized] = (
                    now_mono,
                    dict(payload),
                )

        self._emit_shortcut_event(payload)
        return payload

    def shortcut_actions_api(self):
        if not getattr(self, "shortcut_repo", None):
            return (
                jsonify(
                    {
                        "status": "failed",
                        "message": "Shortcut runtime is not available",
                        "listener": dict(getattr(self, "_shortcut_listener_status", {})),
                    }
                ),
                503,
            )
        if request.method == "GET":
            items = [
                self._serialize_shortcut_action(item, include_code=False)
                for item in self.shortcut_repo.list_items()
            ]
            return jsonify(
                {
                    "status": "success",
                    "items": items,
                    "listener": dict(self._shortcut_listener_status),
                }
            )

        data = request.get_json(silent=True) or {}
        name = str(data.get("name") or "").strip()
        key_binding = data.get("key_binding") or data.get("keyBinding") or {}
        execution_code = str(data.get("execution_code") or data.get("code") or "")
        actions = data.get("actions")

        if not isinstance(actions, list):
            actions = self._parse_actions_from_code(execution_code)

        try:
            item = self.shortcut_repo.create_item(
                name=name,
                key_binding=key_binding,
                actions=actions,
                execution_code=execution_code,
            )
            self._refresh_shortcut_listener_bindings()
            return jsonify(
                {
                    "status": "success",
                    "item": self._serialize_shortcut_action(item, include_code=False),
                }
            )
        except ValueError as e:
            msg = str(e)
            code = 409 if "already exists" in msg.lower() else 400
            return jsonify({"status": "failed", "message": msg}), code
        except Exception as e:
            return jsonify({"status": "failed", "message": str(e)}), 500

    def shortcut_action_delete_api(self, shortcut_id):
        if not getattr(self, "shortcut_repo", None):
            return jsonify({"status": "failed", "message": "Shortcut runtime is not available"}), 503
        deleted = self.shortcut_repo.delete_item(shortcut_id)
        if not deleted:
            return jsonify({"status": "failed", "message": "Shortcut action not found"}), 404
        self._refresh_shortcut_listener_bindings()
        return jsonify({"status": "success", "deleted": shortcut_id})

    def shortcut_actions_stream(self):
        wait_timeout_sec = 15

        def event_stream():
            last_version = -1
            while True:
                with self._shortcut_stream_changed:
                    if self._shortcut_stream_version == last_version:
                        self._shortcut_stream_changed.wait(timeout=wait_timeout_sec)
                    payload = dict(self._shortcut_stream_payload or {})
                    version = int(self._shortcut_stream_version)

                if version == last_version:
                    yield ": keep-alive\n\n"
                    continue

                last_version = version
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

        return Response(
            event_stream(),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    def shortcut_actions_confirm(self):
        if not getattr(self, "shortcut_repo", None):
            return jsonify({"status": "failed", "message": "Shortcut runtime is not available"}), 503
        data = request.get_json(silent=True) or {}
        event_id = str(data.get("event_id") or "").strip()
        confirm = bool(data.get("confirm"))
        raw_slots = data.get("target_slots") or data.get("slots") or []
        if not event_id:
            return jsonify({"status": "failed", "message": "event_id is required"}), 400

        with self._shortcut_stream_changed:
            self._cleanup_shortcut_pending_events()
            pending = self._shortcut_pending_events.get(event_id)

        if not pending:
            return jsonify({"status": "failed", "message": "Pending event not found"}), 404

        shortcut_id = str(pending.get("shortcut_id") or "")
        shortcut = self.shortcut_repo.get_item(shortcut_id)
        if not shortcut:
            return jsonify({"status": "failed", "message": "Shortcut action not found"}), 404

        if not confirm:
            with self._shortcut_stream_changed:
                self._shortcut_pending_events.pop(event_id, None)
            self._emit_shortcut_event(
                {
                    "event_type": "canceled",
                    "event_id": event_id,
                    "shortcut_id": shortcut.id,
                    "shortcut_name": shortcut.name,
                }
            )
            return jsonify({"status": "success", "message": "Canceled"})

        target_slots = []
        if isinstance(raw_slots, list):
            for item in raw_slots:
                s = self._normalize_robot_slot(item, "")
                if s and s not in target_slots:
                    target_slots.append(s)
        elif raw_slots:
            s = self._normalize_robot_slot(raw_slots, "")
            if s:
                target_slots.append(s)

        status = str(getattr(self.task_manager, "status_code", "") or "").lower()
        if status in {"running", "paused"}:
            self._emit_shortcut_event(
                {
                    "event_type": "rejected_busy",
                    "event_id": event_id,
                    "shortcut_id": shortcut.id,
                    "shortcut_name": shortcut.name,
                }
            )
            return jsonify({"status": "failed", "message": "Robot is busy"}), 409

        # 如果传了 target_slots，则要求至少有一个槽位，且对应机器人已连接
        if target_slots:
            if not getattr(self, "_magos_by_slot", None):
                return jsonify({"status": "failed", "message": "Robot not connected"}), 400
            invalid = []
            for slot in target_slots:
                mag = self._magos_by_slot.get(slot)
                worker = mag.BLE_worker if mag else None
                if not worker or not worker.is_connected():
                    invalid.append(slot)
            if invalid:
                return (
                    jsonify(
                        {
                            "status": "failed",
                            "message": f"Target slots not connected: {', '.join(invalid)}",
                            "failed_slots": invalid,
                        }
                    ),
                    400,
                )

        slot_remap = None
        execution_override_code = ""
        source_slots = self._extract_slots_from_execution_code(shortcut.execution_code)
        if target_slots and source_slots:
            if len(source_slots) == 1 and len(target_slots) > 1:
                execution_override_code = self._build_shortcut_fanout_execution_code(
                    shortcut.execution_code, source_slots[0], target_slots
                )
            else:
                slot_remap, map_error = self._build_shortcut_slot_mapping(
                    source_slots, target_slots
                )
                if map_error:
                    return (
                        jsonify(
                            {
                                "status": "failed",
                                "message": map_error,
                                "source_slots": source_slots,
                                "target_slots": target_slots,
                            }
                        ),
                        400,
                    )

        started = self._run_python_code_task(
            code=shortcut.execution_code,
            source=f"shortcut:{shortcut.id}",
            root_shortcut_id=shortcut.id,
            target_slots=target_slots or None,
            slot_remap=slot_remap,
            execution_override_code=execution_override_code,
        )
        if not started:
            return jsonify({"status": "failed", "message": "Failed to start shortcut task"}), 500

        with self._shortcut_stream_changed:
            self._shortcut_pending_events.pop(event_id, None)

        self._emit_shortcut_event(
            {
                "event_type": "executed",
                "event_id": event_id,
                "shortcut_id": shortcut.id,
                "shortcut_name": shortcut.name,
            }
        )
        return jsonify({"status": "success", "message": "Shortcut action started"})

    def shortcut_actions_trigger(self):
        if not getattr(self, "shortcut_repo", None):
            return jsonify({"status": "failed", "message": "Shortcut runtime is not available"}), 503

        data = request.get_json(silent=True) or {}
        raw_binding = (
            data.get("normalized")
            or data.get("binding")
            or data.get("key_binding")
            or data.get("keyBinding")
            or ""
        )
        try:
            normalized = normalize_key_binding(raw_binding).get("normalized", "")
        except Exception as e:
            return jsonify({"status": "failed", "message": str(e)}), 400

        payload = self._on_shortcut_binding_trigger(normalized)
        if not payload:
            return jsonify({"status": "failed", "message": "Shortcut action not found"}), 404
        return jsonify({"status": "success", "event": payload})
