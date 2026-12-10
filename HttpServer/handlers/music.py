"""Music, piano and voice playback, media controls and catalog queries."""

import re

from flask import jsonify, request

from HttpServer.handlers.music_transfer import MusicTransferHandlers
from HttpServer.mylib import ble_notes
from HttpServer.services import piano
from HttpServer.services.music_manifest import MusicManifest
from HttpServer.services.music_sync import MusicSync


class MusicHandlers(MusicManifest, MusicSync, MusicTransferHandlers):
    """Resolve the requested slots and return results from the audio services."""

    def _music_slot_from_request(self, payload=None, default="A"):
        body = payload if isinstance(payload, dict) else {}
        raw_slot = (
            body.get("slot")
            or request.args.get("slot")
            or request.form.get("slot")
        )
        return self._normalize_robot_slot(raw_slot, default)

    def get_music_data(self):
        slot = self._music_slot_from_request(default="A")
        payload = self._load_music_manifest()
        sync_snapshot = self._get_music_sync_snapshot(slot)
        sync_state = str(sync_snapshot.get("sync_state") or "idle")
        sync_session_id = str(sync_snapshot.get("sync_session_id") or "")
        music_items = self._get_music_list_for_slot(payload, slot)
        response = jsonify(
            {
                "code": 200,
                "slot": slot,
                "music": music_items,
                "music_version": self._music_version(),
                "sync_state": sync_state,
                "sync_session_id": sync_session_id,
            }
        )
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response

    def set_voice_id(self):
        try:
            data = request.get_json(silent=True) or {}
            voice_id = str(data.get("voice_id") or data.get("voiceId") or "").strip()
            if not voice_id:
                return jsonify({"status": "failed", "message": "Missing 'voice_id' parameter"}), 400
            if len(voice_id.encode("utf-8")) > 64:
                return jsonify({"status": "failed", "message": "voice_id too long (max 64 bytes)"}), 400
            if not re.fullmatch(r"\d{19}", voice_id):
                return (
                    jsonify(
                        {
                            "status": "failed",
                            "message": "Invalid voice_id (19 digits required)",
                        }
                    ),
                    400,
                )
            raw_slot = data.get("slot") or data.get("Slot") or data.get("slot_id")
            slot = self._normalize_robot_slot(raw_slot, "A") if raw_slot else "A"

            mag = (self._magos_by_slot or {}).get(slot) if getattr(self, "_magos_by_slot", None) else None
            if not mag:
                mag = self.magos
            if not mag:
                return jsonify({"status": "failed", "message": "Magos not initialized"}), 500

            worker = getattr(mag, "BLE_worker", None)
            if not worker or not worker.is_connected():
                return (
                    jsonify(
                        {
                            "status": "failed",
                            "code": "slot_not_connected",
                            "message": f"Slot {slot} is not connected",
                            "slot": slot,
                        }
                    ),
                    409,
                )

            ok = bool(mag.set_voice_id(voice_id))
            if ok and worker.ble_handle:
                worker.ble_handle.voice_id = voice_id

            if not ok:
                return (
                    jsonify(
                        {
                            "status": "failed",
                            "message": "Failed to set voice ID",
                            "slot": slot,
                        }
                    ),
                    500,
                )

            return jsonify(
                {
                    "status": "success",
                    "message": "Voice ID updated",
                    "voice_id": voice_id,
                    "voiceId": voice_id,
                    "slot": slot,
                    "ble_pending": False,
                }
            )
        except Exception as e:
            print(f"[set_voice_id] failed: {e}")
            return jsonify({"status": "failed", "message": str(e)}), 500

    def set_speech_rate(self):
        try:
            data = request.get_json(silent=True) or {}
            raw_slot = data.get("slot") or data.get("Slot") or data.get("slot_id")
            slot = self._normalize_robot_slot(raw_slot, "A") if raw_slot else "A"

            if "rate" not in data:
                return jsonify({"code": 400, "msg": "Missing 'rate'"}), 400
            try:
                rate = int(data.get("rate"))
            except (TypeError, ValueError):
                return jsonify({"code": 400, "msg": "rate must be integer"}), 400
            if rate < -50 or rate > 100:
                return jsonify({"code": 400, "msg": "rate out of range [-50,100]"}), 400

            mag = self._magos_by_slot.get(slot) or self.magos
            if not mag or not mag.BLE_worker:
                return jsonify({"code": 500, "msg": "BLE worker not initialized"}), 500
            if not mag.BLE_worker.is_connected():
                return jsonify({"code": 409, "msg": "Robot not connected", "slot": slot}), 409

            mag.BLE_worker.set_speech_rate(rate)
            return jsonify({"code": 200, "msg": "ok", "slot": slot, "rate": rate})
        except Exception as exc:
            print(f"[set_speech_rate] failed: {exc}")
            return jsonify({"code": 500, "msg": str(exc)}), 500

    def host_media_volume(self):
        """Send the agreed 0xB9 media-volume frame to the Android BLE peer."""
        data = request.get_json(silent=True) if request.method == "POST" else {}
        data = data if isinstance(data, dict) else {}
        raw_slot = data.get("slot") or request.args.get("slot") or "A"
        slot = self._normalize_robot_slot(raw_slot, "A")
        if request.method == "POST":
            level = data.get("level")
            if isinstance(level, bool) or not isinstance(level, int) or level < 0 or level > 10:
                return jsonify({"supported": False, "level": None, "max_index": None,
                                 "stream": "STREAM_MUSIC", "code": 400,
                                 "msg": "level must be integer 0..10", "slot": slot}), 400
            target = 0x01
            payload = bytes([level])
        else:
            level = None
            target = 0x02
            payload = b""

        mag = self._magos_by_slot.get(slot) or self.magos
        worker = getattr(mag, "BLE_worker", None) if mag else None
        if not worker or not worker.is_connected():
            return jsonify({"supported": False, "level": None, "max_index": None,
                             "stream": "STREAM_MUSIC", "code": 409,
                             "msg": "Android BLE peer not connected", "slot": slot}), 409

        frame = bytearray(b"\xaa\x55")
        frame.extend((0xB9, target, len(payload)))
        frame.extend(payload)
        frame.extend(b"\x0d\x0a")
        try:
            pending = worker.send_custom_frame(frame)
            if pending is not None and hasattr(pending, "result"):
                pending.result(timeout=3.0)
        except Exception as exc:
            return jsonify({"supported": True, "level": None, "max_index": None,
                             "stream": "STREAM_MUSIC", "code": 500,
                             "msg": "ble_write_failed", "detail": str(exc), "slot": slot}), 500

        if level is not None:
            self._android_media_volume_by_slot[slot] = level
        cached = self._android_media_volume_by_slot.get(slot)
        return jsonify({"supported": True, "level": cached, "max_index": None,
                        "stream": "STREAM_MUSIC", "code": 200,
                        "msg": "query_sent" if request.method == "GET" else "set_sent",
                        "slot": slot, "frame": bytes(frame).hex()}), 200

    def music_sync_now(self):
        try:
            payload = request.get_json(silent=True) or {}
            slot = self._music_slot_from_request(payload=payload, default="A")
            mag = self._magos_by_slot.get(slot) or self.magos
            if not mag or not mag.BLE_worker:
                return jsonify({"code": 500, "msg": "BLE worker not initialized"}), 500

            if not mag.BLE_worker.is_connected():
                return jsonify({"code": 409, "msg": "Robot not connected"}), 409

            sync_session_id = self._begin_music_sync_session(
                "requesting device music sync",
                slot=slot,
            )
            mag.BLE_worker.request_music_sync()
            snapshot = self._get_music_sync_snapshot(slot)
            return jsonify(
                {
                    "code": 200,
                    "slot": slot,
                    "sync_session_id": sync_session_id,
                    "sync_state": snapshot.get("sync_state", "syncing"),
                    "message": snapshot.get("message", "syncing"),
                }
            )
        except Exception as e:
            self._emit_music_sync_state(
                sync_state="error",
                message="request sync failed",
                error=str(e),
                slot=slot,
                ensure_session=True,
            )
            return jsonify({"code": 500, "msg": str(e)}), 500

    def play_music_by_name(self):
        try:
            data = request.get_json(silent=True) or {}
            slot = self._music_slot_from_request(payload=data, default="A")
            mag = self._magos_by_slot.get(slot) or self.magos
            if "index" in data:
                return jsonify({"code": 400, "msg": "index 参数已废弃，请使用 name"}), 400
            song_name = str(data.get("name") or "").strip()
            if not song_name:
                return jsonify({"code": 400, "msg": "缺少 name"}), 400

            manifest = self._load_music_manifest()
            music_list = self._get_music_list_for_slot(manifest, slot)
            idx = self._find_music_index_by_name(music_list, song_name)
            if idx < 0:
                return jsonify({"code": 404, "msg": f"未找到歌曲: {song_name}"}), 404

            item = music_list[idx] if idx < len(music_list) else {}
            play_name = str(item.get("name") or song_name).strip()
            if not mag.BLE_worker or not mag.BLE_worker.is_connected():
                return (
                    jsonify(
                        {"code": 409, "msg": "Robot not connected", "slot": slot}
                    ),
                    409,
                )

            mag.play_background_audio(play_name)
            return jsonify(
                {
                    "code": 200,
                    "msg": "播放成功",
                    "slot": slot,
                    "name": play_name,
                }
            )
        except ValueError as e:
            return jsonify({"code": 400, "msg": str(e)}), 400
        except Exception as e:
            print(f"播放接口异常: {e}")
            return jsonify({"code": 500, "msg": str(e)}), 500

    def pause_music(self):
        try:
            result = self._stop_music_on_connected_slots()
            if result["failed_slots"]:
                return (
                    jsonify(
                        {
                            "code": 500,
                            "msg": "部分机位停止失败",
                            "stopped_slots": result["success_slots"],
                            "skipped_slots": result["skipped_slots"],
                            "failed_slots": result["failed_slots"],
                        }
                    ),
                    500,
                )
            return jsonify(
                {
                    "code": 200,
                    "msg": "暂停成功",
                    "stopped_slots": result["success_slots"],
                    "skipped_slots": result["skipped_slots"],
                }
            )
        except Exception as e:
            print(f"暂停接口异常: {e}")
            return jsonify({"code": 500, "msg": str(e)}), 500

    def _stop_music_on_connected_slots(self):
        success_slots = []
        skipped_slots = []
        failed = []
        for slot in self.ROBOT_SLOTS:
            mag = self._magos_by_slot.get(slot) if getattr(self, "_magos_by_slot", None) else None
            worker = mag.BLE_worker if mag else None
            if not worker or not worker.is_connected():
                skipped_slots.append(slot)
                continue
            try:
                mag.stop_background_audio()
                success_slots.append(slot)
            except Exception as exc:
                failed.append({"slot": slot, "error": str(exc)})
        print(
            f"[Music] stop broadcast → success={success_slots} skipped={skipped_slots} failed={failed}"
        )
        return {
            "success_slots": success_slots,
            "skipped_slots": skipped_slots,
            "failed_slots": failed,
        }

    def play_piano_note(self):
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify(ok=False, code="invalid_request"), 400
        slots = payload.get("slots")
        note_ids = payload.get("note_ids", [payload.get("note_id")])
        if (
            not isinstance(slots, list)
            or not 1 <= len(slots) <= len(self.ROBOT_SLOTS)
            or any(not isinstance(slot, str) or slot not in self.ROBOT_SLOTS for slot in slots)
            or len(set(slots)) != len(slots)
            or not isinstance(note_ids, list)
            or not 1 <= len(note_ids) <= ble_notes.MAX_NOTES_PER_FRAME
            or any(type(note_id) is not int or not 1 <= note_id <= ble_notes.MAX_NOTE_ID for note_id in note_ids)
        ):
            return jsonify(ok=False, code="invalid_request"), 400

        sent = piano.play_notes(self._magos_by_slot, slots, note_ids)
        if sent is None:
            return jsonify(ok=False, code="note_unavailable", sent=[], failed=slots), 409
        failed = [slot for slot in slots if slot not in sent]
        if failed:
            return jsonify(ok=bool(sent), sent=sent, failed=failed), 200 if sent else 502
        return jsonify(ok=True, sent=sent)

    def VoicePlay(self):
        try:
            voice = request.data.decode("utf-8")
            print(voice)
            self.magos.play_audio(voice)
            return "True"
        except Exception as e:
            print("VoicePlay error:", e)
