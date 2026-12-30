"""Synchronize a frozen build's V2 actions with the writable action library."""

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from HttpServer.mylib.action_groups import validate_group
from HttpServer.services.action_catalog import ActionGroupCatalog, sanitize_name


def _backup(root, originals):
    directory = root / "action_backups"
    directory.mkdir(exist_ok=True)
    name = datetime.now().strftime("before-v2-%Y%m%d-%H%M%S-%f.zip")
    archive = directory / name
    with ZipFile(archive, "x", compression=ZIP_DEFLATED) as out:
        for path, data in originals.items():
            out.writestr(path.relative_to(root).as_posix(), data)
    with ZipFile(archive) as check:
        for path, data in originals.items():
            if check.read(path.relative_to(root).as_posix()) != data:
                raise OSError(f"动作库备份校验失败: {path.name}")
    return archive


def _user_copy_id(stem, reserved):
    number = 1
    while True:
        suffix = "（用户）" if number == 1 else f"（用户{number}）"
        candidate = sanitize_name(stem[:64 - len(suffix)] + suffix)
        if candidate.casefold() not in reserved:
            reserved.add(candidate.casefold())
            return candidate
        number += 1


def _encode(payload):
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


def _commit(root, changes, originals):
    # Stage both directions before changing any live file. Never replace a concurrent edit.
    with tempfile.TemporaryDirectory(dir=root, prefix=".actions-") as temp:
        stage = Path(temp)
        for i, (path, data) in enumerate(changes.items()):
            path.parent.mkdir(exist_ok=True)
            if data is not None:
                (stage / f"new{i}").write_bytes(data)
            if path in originals:
                (stage / f"old{i}").write_bytes(originals[path])
        applied = []
        try:
            for i, (path, data) in enumerate(changes.items()):
                if (path.read_bytes() if path.exists() else None) != originals.get(path):
                    raise OSError(f"动作文件已改变: {path.name}")
                if data is None:
                    path.unlink()
                else:
                    os.replace(stage / f"new{i}", path)
                applied.append((i, path))
        except OSError:
            for i, path in reversed(applied):
                if path in originals:
                    os.replace(stage / f"old{i}", path)
                else:
                    path.unlink(missing_ok=True)
            raise


def sync_factory_actions(bundled: Path, root: Path):
    """Archive legacy files on this PC, then install factory files and retain V2 users."""
    library = root / "actions_group"
    registry = root / "runtime" / "action_group_user_registry.json"
    manifest = root / "data.json"
    library.mkdir(parents=True, exist_ok=True)
    factory = {}
    for path in bundled.glob("*.json"):
        data = path.read_bytes()
        validate_group(json.loads(data), path.name)
        factory[path.stem.casefold()] = (path.name, data)
    if not factory:
        raise ValueError("出厂动作库为空")

    catalog = ActionGroupCatalog(library, registry, bundled.parent / "static" / "data.json")
    originals = {p: p.read_bytes() for p in library.glob("*.json") if p.is_file()}
    users = {}
    if registry.exists():
        originals[registry] = registry.read_bytes()
        users = {row["id"].casefold(): row for row in catalog.load_registry(strict=True)["items"]}
    reserved = set(factory) | set(users) | {p.stem.casefold() for p in originals}
    changes = {}
    reset_ids = set()
    kept = {}
    for path, data in originals.items():
        if path == registry:
            continue
        key = path.stem.casefold()
        item = users.get(key)
        group = None
        try:
            group = json.loads(data)
            validate_group(group, path.name)
        except ValueError:
            # Only remove legacy action documents. Unrelated JSON and damaged
            # V2 user files outside factory names are not upgrade targets.
            legacy = isinstance(group, list) or (
                isinstance(group, dict) and "frames" in group and group.get("version") in (None, 1)
            )
            if legacy or key in factory:
                changes[path] = None
                reset_ids.add(path.stem)
            elif item:
                kept[key] = item
            continue
        if item is None:
            continue
        if key in factory:
            new_id = _user_copy_id(path.stem, reserved)
            changes[library / f"{new_id}.json"] = _encode({**group, "name": new_id})
            item = {**item, "id": new_id, "name": new_id}
            reset_ids.add(path.stem)
        kept[key] = item

    for name, data in factory.values():
        dest = library / name
        if originals.get(dest) != data:
            changes[dest] = data
            reset_ids.add(dest.stem)
    if kept != users:
        changes[registry] = _encode({"items": [kept[k] for k in users if k in kept]})
    if not changes:
        return set()

    if changes.keys() & originals.keys():
        if manifest.is_file():
            originals[manifest] = manifest.read_bytes()
        archive = _backup(root, originals)
        print(f"[ActionGroup] backup: {archive}")
    _commit(root, changes, originals)
    return reset_ids
