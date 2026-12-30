"""Maintain the user action-group registry and the action entries in data.json."""

import json
import os
import re
import time
import uuid


def sanitize_name(raw_name) -> str:
    name = str(raw_name or "").strip()
    name = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "", name)
    return re.sub(r"\s+", " ", name).strip().rstrip(". ")[:64]


def coerce_selectable(raw_value, default=True) -> bool:
    if raw_value is None:
        return bool(default)
    if isinstance(raw_value, (bool, int, float)):
        return bool(raw_value)
    text = str(raw_value).strip().lower()
    if text in {"0", "false", "no", "off", "不可选", "否"}:
        return False
    if text in {"1", "true", "yes", "on", "可选", "是"}:
        return True
    return bool(default)


def seed_action_labels(action_map, action_key, display_name):
    """Fill the Chinese labels and retain any existing English translation."""
    if not isinstance(action_map, dict):
        return
    key = str(action_key or "").strip()
    if not key:
        return
    name = str(display_name or key).strip() or key
    existing = action_map.get(key)
    preserved_en = str(existing.get("en") or "").strip() if isinstance(existing, dict) else ""
    action_map[key] = {"hans": name, "hant": name, "en": preserved_en or name}


def _factory_display_name(path, fallback: str) -> str:
    """Use the group name from the V2 file."""
    try:
        with open(path, encoding="utf-8-sig") as handle:
            group = json.load(handle)
        return str(group.get("name") or fallback).strip() or fallback
    except Exception:
        # Unreadable files remain visible so the detail endpoint can report the error.
        pass
    return fallback


class ActionGroupCatalog:
    def __init__(self, actions_dir, registry_path, bundled_manifest_path):
        self._actions_dir = actions_dir
        self._registry_path = registry_path
        self._bundled_manifest_path = bundled_manifest_path

    def load_registry(self, *, strict=False):
        """Packaging must not interpret an unreadable registry as an empty user library."""
        if not strict and not os.path.exists(self._registry_path):
            return {"items": []}
        try:
            with open(self._registry_path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except Exception:
            if strict:
                raise
            return {"items": []}

        if isinstance(payload, list):
            payload = {"items": payload}
        items = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            if strict:
                raise ValueError(f"Invalid action registry: {self._registry_path}")
            return {"items": []}

        entries = []
        seen = set()
        for item in items:
            if isinstance(item, str):
                action_id = sanitize_name(item)
                name = action_id
                created_at = 0
                selectable = True
            elif isinstance(item, dict):
                action_id = sanitize_name(item.get("id"))
                name = str(item.get("name") or action_id).strip() or action_id
                selectable = coerce_selectable(item.get("selectable"))
                try:
                    created_at = int(item.get("created_at") or 0)
                except (TypeError, ValueError):
                    created_at = 0
            else:
                if strict:
                    raise ValueError(f"Invalid action registry entry: {self._registry_path}")
                continue

            if strict and not action_id:
                raise ValueError(f"Missing action id in {self._registry_path}")
            if not action_id or action_id in seen:
                continue
            seen.add(action_id)
            entries.append({
                "id": action_id,
                "name": name,
                "created_at": created_at,
                "selectable": selectable,
            })
        return {"items": entries}

    def registry_by_id(self) -> dict[str, dict]:
        """Index the normalized registry once per operation. Factory files have no entry."""
        return {item["id"].strip(): item for item in self.load_registry()["items"]}

    def _filenames_newest_first(self) -> list[str]:
        filenames = [name for name in os.listdir(self._actions_dir) if name.endswith(".json")]
        return sorted(
            filenames,
            key=lambda name: os.path.getmtime(os.path.join(self._actions_dir, name)),
            reverse=True,
        )

    def list_actions(self) -> list[dict]:
        registered = self.registry_by_id()
        if not os.path.isdir(self._actions_dir):
            return []

        actions = []
        for filename in self._filenames_newest_first():
            action_id = sanitize_name(filename[:-5])
            if not action_id:
                continue
            path = os.path.join(self._actions_dir, filename)
            entry = registered.get(action_id)
            name = entry["name"] if entry else _factory_display_name(path, action_id)
            try:
                modified_at = int(os.path.getmtime(path) * 1000)
            except OSError:
                modified_at = 0
            actions.append({
                "id": action_id,
                "name": name,
                "created_at": modified_at,
                "mtime": modified_at,
                "factory": entry is None,
                "deletable": entry is not None,
                "selectable": entry["selectable"] if entry else True,
            })
        return actions

    def _save_registry(self, payload):
        os.makedirs(os.path.dirname(self._registry_path), exist_ok=True)
        temporary_path = f"{self._registry_path}.tmp.{uuid.uuid4().hex}"
        with open(temporary_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(temporary_path, self._registry_path)

    def upsert(self, action_id, display_name, selectable=True):
        normalized_id = sanitize_name(action_id)
        if not normalized_id:
            return

        payload = self.load_registry()
        now_ms = int(time.time() * 1000)
        name = str(display_name or normalized_id).strip() or normalized_id
        selectable = coerce_selectable(selectable)
        for item in payload["items"]:
            if item["id"] == normalized_id:
                item["name"] = name
                item["selectable"] = selectable
                item["created_at"] = item["created_at"] or now_ms
                break
        else:
            payload["items"].append({
                "id": normalized_id,
                "name": name,
                "created_at": now_ms,
                "selectable": selectable,
            })
        self._save_registry(payload)

    def remove(self, action_id):
        normalized_id = sanitize_name(action_id)
        items = self.load_registry()["items"]
        remaining = [item for item in items if item["id"] != normalized_id]
        if len(remaining) == len(items):
            return False
        self._save_registry({"items": remaining})
        return True

    def _merge_bundled_labels(self, payload):
        if not os.path.isfile(self._bundled_manifest_path):
            return
        try:
            with open(self._bundled_manifest_path, "r", encoding="utf-8") as handle:
                seed = json.load(handle)
            if isinstance(seed, dict) and isinstance(seed.get("action_map"), dict):
                labels = dict(seed["action_map"])
                existing = payload.get("action_map")
                if isinstance(existing, dict):
                    labels.update(existing)
                payload["action_map"] = labels
        except Exception as exc:
            print(f"[LoadActionGroup] seed action_map merge failed: {exc}")

    def rebuild_manifest(self, load_manifest, reset_ids=()):
        """Read the action files and replace just the action-related manifest fields."""
        if not os.path.exists(self._actions_dir):
            print("缺失 actions_group 文件")
            return None

        filenames = self._filenames_newest_first()
        payload = load_manifest()
        if not isinstance(payload, dict):
            payload = {"music": []}
        # Discard stale user labels for replaced IDs before merging factory translations.
        if reset_ids and isinstance(payload.get("action_map"), dict):
            for key in reset_ids:
                payload["action_map"].pop(key, None)
        self._merge_bundled_labels(payload)

        existing_names = {}
        if isinstance(payload.get("actions"), list):
            for action in payload["actions"]:
                if isinstance(action, list) and len(action) >= 2 and str(action[1]) not in reset_ids:
                    existing_names[str(action[1])] = action[0]

        if not isinstance(payload.get("action_map"), dict):
            payload["action_map"] = {}
        labels = payload["action_map"]
        registry = self.load_registry()["items"]
        registry_names = {entry["id"]: entry["name"] for entry in registry}
        selectable = {entry["id"]: entry["selectable"] for entry in registry}
        actions = []
        for filename in filenames:
            stem = filename[:-5]
            name = existing_names.get(stem, stem)
            actions.append([name, stem])
            key = stem.strip()
            if key and key not in labels:
                seed_action_labels(labels, key, registry_names.get(key, name))
            selectable.setdefault(stem, True)
        payload["actions"] = actions
        payload["action_selectable"] = selectable
        return payload
