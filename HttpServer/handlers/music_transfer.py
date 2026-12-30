"""Music uploads, deletion and transfer progress over HTTP."""

import json
import os
import time

from flask import Response, jsonify, request
from werkzeug.utils import secure_filename

from HttpServer.mylib import MusicTransferManager


def _dispatch_music_deletes(robot, names):
    """Deletion is fire-and-forget. Record write errors without waiting for an ACK."""
    sent, errors = [], []
    for name in names:
        try:
            robot.delete_background_audio(name, wait_ack=False)
            sent.append(name)
        except Exception as exc:
            errors.append({"name": name, "error": str(exc)})
            print(f"[Music] Device delete dispatch failed for {name}: {exc}")
    return sent, errors


def _progress_percent(value) -> float:
    try:
        return max(0.0, min(100.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def _transfer_version(status) -> int:
    try:
        return int(status.get("music_version") or 0)
    except Exception:
        return 0


class MusicTransferHandlers:
    """Music uploads, deletion and transfer progress over HTTP."""

    MAX_MUSIC_UPLOAD_BYTES = 10 * 1024 * 1024
    MAX_MUSIC_UPLOAD_FORM_OVERHEAD_BYTES = 512 * 1024

    def _resolve_uploaded_file_size(self, file_storage):
        try:
            stream = getattr(file_storage, "stream", None)
            if stream is None:
                return None
            current_pos = stream.tell()
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(current_pos, os.SEEK_SET)
            return int(size)
        except Exception:
            try:
                size = int(getattr(file_storage, "content_length", 0) or 0)
                if size > 0:
                    return size
            except Exception:
                pass
        return None

    def _validate_music_upload(self):
        max_bytes = int(self.MAX_MUSIC_UPLOAD_BYTES)
        content_length = request.content_length
        if (
            isinstance(content_length, int)
            and content_length > max_bytes + int(self.MAX_MUSIC_UPLOAD_FORM_OVERHEAD_BYTES)
        ):
            return jsonify({"code": 413, "msg": "MP3 file must be <= 10MB"}), 413

        if "file" not in request.files:
            return jsonify({"code": 400, "msg": "No file found"}), 400

        file = request.files["file"]
        if file.filename == "":
            return jsonify({"code": 400, "msg": "Filename is empty"}), 400
        filename = str(file.filename or "").strip()
        if not filename.lower().endswith(".mp3"):
            return jsonify({"code": 400, "msg": "Only MP3 format is supported"}), 400

        file_size = self._resolve_uploaded_file_size(file)
        if file_size is not None and int(file_size) > max_bytes:
            return jsonify({"code": 413, "msg": "MP3 file must be <= 10MB"}), 413

        return None

    def upload_music(self):
        error = self._validate_music_upload()
        if error is not None:
            return error

        file = request.files["file"]
        slot = self._music_slot_from_request(default="A")
        requested_name = request.form.get("name", "")
        fallback_name = os.path.splitext(os.path.basename(file.filename))[0]
        music_name = (
            self._normalize_music_name(requested_name)
            or self._normalize_music_name(fallback_name)
            or "unnamed_music"
        )

        filename = secure_filename(file.filename)
        unique_filename = f"{int(time.time())}_{filename}"
        music_folder = self._music_static_dir()
        save_path = os.path.join(music_folder, unique_filename)
        os.makedirs(music_folder, exist_ok=True)
        file.save(save_path)

        entry = {"name": music_name, "url": f"./static/{unique_filename}"}
        try:
            return jsonify(self._queue_music_upload(slot, entry, save_path))
        except Exception as exc:
            self._remove_music_file_by_path(save_path)
            return jsonify(code=500, msg=f"Upload start failed: {exc}"), 500

    def _queue_music_upload(self, slot: str, entry: dict, save_path: str) -> dict:
        version = self._music_version()
        transfer_id = self.music_transfer_manager.start_transfer(
            file_path=save_path,
            remote_name=f"{entry['name']}.mp3",
            ble_controller=self._ble_handles.get(slot) or self.BLE_Handle,
            loop=self.loop,
            postprocess_callback=self._music_upload_postprocess_callback,
            postprocess_context={
                "slot": slot,
                "music_name": entry["name"],
                "music_url": entry["url"],
                "save_path": save_path,
            },
        )
        status = self.music_transfer_manager.get_status(transfer_id) or {}
        status_version = _transfer_version(status)
        return {
            "code": 200,
            "msg": "Upload accepted",
            "slot": slot,
            **entry,
            "mode": "pending",
            "data": entry,
            "transfer_id": transfer_id,
            "stage": str(status.get("transfer_status") or "queued"),
            "device_message": str(status.get("device_message") or "queued"),
            "music_version": status_version if status_version > 0 else version,
        }

    def delete_music(self):
        try:
            data = request.get_json(silent=True) or {}
            slot = self._music_slot_from_request(payload=data, default="A")
            mag = self._magos_by_slot.get(slot) or self.magos

            names, urls = self._music_delete_targets(data)
            if not names and not urls:
                return jsonify(code=400, msg="参数错误: 缺少 name/names/url/files_to_delete"), 400

            manifest = self._load_music_manifest()
            music_list = self._get_music_list_for_slot(manifest, slot)
            kept, matched_items = self._partition_music_for_delete(music_list, names, urls)
            if not matched_items:
                return jsonify(code=404, msg="未找到要删除的歌曲"), 404

            device_names = self._device_delete_names(matched_items)
            if not device_names:
                return jsonify(code=400, msg="删除失败: 缺少有效歌曲名"), 400

            # The local catalog is updated even if an individual BLE command failed.
            device_deleted, device_dispatch_errors = _dispatch_music_deletes(mag, device_names)
            manifest = self._set_music_list_for_slot(manifest, slot, kept)
            self._save_music_manifest(manifest)

            for item in matched_items:
                self._remove_music_file_by_url(item.get("url", ""))

            return jsonify(
                {
                    "code": 200,
                    "msg": "删除成功",
                    "slot": slot,
                    "removed_count": len(matched_items),
                    "removed_names": [str(item.get("name") or "") for item in matched_items],
                    "device_deleted": device_deleted,
                    "device_dispatch": "dispatch_error" if device_dispatch_errors else "sent",
                    "failed_device_names": [error["name"] for error in device_dispatch_errors],
                    "device_dispatch_errors": device_dispatch_errors,
                }
            )
        except Exception as e:
            print(f"删除接口异常: {e}")
            return jsonify({"code": 500, "msg": str(e)}), 500

    def _init_music_upload_runtime(self):
        self.music_transfer_manager = MusicTransferManager.MusicTransferManager()

    def _music_upload_postprocess_callback(self, transfer_id, stage, status, context):
        status = status if isinstance(status, dict) else {}
        context = context if isinstance(context, dict) else {}
        slot = self._normalize_robot_slot(context.get("slot"), "A")
        music_name = self._normalize_music_name(context.get("music_name"))
        music_url = str(context.get("music_url") or "").strip()
        save_path = str(context.get("save_path") or "").strip()

        if str(stage or "").lower() != "done":
            if save_path:
                self._remove_music_file_by_path(save_path)
            return {"ok": True, "message": "Music transfer failed", "error": str(status.get("error") or "")}

        if not music_name or not music_url:
            if save_path:
                self._remove_music_file_by_path(save_path)
            return {"ok": False, "message": "Music transfer post-process failed", "error": "Missing music name/url"}

        try:
            manifest = self._load_music_manifest()
            music_list = self._get_music_list_for_slot(manifest, slot)

            new_music_entry = {"name": music_name, "url": music_url}
            existing_idx = self._find_music_index_by_name(music_list, music_name)
            mode = "append"
            if existing_idx >= 0:
                old_entry = music_list[existing_idx] if existing_idx < len(music_list) else {}
                old_url = str((old_entry or {}).get("url") or "")
                music_list[existing_idx] = new_music_entry
                mode = "replace"
                if old_url and old_url != music_url:
                    self._remove_music_file_by_url(old_url)
            else:
                music_list.append(new_music_entry)

            manifest = self._set_music_list_for_slot(manifest, slot, music_list)
            self._save_music_manifest(manifest)
            music_version = self._music_version()
            return {
                "ok": True,
                "message": f"Music transfer completed ({mode})",
                "music_version": music_version,
            }
        except Exception as e:
            if save_path:
                self._remove_music_file_by_path(save_path)
            return {
                "ok": False,
                "message": "Music transfer post-process failed",
                "error": str(e),
            }

    def _normalize_music_upload_stage(self, stage):
        value = str(stage or "").strip().lower()
        if value in {"done", "success"}:
            return "done"
        if value in {"error", "failed"}:
            return "error"
        if value in {"transferring", "uploading"}:
            return "transferring"
        if value == "uploading_local":
            return value
        return "queued"

    def _music_upload_payload_from_status(self, status):
        stage = self._normalize_music_upload_stage(status.get("transfer_status"))

        device_progress = _progress_percent(status.get("progress", 0.0))
        local_progress = 100.0
        if stage == "uploading_local":
            local_progress = _progress_percent(status.get("local_progress", 0.0))
        elif stage == "done":
            device_progress = 100.0
        overall_progress = local_progress * 0.3 + device_progress * 0.7

        return {
            "transfer_id": str(status.get("transfer_id") or ""),
            "stage": stage,
            "local_progress": round(local_progress, 1),
            "device_progress": round(device_progress, 1),
            "overall_progress": round(overall_progress, 1),
            "message": str(status.get("device_message") or stage),
            "error": str(status.get("error") or ""),
            "music_version": _transfer_version(status),
        }

    def music_upload_status(self, transfer_id):
        transfer_id = str(transfer_id or "").strip()
        if not transfer_id:
            return jsonify({"code": 400, "msg": "transfer_id is required"}), 400

        status = self.music_transfer_manager.get_status(transfer_id)
        if not status:
            return jsonify({"code": 404, "msg": "transfer not found"}), 404

        return jsonify({"code": 200, **self._music_upload_payload_from_status(status)})

    def music_upload_stream(self):
        transfer_id = str(request.args.get("transfer_id") or "").strip()
        if not transfer_id:
            return jsonify({"code": 400, "msg": "transfer_id is required"}), 400

        wait_timeout_sec = 15.0

        def event_stream():
            last_payload = None
            while True:
                status = self.music_transfer_manager.get_status(transfer_id)
                if not status:
                    not_found_payload = {
                        "transfer_id": transfer_id,
                        "stage": "error",
                        "local_progress": 0.0,
                        "device_progress": 0.0,
                        "overall_progress": 0.0,
                        "message": "transfer not found",
                        "error": "transfer not found",
                    }
                    if last_payload != not_found_payload:
                        yield f"data: {json.dumps(not_found_payload, ensure_ascii=False)}\n\n"
                    break

                payload = self._music_upload_payload_from_status(status)
                if payload != last_payload:
                    last_payload = payload
                    yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

                if payload.get("stage") in {"done", "error"}:
                    break

                updated = self.music_transfer_manager.wait_for_update(timeout=wait_timeout_sec)
                if not updated:
                    yield ": keep-alive\n\n"

        return Response(
            event_stream(),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )
