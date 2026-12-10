"""Music uploads, deletion and transfer progress over HTTP."""

import json
import os
import time

from flask import Response, jsonify, request
from werkzeug.utils import secure_filename

from HttpServer.mylib import MusicTransferManager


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

    def upload_music(self):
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

        new_music_entry = {
            "name": music_name,
            "url": f"./static/{unique_filename}",
        }

        try:
            transfer_id = ""
            stage = "queued"
            device_message = "queued"
            music_version = self._music_version()
            remote_name = f"{music_name}.mp3"

            ble_controller = self._ble_handles.get(slot) or self.BLE_Handle
            transfer_id = self.music_transfer_manager.start_transfer(
                file_path=save_path,
                remote_name=remote_name,
                ble_controller=ble_controller,
                loop=self.loop,
                postprocess_callback=self._music_upload_postprocess_callback,
                postprocess_context={
                    "slot": slot,
                    "music_name": new_music_entry["name"],
                    "music_url": new_music_entry["url"],
                    "save_path": save_path,
                },
            )
            transfer_status = self.music_transfer_manager.get_status(transfer_id)
            if transfer_status:
                stage = str(transfer_status.get("transfer_status") or "queued")
                device_message = str(transfer_status.get("device_message") or "queued")
                try:
                    status_version = int(transfer_status.get("music_version") or 0)
                    if status_version > 0:
                        music_version = status_version
                except Exception:
                    pass

            return jsonify(
                {
                    "code": 200,
                    "msg": "Upload accepted",
                    "slot": slot,
                    "name": new_music_entry["name"],
                    "url": new_music_entry["url"],
                    "mode": "pending",
                    "data": new_music_entry,
                    "transfer_id": transfer_id,
                    "stage": stage,
                    "device_message": device_message,
                    "music_version": music_version,
                }
            )
        except Exception as e:
            self._remove_music_file_by_path(save_path)
            return jsonify({"code": 500, "msg": f"Upload start failed: {str(e)}"}), 500

    def delete_music(self):
        try:
            data = request.get_json(silent=True) or {}
            slot = self._music_slot_from_request(payload=data, default="A")
            mag = self._magos_by_slot.get(slot) or self.magos

            raw_names = []
            if isinstance(data.get("name"), str):
                raw_names.append(data.get("name"))
            if isinstance(data.get("names"), list):
                raw_names.extend([item for item in data.get("names") if isinstance(item, str)])

            target_name_keys = {
                self._normalize_music_name(name).lower()
                for name in raw_names
                if self._normalize_music_name(name)
            }

            target_urls = set()
            if isinstance(data.get("url"), str) and data.get("url").strip():
                target_urls.add(data.get("url").strip())
            if isinstance(data.get("files_to_delete"), list):
                target_urls.update(
                    str(item).strip()
                    for item in data.get("files_to_delete")
                    if str(item).strip()
                )

            if not target_name_keys and not target_urls:
                return jsonify({"code": 400, "msg": "参数错误: 缺少 name/names/url/files_to_delete"}), 400

            target_basenames = {secure_filename(os.path.basename(url)) for url in target_urls if url}

            manifest = self._load_music_manifest()
            music_list = self._get_music_list_for_slot(manifest, slot)

            kept = []
            matched_items = []
            for item in music_list:
                if not isinstance(item, dict):
                    continue
                item_name = str(item.get("name") or "")
                item_url = str(item.get("url") or "").strip()
                item_key = self._normalize_music_name(item_name).lower()
                item_base = secure_filename(os.path.basename(item_url))

                matched = False
                if item_key and item_key in target_name_keys:
                    matched = True
                elif item_url and item_url in target_urls:
                    matched = True
                elif item_base and item_base in target_basenames:
                    matched = True

                if matched:
                    matched_items.append(item)
                else:
                    kept.append(item)

            if not matched_items:
                return jsonify({"code": 404, "msg": "未找到要删除的歌曲"}), 404

            device_delete_names = []
            seen_device_keys = set()
            for item in matched_items:
                item_name = self._normalize_music_name(item.get("name", ""))
                if not item_name:
                    item_url = str(item.get("url") or "")
                    item_name = self._normalize_music_name(os.path.basename(item_url))
                name_key = item_name.lower()
                if not item_name or not name_key or name_key in seen_device_keys:
                    continue
                seen_device_keys.add(name_key)
                device_delete_names.append(item_name)

            if not device_delete_names:
                return jsonify({"code": 400, "msg": "删除失败: 缺少有效歌曲名"}), 400

            device_deleted = []
            device_dispatch_errors = []

            for music_name in device_delete_names:
                try:
                    # "发送即成功"策略：仅下发删除命令，不阻塞等待设备ACK。
                    mag.delete_background_audio(music_name, wait_ack=False)
                    device_deleted.append(music_name)
                except Exception as device_exc:
                    device_dispatch_errors.append(
                        {"name": music_name, "error": str(device_exc)}
                    )
                    print(
                        f"[Music] Device delete dispatch failed for {music_name}: {device_exc}"
                    )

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
                    "failed_device_names": [str(item.get("name") or "") for item in device_dispatch_errors],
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
        if value in {"queued", "waiting"}:
            return "queued"
        if value in {"uploading_local"}:
            return "uploading_local"
        return "queued"

    def _music_upload_payload_from_status(self, status):
        stage = self._normalize_music_upload_stage(status.get("transfer_status"))

        try:
            device_progress = float(status.get("progress", 0.0))
        except (TypeError, ValueError):
            device_progress = 0.0
        device_progress = max(0.0, min(100.0, device_progress))

        local_progress = 100.0
        if stage == "uploading_local":
            try:
                local_progress = float(status.get("local_progress", 0.0))
            except (TypeError, ValueError):
                local_progress = 0.0
            local_progress = max(0.0, min(100.0, local_progress))

        if stage == "done":
            local_progress = 100.0
            device_progress = 100.0

        overall_progress = (local_progress * 0.3) + (device_progress * 0.7)
        overall_progress = max(0.0, min(100.0, overall_progress))
        if stage == "done":
            overall_progress = 100.0

        try:
            music_version = int(status.get("music_version") or 0)
        except Exception:
            music_version = 0

        return {
            "transfer_id": str(status.get("transfer_id") or ""),
            "stage": stage,
            "local_progress": round(local_progress, 1),
            "device_progress": round(device_progress, 1),
            "overall_progress": round(overall_progress, 1),
            "message": str(status.get("device_message") or stage),
            "error": str(status.get("error") or ""),
            "music_version": music_version,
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
