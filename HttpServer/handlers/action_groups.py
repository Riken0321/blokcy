"""Action library startup, persistence, import, export and metadata."""

import json
import os
import shutil
import sys

from flask import jsonify, request

from HttpServer.handlers.action_workbench import ActionWorkbenchHandlers
from HttpServer.mylib.file_replace import write_json_atomic
from HttpServer.services import action_catalog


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

    def _ensure_persistent_actions_dir_seeded(self):
        """Frozen 模式下首启把出厂 _MEI/HttpServer/actions_group/*.json 缺名补入数据根 actions_group/，
        同名一律不覆盖，保护用户已有/已改文件。源码模式直接跳过。"""
        if not getattr(sys, "frozen", False):
            return
        target_dir = self._persistent_actions_group_dir()
        source_dir = self.actions_group_path
        try:
            os.makedirs(target_dir, exist_ok=True)
            if not os.path.isdir(source_dir):
                return
            copied = 0
            for entry in os.listdir(source_dir):
                if not entry.endswith(".json"):
                    continue
                src = os.path.join(source_dir, entry)
                dst = os.path.join(target_dir, entry)
                if os.path.exists(dst):
                    continue
                try:
                    shutil.copy2(src, dst)
                    copied += 1
                except Exception as copy_exc:
                    print(
                        f"[ActionGroup] seed copy failed for {entry}: {copy_exc}"
                    )
            if copied:
                print(
                    f"[ActionGroup] seeded {copied} factory action groups -> {target_dir}"
                )
        except Exception as exc:
            print(f"[ActionGroup] persistent seed failed: {exc}")

    def LoadActionGroup(self):
        """Update the shared manifest with the action files available on disk."""
        try:
            payload = self._action_catalog.rebuild_manifest(self._load_music_manifest)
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

        action_map = payload.get("action_map")
        if isinstance(action_map, dict) and normalized_id in action_map:
            action_map.pop(normalized_id, None)
            changed = True

        actions_list = payload.get("actions")
        if isinstance(actions_list, list):
            filtered = []
            for item in actions_list:
                if isinstance(item, list) and len(item) >= 2:
                    if str(item[1]) == normalized_id:
                        changed = True
                        continue
                filtered.append(item)
            payload["actions"] = filtered

        action_selectable = payload.get("action_selectable")
        if isinstance(action_selectable, dict) and normalized_id in action_selectable:
            action_selectable.pop(normalized_id, None)
            changed = True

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

        content, _ = self._normalize_action_group(content, f"{normalized_id}.json", preserve_raw=True)

        registry = self._action_catalog.load_registry()
        registry_ids = {
            str(item.get("id") or "").strip()
            for item in registry.get("items", [])
            if isinstance(item, dict)
        }

        actions_dir = self._persistent_actions_group_dir()
        os.makedirs(actions_dir, exist_ok=True)
        file_path = os.path.join(actions_dir, f"{normalized_id}.json")
        if os.path.exists(file_path) and normalized_id not in registry_ids and not allow_overwrite:
            raise FileExistsError(f"Action group already exists: {normalized_id}")

        action_name = str(display_name or normalized_id).strip() or normalized_id
        self._write_action_group_json_file(file_path, content)
        self._action_catalog.upsert(
            normalized_id, action_name, selectable=selectable
        )
        return {
            "id": normalized_id,
            "name": action_name,
            "selectable": action_catalog.coerce_selectable(selectable),
        }

    def create_action_group(self):
        try:
            data = request.get_json(silent=True) or {}
            slot, mag = self._resolve_action_group_slot_magos(data.get("slot"), "A")
            display_name = str(data.get("name") or "").strip()
            file_stem = action_catalog.sanitize_name(display_name)
            if not file_stem:
                return jsonify({"status": "failed", "message": "Action group name is required"}), 400

            if "frames" not in data and "servos" not in data:
                data["servos"] = self._build_action_group_pose(mag=mag, prefer_robot_data=False)
            payload, tails = self._prepare_workbench_action(data, f"{file_stem}.json", mag)
            if any(tails):
                raise ValueError("工作台角度文件仅保存 1～6 号舵机")
            payload["name"] = display_name
            start_delay = payload["start_delay"]

            actions_dir = self._persistent_actions_group_dir()
            os.makedirs(actions_dir, exist_ok=True)
            file_path = os.path.join(actions_dir, f"{file_stem}.json")
            action_name = display_name or file_stem
            overwrite = data.get("overwrite") is True
            registry = self._action_catalog.load_registry()
            registry_items = registry.get("items") if isinstance(registry, dict) else []
            if not isinstance(registry_items, list):
                registry_items = []
            registry_ids = {
                str(item.get("id") or "").strip()
                for item in registry_items
                if isinstance(item, dict)
            }
            registry_names = {
                str(item.get("name") or "").strip()
                for item in registry_items
                if isinstance(item, dict)
            }
            file_exists = os.path.isfile(file_path)
            if file_exists and file_stem not in registry_ids:
                return jsonify({
                    "status": "failed",
                    "code": "factory",
                    "message": "已经存在该动作，请重新命名",
                }), 409
            name_collision = display_name in registry_names and file_stem not in registry_ids
            if name_collision or (file_stem in registry_ids and not overwrite):
                return jsonify({
                    "status": "failed",
                    "code": "exists",
                    "message": "已经存在该动作，是否覆盖？",
                }), 409

            write_json_atomic(file_path, payload)
            selectable = action_catalog.coerce_selectable(data.get("selectable"), True)
            self._action_catalog.upsert(
                file_stem, action_name, selectable=selectable
            )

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
                    "start_delay": start_delay,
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
            registry = self._action_catalog.load_registry()
            name_by_id = {}
            selectable_by_id = {}
            for item in registry.get("items", []):
                if not isinstance(item, dict):
                    continue
                aid = str(item.get("id") or "").strip()
                if not aid:
                    continue
                name_by_id[aid] = str(item.get("name") or aid).strip() or aid
                selectable_by_id[aid] = action_catalog.coerce_selectable(
                    item.get("selectable")
                )

            bundle = []
            for raw in raw_ids:
                action_id = action_catalog.sanitize_name(raw)
                if not action_id:
                    continue
                file_path = os.path.join(actions_dir, f"{action_id}.json")
                if not os.path.isfile(file_path):
                    continue
                try:
                    with open(file_path, "r", encoding="utf-8") as f:
                        content = json.load(f)
                except Exception:
                    continue
                try:
                    content, _ = self._normalize_action_group(content, f"{action_id}.json", preserve_raw=True)
                except ValueError:
                    continue
                bundle.append(
                    {
                        "id": action_id,
                        "name": name_by_id.get(action_id, action_id),
                        "selectable": selectable_by_id.get(action_id, True),
                        "content": content,
                    }
                )

            return jsonify({"status": "success", "items": bundle})
        except Exception as e:
            print(f"Action group export bundle failed: {e}")
            return jsonify({"status": "failed", "message": str(e), "items": []}), 500

    def action_group_import(self):
        try:
            default_selectable = True
            imported = []
            errors = []

            if request.content_type and "multipart/form-data" in request.content_type:
                default_selectable = action_catalog.coerce_selectable(
                    request.form.get("selectable"), True
                )
                files = request.files.getlist("files") or []
                for storage in files:
                    if not storage or not storage.filename:
                        continue
                    stem = os.path.splitext(os.path.basename(storage.filename))[0]
                    action_id = action_catalog.sanitize_name(stem)
                    if not action_id:
                        errors.append({"file": storage.filename, "message": "Invalid name"})
                        continue
                    try:
                        raw = storage.read()
                        content = json.loads(raw.decode("utf-8-sig"))
                    except Exception as parse_exc:
                        errors.append(
                            {"file": storage.filename, "message": str(parse_exc)}
                        )
                        continue
                    try:
                        display_name = action_id
                        if isinstance(content, dict):
                            display_name = str(content.get("name") or action_id).strip() or action_id
                        elif (
                            isinstance(content, list)
                            and content
                            and isinstance(content[0], dict)
                        ):
                            display_name = str(
                                content[0].get("action_name") or action_id
                            ).strip() or action_id
                        row = self._import_action_group_item(
                            action_id,
                            display_name,
                            content,
                            selectable=default_selectable,
                            allow_overwrite=True,
                        )
                        imported.append(row)
                    except FileExistsError as exists_exc:
                        errors.append({"id": action_id, "message": str(exists_exc)})
                    except Exception as item_exc:
                        errors.append({"id": action_id, "message": str(item_exc)})
            else:
                data = request.get_json(silent=True) or {}
                default_selectable = action_catalog.coerce_selectable(
                    data.get("selectable"), True
                )
                items = data.get("items") or []
                if not isinstance(items, list):
                    return jsonify({"status": "failed", "message": "Invalid items"}), 400
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    action_id = action_catalog.sanitize_name(
                        item.get("id") or item.get("name")
                    )
                    if not action_id:
                        errors.append({"message": "Invalid action id"})
                        continue
                    content = item.get("content")
                    selectable = action_catalog.coerce_selectable(
                        item.get("selectable"), default_selectable
                    )
                    display_name = str(item.get("name") or action_id).strip() or action_id
                    try:
                        row = self._import_action_group_item(
                            action_id,
                            display_name,
                            content,
                            selectable=selectable,
                            allow_overwrite=bool(item.get("overwrite", True)),
                        )
                        imported.append(row)
                    except FileExistsError as exists_exc:
                        errors.append({"id": action_id, "message": str(exists_exc)})
                    except Exception as item_exc:
                        errors.append({"id": action_id, "message": str(item_exc)})

            if imported:
                self.LoadActionGroup()

            status = "success" if imported else "failed"
            code = 200 if imported else 400
            return (
                jsonify(
                    {
                        "status": status,
                        "imported": imported,
                        "errors": errors,
                        "message": (
                            f"Imported {len(imported)} action group(s)"
                            if imported
                            else "No action groups imported"
                        ),
                    }
                ),
                code,
            )
        except Exception as e:
            print(f"Action group import failed: {e}")
            return jsonify({"status": "failed", "message": str(e)}), 500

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
            _, mag = self._resolve_action_group_slot_magos(request.args.get("slot"), "A")
            try:
                group, _ = self._normalize_action_group(payload, f"{normalized_id}.json", mag, preserve_raw=True)
                if isinstance(group, list):
                    group = {"frames": group}
            except ValueError as error:
                return jsonify({"status": "failed", "message": str(error)}), 422

            registry = self._action_catalog.load_registry()
            registry_items = registry.get("items") if isinstance(registry, dict) else []
            registry_item = next(
                (
                    item for item in registry_items
                    if isinstance(item, dict)
                    and str(item.get("id") or "").strip() == normalized_id
                ),
                None,
            )
            first_name = group.get("name") or group["frames"][0].get("action_name") or normalized_id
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
            registry = self._action_catalog.load_registry()
            registry_items = registry.get("items") if isinstance(registry, dict) else []
            if not isinstance(registry_items, list):
                registry_items = []
            registry_by_id = {
                str(item.get("id") or "").strip(): item
                for item in registry_items
                if isinstance(item, dict) and str(item.get("id") or "").strip()
            }
            actions_dir = self._persistent_actions_group_dir()
            files = [
                filename for filename in os.listdir(actions_dir)
                if filename.endswith(".json")
            ] if os.path.isdir(actions_dir) else []
            files.sort(
                key=lambda filename: os.path.getmtime(os.path.join(actions_dir, filename)),
                reverse=True,
            )

            normalized = []
            for filename in files:
                action_id = action_catalog.sanitize_name(filename[:-5])
                if not action_id:
                    continue
                registered = registry_by_id.get(action_id)
                display_name = str((registered or {}).get("name") or action_id).strip() or action_id
                if not registered:
                    try:
                        with open(os.path.join(actions_dir, filename), "r", encoding="utf-8") as f:
                            content = json.load(f)
                        if isinstance(content, list) and content and isinstance(content[0], dict):
                            display_name = str(content[0].get("action_name") or action_id).strip() or action_id
                    except Exception:
                        pass
                try:
                    modified_at = int(os.path.getmtime(os.path.join(actions_dir, filename)) * 1000)
                except OSError:
                    modified_at = 0
                normalized.append(
                    {
                        "id": action_id,
                        "name": display_name,
                        "created_at": modified_at,
                        "mtime": modified_at,
                        "factory": registered is None,
                        "deletable": registered is not None,
                        "selectable": action_catalog.coerce_selectable(
                            (registered or {}).get("selectable"), True
                        ),
                    }
                )

            return jsonify({"status": "success", "items": normalized})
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

            registry = self._action_catalog.load_registry()
            registry_ids = {
                str(item.get("id") or "").strip()
                for item in registry.get("items", [])
                if isinstance(item, dict)
            }

            action_file_path = os.path.join(
                self._persistent_actions_group_dir(), f"{normalized_id}.json"
            )
            if normalized_id not in registry_ids:
                if os.path.exists(action_file_path):
                    return (
                        jsonify(
                            {
                                "status": "failed",
                                "message": "Action group is read-only",
                            }
                        ),
                        403,
                    )
                return jsonify({"status": "failed", "message": "Action group not found"}), 404

            if os.path.exists(action_file_path):
                os.remove(action_file_path)

            self._remove_action_group_manifest_entry(normalized_id)
            self._action_catalog.remove(normalized_id)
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
                return (
                    jsonify(
                        {
                            "status": "failed",
                            "message": "labels must include at least one non-empty value for hans/hant/en",
                        }
                    ),
                    400,
                )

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

    # Inactive legacy action-file reader.
    # def load_data(self,file_path):
    #     try:
    #         data = []
    #         with open(file_path, 'r') as f:
    #             actions_data = json.load(f)
    #         for i, action_data in enumerate(actions_data):
    #             temps = {'joint_angles':action_data['joint_angles']}
    #             data.append(temps)
    #         return data
    #     except Exception as e:
    #         return None
