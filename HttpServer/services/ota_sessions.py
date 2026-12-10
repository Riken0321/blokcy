"""Coordinate firmware updates and keep one consistent progress snapshot."""

import os
import threading
import time
import uuid
from functools import partial


class OtaStartError(RuntimeError):
    def __init__(self, reason, message, session_id=None):
        super().__init__(message)
        self.reason = reason
        self.session_id = session_id


def _normalize_status(status, progress):
    status = str(status or "").strip().lower()
    if status in {"done", "success"}:
        return "done"
    if status in {"error", "failed"}:
        return "error"
    if status in {"transferring", "uploading"}:
        return "transferring"
    if status == "downloading":
        return "downloading"
    if status == "running":
        try:
            progress = float(progress)
        except (TypeError, ValueError):
            progress = 0.0
        if progress >= 40:
            return "transferring"
        if progress > 0:
            return "downloading"
    return "starting"


class OtaSessions:
    def __init__(self, driver, robots_by_slot, server_dir):
        self._driver = driver
        self._robots_by_slot = robots_by_slot
        self._fallback_dir = os.path.join(server_dir, "uploads", "ota")
        self._changed = threading.Condition(threading.Lock())
        self._driver_lock = threading.Lock()
        self._version = 0
        self._state = {
            "session_id": "",
            "progress": 0.0,
            "status": "idle",
            "message": "",
            "error": None,
            "slot": "A",
            "started_at": 0.0,
        }

    def _connected_worker(self, slot):
        robot = self._robots_by_slot.get(slot)
        worker = robot.BLE_worker if robot else None
        return worker if worker and worker.is_connected() else None

    def _begin(self, slot, status):
        if not self._connected_worker(slot):
            raise OtaStartError("disconnected", "BLE not connected")
        with self._changed:
            if self._state["status"] in {"starting", "downloading", "transferring"}:
                raise OtaStartError("busy", "OTA already running")
            session_id = uuid.uuid4().hex
            self._state = {
                "session_id": session_id,
                "progress": 0.0,
                "status": status,
                "message": "Initializing OTA",
                "error": None,
                "slot": slot,
                "started_at": time.time(),
            }
            self._version += 1
            self._changed.notify_all()
        return session_id

    def _update(self, session_id, *, progress=None, status=None, message=None, error=None):
        with self._changed:
            if session_id != self._state["session_id"]:
                return
            state = self._state
            updated = {}
            if progress is not None:
                try:
                    progress_value = float(progress)
                except (TypeError, ValueError):
                    progress_value = state["progress"]
                updated["progress"] = max(0.0, min(100.0, progress_value))
            if status is not None:
                normalized = _normalize_status(status, updated.get("progress", state["progress"]))
                if normalized == "done" and progress is None:
                    updated["progress"] = 100.0
                updated["status"] = normalized
            if message is not None:
                updated["message"] = str(message)
            if error is not None:
                updated["error"] = str(error) if error else None
            elif status is not None and updated["status"] != "error":
                updated["error"] = None

            completed = status is not None and updated["status"] == "done" and progress is None
            if completed or any(state[key] != value for key, value in updated.items()):
                state.update(updated)
                self._version += 1
                self._changed.notify_all()

    def snapshot(self):
        with self._changed:
            return dict(self._state)

    def progress_events(self, requested_session_id, heartbeat_seconds=15):
        """Yield progress snapshots and None when the stream needs a heartbeat."""
        last_version = -1
        while True:
            with self._changed:
                if self._version == last_version:
                    self._changed.wait(timeout=heartbeat_seconds)
                version = self._version
                payload = dict(self._state)

            if version == last_version:
                yield None
                continue
            last_version = version
            if requested_session_id and payload["session_id"] != requested_session_id:
                continue
            payload.pop("started_at")
            yield payload

    def start_cloud(self, slot: str, force_update: bool) -> str:
        session_id = self._begin(slot, "downloading")
        self._start_transfer(self._run_cloud_update, session_id, slot, force_update)
        return session_id

    def start_local(self, slot: str, filename: str, save_upload) -> str:
        session_id = self._begin(slot, "starting")
        directory = getattr(self._driver, "ota_dir", "") or self._fallback_dir
        os.makedirs(directory, exist_ok=True)
        name = f"local_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}_{filename}"
        path = os.path.join(directory, name)
        try:
            save_upload(path)
        except Exception as exc:
            message = f"Save file failed: {exc}"
            self._update(session_id, status="error", message=message, error=str(exc))
            raise OtaStartError("save_failed", message, session_id) from exc

        self._start_transfer(self._run_local_update, session_id, slot, path)
        return session_id

    def _start_transfer(self, transfer, *args):
        def run():
            # A finished status may arrive before the driver cleans up its files.
            with self._driver_lock:
                transfer(*args)

        threading.Thread(target=run, daemon=True).start()

    def _report_transfer(self, session_id, progress, message, status, *, local=False):
        status = _normalize_status(status, progress)
        if local and status in {"starting", "downloading"}:
            status = "transferring"
        self._update(
            session_id,
            progress=progress,
            status=status,
            message=message,
            error=str(message) if status == "error" else None,
        )

    def _run_cloud_update(self, session_id, slot, force_update):
        self._update(session_id, progress=0, status="downloading", message="Initializing OTA")
        try:
            worker = self._connected_worker(slot)
            if not worker:
                raise RuntimeError(f"Slot {slot} BLE not connected")
            self._driver.ble_worker = worker
            self._driver.start_cloud_update(
                partial(self._report_transfer, session_id), force_update=force_update,
            )
        except Exception as exc:
            self._update(session_id, status="error", message=f"OTA failed: {exc}", error=str(exc))

    def _run_local_update(self, session_id, slot, firmware_path):
        try:
            self._update(session_id, progress=0, status="starting", message="Initializing OTA")
            worker = self._connected_worker(slot)
            if not worker:
                raise RuntimeError(f"Slot {slot} BLE not connected")
            self._driver.ble_worker = worker
            self._driver.firmware_bin_path = firmware_path
            self._update(session_id, progress=40, status="transferring", message="Transferring firmware")
            self._driver._flash_firmware(partial(self._report_transfer, session_id, local=True))
            self._update(session_id, progress=100, status="done", message="OTA complete")
        except Exception as exc:
            self._update(session_id, status="error", message=f"OTA failed: {exc}", error=str(exc))
        finally:
            try:
                self._driver._cleanup()
            except Exception:
                pass
