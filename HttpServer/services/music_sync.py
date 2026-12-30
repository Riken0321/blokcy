"""Track device-reported music catalogs and synchronization watchdogs."""

import threading
import time
import uuid


def _song_count(payload: dict) -> int:
    try:
        return max(0, int(payload.get("count") or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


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
            updates = {}
            if sync_session_id is not None:
                updates["sync_session_id"] = str(sync_session_id or "")
            elif ensure_session and not state.get("sync_session_id"):
                updates["sync_session_id"] = uuid.uuid4().hex

            if sync_state is not None:
                updates["sync_state"] = str(sync_state or "idle").strip().lower() or "idle"
            if slot is not None:
                updates["slot"] = self._normalize_robot_slot(slot, target_slot)
            if message is not None:
                updates["message"] = str(message)
            if error is not None:
                updates["error"] = str(error) if error else None
            elif sync_state is not None and str(sync_state).lower() != "error":
                updates["error"] = None

            # Duplicate notifications do not advance the version seen by clients.
            if any(state.get(key) != value for key, value in updates.items()):
                state.update(updates)
                state["updated_at"] = time.time()
                self._music_sync_version += 1
                self._music_sync_changed.notify_all()

            if updates.get("sync_state") in {"done", "error", "idle"}:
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

    def _log_music_sync_result(self, slot: str, count: int):
        path = self._music_data_json_path()
        manifest_count = 0
        try:
            manifest = self._load_music_manifest()
            manifest_count = len(self._get_music_list_for_slot(manifest, slot))
        except Exception as exc:
            print(f"[Music] Manifest read failed after sync done: {exc}")
        print(
            f"[Music] Sync done slot={slot} event_count={count} "
            f"manifest_count={manifest_count} path={path}"
        )

    def _on_ble_music_update(self, slot_id, payload):
        slot = self._normalize_robot_slot(slot_id, "A")
        if isinstance(payload, dict):
            event = str(payload.get("event") or "").strip().lower()
            reported_slot = str(payload.get("slot") or "").strip().upper()
            if reported_slot:
                slot = self._normalize_robot_slot(reported_slot, slot)
        else:
            # Older workers sent the music list instead of an event object.
            event = "music_sync_progress"
            payload = {}

        state = "syncing"
        error = None
        if event == "music_sync_start":
            message = "device music sync started"
        elif event == "music_sync_progress":
            message = f"syncing songs: {_song_count(payload)}"
        elif event == "music_sync_done":
            count = _song_count(payload)
            self._log_music_sync_result(slot, count)
            state = "done"
            message = f"device music sync done: {count} songs"
        elif event == "music_sync_error":
            state = "error"
            message = "device music sync failed"
            error = str(payload.get("error") or "") or "music sync error"
        else:
            message = "device music sync updating"

        self._emit_music_sync_state(
            sync_state=state, message=message, error=error, slot=slot, ensure_session=True,
        )
        if state == "syncing":
            self._refresh_music_sync_watchdog(slot)
