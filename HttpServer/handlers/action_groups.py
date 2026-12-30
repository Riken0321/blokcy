"""Action library startup, persistence, import, export and metadata."""

import json
import os
import sys

from flask import jsonify, request

from HttpServer.handlers.action_workbench import ActionWorkbenchHandlers
from HttpServer.mylib import action_groups
from HttpServer.mylib.file_replace import write_json_atomic
from HttpServer.services import action_catalog


def _uploaded_action_items(files, errors):
    """Yield the same item shape as the JSON API, in the original upload order."""
    for storage in files:
        if not storage or not storage.filename:
            continue
        stem = os.path.splitext(os.path.basename(storage.filename))[0]
        if not action_catalog.sanitize_name(stem):
            errors.append({"file": storage.filename, "message": "Invalid name"})
            continue
        try:
            content = json.loads(storage.read().decode("utf-8-sig"))
        except Exception as exc:
            errors.append({"file": storage.filename, "message": str(exc)})
            continue

        name = content.get("name") if isinstance(content, dict) else None
        yield {"id": stem, "name": name, "content": content}


class ActionGroupHandlers(ActionWorkbenchHandlers):
    """Manage action files, registry entries and their shared manifest labels."""

    def _persistent_actions_group_dir(self):
        """User-writable actions_group directory.

        Frozen 模式下落到 LocalAppData 数据根（与 _MEI 解压目录解耦，重启不丢）；
        源码模式下沿用 HttpServer/actions_group，行为完全等价。
        """
        if getattr(sys, "frozen", False):
            from HttpServer.mylib import data_paths

            return data_paths.actions_group_dir()
        return self.actions_group_path

    def _persistent_user_registry_path(self):
        """User action-group registry path; persists under data root in frozen mode."""
        if getattr(sys, "frozen", False):
            from HttpServer.mylib import data_paths

            return data_paths.user_registry_path()
        return os.path.join(
            self.current_dir, "runtime", "action_group_user_registry.json"
        )

    @property
    def _action_catalog(self):
        return action_catalog.ActionGroupCatalog(
            self._persistent_actions_group_dir(),
            self._persistent_user_registry_path(),
            os.path.join(self.current_dir, "static", "data.json"),
        )

    def LoadActionGroup(self, reset_ids=()):
        """Update the shared manifest with the action files available on disk."""
        try:
            payload = self._action_catalog.rebuild_manifest(self._load_music_manifest, reset_ids)
            if payload is not None:
                self._save_music_manifest(payload)
        except Exception as exc:
            print(f"应用版问题：文件路径错误 {exc}")

    def _remove_action_group_manifest_entry(self, action_id: str):
        normalized_id = action_catalog.sanitize_name(action_id)
        if not normalized_id:
            return

        payload = self._load_music_manifest()
        changed = False
        for key in ("action_map", "action_selectable"):
            mapping = payload.get(key)
            if isinstance(mapping, dict) and normalized_id in mapping:
                del mapping[normalized_id]
                changed = True

        actions = payload.get("actions")
        if isinstance(actions, list):
            kept = [
                item for item in actions
                if not (isinstance(item, list) and len(item) >= 2 and str(item[1]) == normalized_id)
            ]
            payload["actions"] = kept
            changed = changed or len(kept) != len(actions)

        if changed:
            self._save_music_manifest(payload)

    def _write_action_group_json_file(self, file_path, content):
        write_json_atomic(file_path, content)

    def _import_action_group_item(
        self, action_id, display_name, content, selectable=True, allow_overwrite=False
    ):
        normalized_id = action_catalog.sanitize_name(action_id)
        if not normalized_id:
            raise ValueError("Invalid action group id")

        content = action_groups.validate_group(content, f"{normalized_id}.json")

        catalog = self._action_catalog
        registered = catalog.registry_by_id()
        actions_dir = self._persistent_actions_group_dir()
        os.makedirs(actions_dir, exist_ok=True)
        file_path = os.path.join(actions_dir, f"{normalized_id}.json")
        if os.path.exists(file_path) and normalized_id not in registered and not allow_overwrite:
            raise FileExistsError(f"Action group already exists: {normalized_id}")

        action_name = str(display_name or normalized_id).strip() or normalized_id
        self._write_action_group_json_file(file_path, content)
        catalog.upsert(normalized_id, action_name, selectable=selectable)
        return {
            "id": normalized_id,
            "name": action_name,
            "selectable": action_catalog.coerce_selectable(selectable),
        }

    def create_action_group(self):
        try:
            data = request.get_json(silent=True)
            if not isinstance(data, dict):
                raise ValueError("仅支持 MagosAction V2")
            slot, _ = self._resolve_action_group_slot_magos(data.get("slot"), "A")
            payload = action_groups.validate_group({
                k: v for k, v in data.items() if k not in {"slot", "overwrite", "selectable"}
            })
            display_name = str(data.get("name") or "").strip()
            file_stem = action_catalog.sanitize_name(display_name)
            if not file_stem:
                return jsonify({"status": "failed", "message": "Action group name is required"}), 400

            payload["name"] = display_name
            start_delay = payload["start_delay_s"]

            actions_dir = self._persistent_actions_group_dir()
            os.makedirs(actions_dir, exist_ok=True)
            file_path = os.path.join(actions_dir, f"{file_stem}.json")
            action_name = display_name or file_stem
            overwrite = data.get("overwrite") is True
            catalog = self._action_catalog
            registered = catalog.registry_by_id()
            is_user_action = file_stem in registered
            if os.path.isfile(file_path) and not is_user_action:
                return jsonify({
                    "status": "failed",
                    "code": "factory",
                    "message": "已经存在该动作，请重新命名",
                }), 409
            name_collision = not is_user_action and any(
                item["name"] == display_name for item in registered.values()
            )
            if name_collision or (is_user_action and not overwrite):
                return jsonify({
                    "status": "failed",
                    "code": "exists",
                    "message": "已经存在该动作，是否覆盖？",
                }), 409

            write_json_atomic(file_path, payload)
            selectable = action_catalog.coerce_selectable(data.get("selectable"), True)
            catalog.upsert(file_stem, action_name, selectable=selectable)

            manifest = self._load_music_manifest()
            if not isinstance(manifest, dict):
                manifest = {"music": []}
            if not isinstance(manifest.get("action_map"), dict):
                manifest["action_map"] = {}
            action_catalog.seed_action_labels(manifest["action_map"], file_stem, action_name)
            self._save_music_manifest(manifest)

            self.LoadActionGroup()
            return jsonify(
                {
                    "status": "success",
                    "slot": slot,
                    "message": "Action group saved",
                    "name": action_name,
                    "filename": file_stem,
                    "selectable": selectable,
                    "start_delay_s": start_delay,
                }
            )
        except (ValueError, OverflowError) as e:
            return jsonify({"status": "failed", "message": str(e)}), 400
        except Exception as e:
            print(f"Create action group failed: {e}")
            return jsonify({"status": "failed", "message": str(e)}), 500

    def action_group_export_bundle(self):
        try:
            data = request.get_json(silent=True) or {}
            raw_ids = data.get("ids") or []
            if not isinstance(raw_ids, list):
                return jsonify({"status": "failed", "message": "Invalid ids"}), 400

            actions_dir = self._persistent_actions_group_dir()
            registered = self._action_catalog.registry_by_id()
            bundle = []
            for raw in raw_ids:
                action_id = action_catalog.sanitize_name(raw)
                if not action_id:
                    continue
                file_path = os.path.join(actions_dir, f"{action_id}.json")
                if not os.path.isfile(file_path):
                    continue
                try:
                    with open(file_path, "r", encoding="utf-8-sig") as f:
                        content = action_groups.validate_group(json.load(f), f"{action_id}.json")
                except (OSError, ValueError) as error:
                    return jsonify(status="failed", message=str(error), items=[]), 422
                entry = registered.get(action_id, {})
                bundle.append({
                    "id": action_id,
                    "name": entry.get("name", action_id),
                    "selectable": entry.get("selectable", True),
                    "content": content,
                })

            return jsonify({"status": "success", "items": bundle})
        except Exception as e:
            print(f"Action group export bundle failed: {e}")
            return jsonify({"status": "failed", "message": str(e), "items": []}), 500

    def action_group_import(self):
        try:
            imported = []
            errors = []
            if "multipart/form-data" in (request.content_type or ""):
                data = request.form
                items = _uploaded_action_items(request.files.getlist("files"), errors)
            else:
                data = request.get_json(silent=True)
                if not isinstance(data, dict):
                    return jsonify(status="failed", message="仅支持 MagosAction V2"), 400
                items = data.get("items") or []
                if not isinstance(items, list):
                    return jsonify(status="failed", message="Invalid items"), 400

            default_selectable = action_catalog.coerce_selectable(data.get("selectable"))
            for item in items:
                if not isinstance(item, dict):
                    continue
                action_id = action_catalog.sanitize_name(item.get("id") or item.get("name"))
                if not action_id:
                    errors.append({"message": "Invalid action id"})
                    continue
                try:
                    row = self._import_action_group_item(
                        action_id,
                        str(item.get("name") or action_id).strip() or action_id,
                        item.get("content"),
                        selectable=action_catalog.coerce_selectable(
                            item.get("selectable"), default_selectable
                        ),
                        allow_overwrite=bool(item.get("overwrite", True)),
                    )
                    imported.append(row)
                except Exception as exc:
                    errors.append({"id": action_id, "message": str(exc)})

            if imported:
                self.LoadActionGroup()
            return jsonify(
                status="success" if imported else "failed",
                imported=imported,
                errors=errors,
                message=(
                    f"Imported {len(imported)} action group(s)"
                    if imported else "No action groups imported"
                ),
            ), 200 if imported else 400
        except Exception as exc:
            print(f"Action group import failed: {exc}")
            return jsonify(status="failed", message=str(exc)), 500

    def action_group_detail(self, action_id):
        try:
            normalized_id = action_catalog.sanitize_name(action_id)
            if not normalized_id or normalized_id != str(action_id or "").strip():
                return jsonify({"status": "failed", "message": "Invalid action id"}), 400
            file_path = os.path.join(
                self._persistent_actions_group_dir(), f"{normalized_id}.json"
            )
            if not os.path.isfile(file_path):
                return jsonify({"status": "failed", "message": "Action group not found"}), 404
            with open(file_path, "r", encoding="utf-8-sig") as f:
                payload = json.load(f)
            try:
                group = action_groups.validate_group(payload, f"{normalized_id}.json")
            except ValueError as error:
                return jsonify({"status": "failed", "message": str(error)}), 422

            registry_item = self._action_catalog.registry_by_id().get(normalized_id)
            first_name = group["name"]
            display_name = str((registry_item or {}).get("name") or first_name).strip()
            return jsonify({
                **group, "status": "success", "id": normalized_id, "name": display_name,
                "factory": registry_item is None, "deletable": registry_item is not None,
                "mtime": int(os.path.getmtime(file_path) * 1000),
            })
        except json.JSONDecodeError:
            return jsonify({"status": "failed", "message": "Invalid action group JSON"}), 422
        except Exception as e:
            print(f"Action group detail failed: {e}")
            return jsonify({"status": "failed", "message": str(e)}), 500

    def action_group_user_list(self):
        try:
            return jsonify(status="success", items=self._action_catalog.list_actions())
        except Exception as e:
            print(f"Action group user list failed: {e}")
            return jsonify({"status": "failed", "message": str(e), "items": []}), 500

    def delete_action_group(self, action_id):
        try:
            raw_id = str(action_id or "").strip()
            if raw_id.lower() in {
                "reset",
                "current_pose",
                "preview_servo",
                "create",
                "user_list",
                "action_map",
                "import",
                "export_bundle",
            }:
                return jsonify({"status": "failed", "message": "Invalid action id"}), 404

            normalized_id = action_catalog.sanitize_name(action_id)
            if not normalized_id or normalized_id != raw_id:
                return jsonify({"status": "failed", "message": "Invalid action id"}), 400

            catalog = self._action_catalog
            registered = catalog.registry_by_id()
            action_file_path = os.path.join(
                self._persistent_actions_group_dir(), f"{normalized_id}.json"
            )
            if normalized_id not in registered:
                if os.path.exists(action_file_path):
                    return jsonify(status="failed", message="Action group is read-only"), 403
                return jsonify({"status": "failed", "message": "Action group not found"}), 404

            if os.path.exists(action_file_path):
                os.remove(action_file_path)

            self._remove_action_group_manifest_entry(normalized_id)
            catalog.remove(normalized_id)
            self.LoadActionGroup()

            return jsonify(
                {
                    "status": "success",
                    "message": "Action group deleted",
                    "deleted": normalized_id,
                }
            )
        except Exception as e:
            print(f"Delete action group failed: {e}")
            return jsonify({"status": "failed", "message": str(e)}), 500

    def upsert_action_map(self):
        """Upsert multilingual action labels into static/data.json action_map."""
        try:
            data = request.get_json(silent=True) or {}
            action_key = str(data.get("action_key") or "").strip()
            labels = data.get("labels")

            if not action_key:
                return jsonify({"status": "failed", "message": "action_key is required"}), 400
            if not isinstance(labels, dict):
                return jsonify({"status": "failed", "message": "labels must be an object"}), 400

            normalized_labels = {}
            for lang in ("hans", "hant", "en"):
                if lang not in labels:
                    continue
                text = str(labels.get(lang) or "").strip()
                if text:
                    normalized_labels[lang] = text

            if not normalized_labels:
                return jsonify(
                    status="failed",
                    message="labels must include at least one non-empty value for hans/hant/en",
                ), 400

            payload = self._load_music_manifest()
            if not isinstance(payload, dict):
                payload = {"music": []}

            if not isinstance(payload.get("music"), list):
                payload["music"] = []

            if not isinstance(payload.get("action_map"), dict):
                payload["action_map"] = {}

            existing = payload["action_map"].get(action_key)
            if not isinstance(existing, dict):
                existing = {}
            existing.update(normalized_labels)
            payload["action_map"][action_key] = existing

            self._save_music_manifest(payload)
            return jsonify(
                {
                    "status": "success",
                    "message": "action_map updated",
                    "action_key": action_key,
                    "labels": existing,
                }
            )
        except Exception as e:
            print(f"Upsert action_map failed: {e}")
            return jsonify({"status": "failed", "message": str(e)}), 500

    def save_data(self, file_path):
        print("保存动作组数据")
