"""Shared manifest paths, storage and per-slot music catalogs."""

import json
import os
import re
import sys
import threading
import time

from werkzeug.utils import secure_filename


class MusicManifest:
    """Read and write the same data.json that BLE workers update."""

    def _init_music_manifest_runtime(self):
        # BLE workers and HTTP handlers share this lock for data.json.
        self._music_manifest_lock = threading.RLock()

    def _frozen_exe_music_manifest_path(self):
        if not getattr(sys, "frozen", False):
            return ""
        from HttpServer.mylib import data_paths

        return data_paths.data_json_path()

    def _ensure_frozen_exe_music_manifest_seed(self):
        """冻结运行时确保数据根存在 data.json，使 BLE 写入与 HTTP 读取指向同一文件。"""
        target = self._frozen_exe_music_manifest_path()
        if not target or os.path.exists(target):
            return
        try:
            parent = os.path.dirname(target)
            if parent:
                os.makedirs(parent, exist_ok=True)
            seed = {"music": [], "music_by_slot": {}}
            with open(target, "w", encoding="utf-8") as handle:
                json.dump(seed, handle, ensure_ascii=False, indent=4)
            print(f"[Music] Seeded data-root manifest: {target}")
        except Exception as exc:
            print(f"[Music] Failed to seed data-root manifest ({target}): {exc}")

    def _music_manifest_paths(self):
        paths = []
        static_path = os.path.join(self.current_dir, "static", "data.json")
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(self.current_dir)))
        runtime_path = os.path.join(repo_root, "magos_runtime", "data.json")

        if getattr(sys, "frozen", False):
            from HttpServer.mylib import data_paths

            paths.append(data_paths.data_json_path())
            paths.append(runtime_path)
            paths.append(static_path)
        else:
            paths.append(static_path)
            paths.append(runtime_path)

        unique_paths = []
        seen = set()
        for candidate in paths:
            norm = os.path.normcase(os.path.abspath(candidate))
            if norm in seen:
                continue
            seen.add(norm)
            unique_paths.append(candidate)
        return unique_paths

    def _music_data_json_path(self):
        candidates = self._music_manifest_paths()
        for path in candidates:
            if os.path.exists(path):
                return path
        return candidates[0] if candidates else os.path.join(self.current_dir, "static", "data.json")

    def _ensure_manifest_slot_lists(self, payload):
        payload = payload if isinstance(payload, dict) else {}
        music_by_slot = payload.get("music_by_slot")
        if not isinstance(music_by_slot, dict):
            music_by_slot = {}

        normalized_map = {}
        for key, value in music_by_slot.items():
            slot = self._normalize_robot_slot(key, "")
            if not slot:
                continue
            normalized_map[slot] = value if isinstance(value, list) else []

        legacy_music = payload.get("music", [])
        if not isinstance(legacy_music, list):
            legacy_music = []

        if "A" not in normalized_map and legacy_music:
            # 兼容旧格式：默认把顶层 music 视为 A 槽数据。
            normalized_map["A"] = [dict(item) for item in legacy_music if isinstance(item, dict)]

        payload["music_by_slot"] = normalized_map
        payload["music"] = list(normalized_map.get("A", []))
        return payload

    def _get_music_list_for_slot(self, payload, slot):
        manifest = self._ensure_manifest_slot_lists(payload)
        slot_id = self._normalize_robot_slot(slot, "A")
        music_by_slot = manifest.get("music_by_slot") or {}
        music_list = music_by_slot.get(slot_id, [])
        return list(music_list) if isinstance(music_list, list) else []

    def _set_music_list_for_slot(self, payload, slot, music_list):
        manifest = self._ensure_manifest_slot_lists(payload)
        slot_id = self._normalize_robot_slot(slot, "A")
        safe_music_list = music_list if isinstance(music_list, list) else []
        manifest["music_by_slot"][slot_id] = safe_music_list
        manifest["music"] = list(manifest["music_by_slot"].get("A", []))
        return manifest

    def _music_static_dir(self):
        return os.path.join(self.current_dir, "static")

    def _music_version(self):
        data_json_path = self._music_data_json_path()
        try:
            if os.path.exists(data_json_path):
                return int(os.path.getmtime(data_json_path) * 1000)
        except Exception:
            pass
        return int(time.time() * 1000)

    def _normalize_music_name(self, name: str) -> str:
        raw = str(name or "").strip()
        if not raw:
            return ""
        base = os.path.basename(raw)
        stem, _ = os.path.splitext(base)
        normalized = (stem or base).strip()
        normalized = re.sub(r"\s+", " ", normalized)
        return normalized

    def _load_music_manifest(self):
        data_json_path = self._music_data_json_path()
        with self._music_manifest_lock:
            if not os.path.exists(data_json_path):
                print(f"[Music] Manifest missing, using empty payload: {data_json_path}")
                return self._ensure_manifest_slot_lists({"music": []})

            with open(data_json_path, "r", encoding="utf-8") as f:
                try:
                    payload = json.load(f)
                except json.JSONDecodeError:
                    payload = {"music": []}

        if isinstance(payload, list):
            payload = {"music": payload}
        if not isinstance(payload, dict):
            payload = {"music": []}
        return self._ensure_manifest_slot_lists(payload)

    def _save_music_manifest(self, payload):
        data_json_path = self._music_data_json_path()
        normalized = self._ensure_manifest_slot_lists(payload)
        with self._music_manifest_lock:
            os.makedirs(os.path.dirname(data_json_path), exist_ok=True)
            tmp_path = f"{data_json_path}.tmp.{int(time.time() * 1000)}"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(normalized, f, ensure_ascii=False, indent=4)
            os.replace(tmp_path, data_json_path)
            total_count = len(normalized["music"])
            print(f"[Music] Manifest saved: {data_json_path} (slotA={total_count})")

    def _remove_music_file_by_url(self, music_url: str):
        if not music_url:
            return
        filename = secure_filename(os.path.basename(str(music_url)))
        if not filename:
            return
        self._remove_music_file_by_path(os.path.join(self._music_static_dir(), filename))

    def _remove_music_file_by_path(self, file_path: str):
        path = str(file_path or "").strip()
        if not path:
            return
        if os.path.exists(path):
            try:
                os.remove(path)
                print(f"[Music] Removed file: {path}")
            except Exception as e:
                print(f"[Music] Failed removing file {path}: {e}")

    def _music_delete_targets(self, data: dict) -> tuple[set[str], set[str]]:
        """Accept both named songs and file URLs from older clients."""
        names = [data.get("name")]
        if isinstance(data.get("names"), list):
            names.extend(data["names"])
        normalized_names = {
            self._normalize_music_name(name).lower() for name in names if isinstance(name, str)
        }
        normalized_names.discard("")

        urls = set()
        if isinstance(data.get("url"), str):
            urls.add(data["url"].strip())
        if isinstance(data.get("files_to_delete"), list):
            urls.update(str(item).strip() for item in data["files_to_delete"])
        urls.discard("")
        return normalized_names, urls

    def _partition_music_for_delete(self, music_list, names, urls):
        """Keep the original manifest order, including duplicate entries."""
        basenames = {secure_filename(os.path.basename(url)) for url in urls}
        basenames.discard("")
        kept, removed = [], []
        for item in music_list:
            if not isinstance(item, dict):
                continue
            name = self._normalize_music_name(str(item.get("name") or "")).lower()
            url = str(item.get("url") or "").strip()
            basename = secure_filename(os.path.basename(url))
            if name in names or url in urls or basename in basenames:
                removed.append(item)
            else:
                kept.append(item)
        return kept, removed

    def _device_delete_names(self, items) -> list[str]:
        """Send one delete per name, retaining the first spelling on the device."""
        names = {}
        for item in items:
            name = self._normalize_music_name(item.get("name"))
            if not name:
                filename = os.path.basename(str(item.get("url") or ""))
                name = self._normalize_music_name(filename)
            if name:
                names.setdefault(name.lower(), name)
        return list(names.values())

    def _find_music_index_by_name(self, music_list, target_name: str):
        target = self._normalize_music_name(target_name).lower()
        if not target:
            return -1
        for idx, item in enumerate(music_list):
            if not isinstance(item, dict):
                continue
            name_norm = self._normalize_music_name(item.get("name", "")).lower()
            if name_norm == target:
                return idx
        return -1
