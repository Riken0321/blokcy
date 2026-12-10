"""Track device-reported music catalogs and synchronization watchdogs."""

import threading
import time
import uuid


class MusicSync:
    """Track device-reported music catalogs and synchronization watchdogs."""

    def _init_music_sync_runtime(self):
        self._music_sync_lock = threading.Lock()
        self._music_sync_changed = threading.Condition(self._music_sync_lock)
        self._music_sync_version = 0
        self._music_sync_watchdog_by_slot = {}
        self._music_sync_timeout_sec = 10.0
        self._music_sync_state_by_slot = {}

    def _empty_music_sync_state(self, slot="A"):
        norm_slot = self._normalize_robot_slot(slot, "A")
        return {
            "sync_session_id": "",
            "sync_state": "idle",
            "slot": norm_slot,
            "message": "",
            "error": None,
            "updated_at": 0.0,
        }

    def _slot_sync_state_locked(self, slot="A"):
        norm_slot = self._normalize_robot_slot(slot, "A")
        state = self._music_sync_state_by_slot.get(norm_slot)
        if state is None:
            state = self._empty_music_sync_state(norm_slot)
            self._music_sync_state_by_slot[norm_slot] = state
        return state

    def _get_music_sync_snapshot(self, slot="A"):
        with self._music_sync_changed:
            snapshot = dict(self._slot_sync_state_locked(slot))
            snapshot["version"] = self._music_sync_version
            return snapshot

    def _emit_music_sync_state(
        self,
        sync_state=None,
        message=None,
        error=None,
        sync_session_id=None,
        slot=None,
        ensure_session=False,
    ):
        target_slot = self._normalize_robot_slot(slot or "A", "A")
        with self._music_sync_changed:
            state = self._slot_sync_state_locked(target_slot)
            changed = False
            target_state = None
            if sync_session_id is not None:
                next_id = str(sync_session_id or "")
                if next_id != state.get("sync_session_id"):
                    state["sync_session_id"] = next_id
                    changed = True
            elif ensure_session and not state.get("sync_session_id"):
                state["sync_session_id"] = uuid.uuid4().hex
                changed = True

            if sync_state is not None:
                next_state = str(sync_state or "idle").strip().lower() or "idle"
                target_state = next_state
                if next_state != state.get("sync_state"):
                    state["sync_state"] = next_state
                    changed = True

            if slot is not None:
                next_slot = self._normalize_robot_slot(slot, target_slot)
                if next_slot != state.get("slot"):
                    state["slot"] = next_slot
                    changed = True

            if message is not None:
                next_msg = str(message)
                if next_msg != state.get("message"):
                    state["message"] = next_msg
                    changed = True

            if error is not None:
                next_error = str(error) if error else None
                if next_error != state.get("error"):
                    state["error"] = next_error
                    changed = True
            elif sync_state is not None and str(sync_state).lower() != "error":
                if state.get("error") is not None:
                    state["error"] = None
                    changed = True

            if changed:
                state["updated_at"] = time.time()
                self._music_sync_version += 1
                self._music_sync_changed.notify_all()

            if target_state in {"done", "error", "idle"}:
                self._cancel_music_sync_watchdog_locked(target_slot)

            return dict(state)

    def _begin_music_sync_session(self, message="requesting device music sync", slot="A"):
        norm_slot = self._normalize_robot_slot(slot, "A")
        sync_session_id = uuid.uuid4().hex
        self._emit_music_sync_state(
            sync_state="syncing",
            message=str(message),
            error=None,
            sync_session_id=sync_session_id,
            slot=norm_slot,
            ensure_session=True,
        )
        with self._music_sync_changed:
            self._schedule_music_sync_watchdog_locked(sync_session_id, norm_slot)
        return sync_session_id

    def _cancel_music_sync_watchdog_locked(self, slot="A"):
        norm_slot = self._normalize_robot_slot(slot, "A")
        timer = self._music_sync_watchdog_by_slot.get(norm_slot)
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass
            self._music_sync_watchdog_by_slot[norm_slot] = None

    def _schedule_music_sync_watchdog_locked(self, sync_session_id: str, slot="A"):
        norm_slot = self._normalize_robot_slot(slot, "A")
        self._cancel_music_sync_watchdog_locked(norm_slot)
        session_id = str(sync_session_id or "")
        if not session_id:
            return
        timeout_sec = max(3.0, float(getattr(self, "_music_sync_timeout_sec", 10.0)))
        timer = threading.Timer(
            timeout_sec,
            lambda: self._music_sync_watchdog_fire(session_id, norm_slot),
        )
        timer.daemon = True
        self._music_sync_watchdog_by_slot[norm_slot] = timer
        timer.start()

    def _music_sync_watchdog_fire(self, sync_session_id: str, slot="A"):
        norm_slot = self._normalize_robot_slot(slot, "A")
        with self._music_sync_changed:
            state = self._slot_sync_state_locked(norm_slot)
            current_session_id = str(state.get("sync_session_id") or "")
            current_state = str(state.get("sync_state") or "idle").lower()
            if current_state != "syncing" or current_session_id != str(sync_session_id or ""):
                return
        self._emit_music_sync_state(
            sync_state="error",
            message="device music sync timeout",
            error="music sync timeout",
            sync_session_id=sync_session_id,
            slot=norm_slot,
            ensure_session=True,
        )

    def _refresh_music_sync_watchdog(self, slot="A"):
        norm_slot = self._normalize_robot_slot(slot, "A")
        with self._music_sync_changed:
            state = self._slot_sync_state_locked(norm_slot)
            sync_session_id = str(state.get("sync_session_id") or "")
            sync_state = str(state.get("sync_state") or "idle").lower()
            if sync_session_id and sync_state == "syncing":
                self._schedule_music_sync_watchdog_locked(sync_session_id, norm_slot)

    def _on_ble_music_update(self, slot_id, payload):
        resolved_slot = self._normalize_robot_slot(slot_id, "A")
        event_name = ""
        if isinstance(payload, dict):
            event_name = str(payload.get("event") or "").strip().lower()
            payload_slot = str(payload.get("slot") or "").strip().upper()
            if payload_slot:
                resolved_slot = self._normalize_robot_slot(payload_slot, resolved_slot)
        elif isinstance(payload, list):
            event_name = "music_sync_progress"
        else:
            event_name = "music_sync_progress"

        if event_name in {"music_sync_start"}:
            self._emit_music_sync_state(
                sync_state="syncing",
                message="device music sync started",
                error=None,
                slot=resolved_slot,
                ensure_session=True,
            )
            self._refresh_music_sync_watchdog(resolved_slot)
            return

        if event_name in {"music_sync_progress"}:
            count = 0
            if isinstance(payload, dict):
                try:
                    count = int(payload.get("count") or 0)
                except Exception:
                    count = 0
            self._emit_music_sync_state(
                sync_state="syncing",
                message=f"syncing songs: {max(0, count)}",
                error=None,
                slot=resolved_slot,
                ensure_session=True,
            )
            self._refresh_music_sync_watchdog(resolved_slot)
            return

        if event_name in {"music_sync_done"}:
            count = 0
            if isinstance(payload, dict):
                try:
                    count = int(payload.get("count") or 0)
                except Exception:
                    count = 0
            manifest_count = 0
            manifest_path = self._music_data_json_path()
            try:
                manifest = self._load_music_manifest()
                manifest_count = len(self._get_music_list_for_slot(manifest, resolved_slot))
            except Exception as manifest_exc:
                print(f"[Music] Manifest read failed after sync done: {manifest_exc}")
            print(
                f"[Music] Sync done slot={resolved_slot} event_count={max(0, count)} "
                f"manifest_count={max(0, manifest_count)} path={manifest_path}"
            )
            self._emit_music_sync_state(
                sync_state="done",
                message=f"device music sync done: {max(0, count)} songs",
                error=None,
                slot=resolved_slot,
                ensure_session=True,
            )
            return

        if event_name in {"music_sync_error"}:
            error_text = ""
            if isinstance(payload, dict):
                error_text = str(payload.get("error") or "")
            self._emit_music_sync_state(
                sync_state="error",
                message="device music sync failed",
                error=error_text or "music sync error",
                slot=resolved_slot,
                ensure_session=True,
            )
            return

        self._emit_music_sync_state(
            sync_state="syncing",
            message="device music sync updating",
            error=None,
            slot=resolved_slot,
            ensure_session=True,
        )
        self._refresh_music_sync_watchdog(resolved_slot)
