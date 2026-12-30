"""Build the EXE's action library without editing the developer's local library."""

import json
from pathlib import Path

from HttpServer.mylib.action_groups import validate_group
from HttpServer.services.action_catalog import ActionGroupCatalog, sanitize_name


def factory_action_data(http: Path, work: Path):
    """Select factory files by the same registration rule as the workbench."""
    library = http / "actions_group"
    registry = http / "runtime" / "action_group_user_registry.json"
    manifest = http / "static" / "data.json"
    catalog = ActionGroupCatalog(library, registry, manifest)
    candidates = sorted(library.glob("*.json"))
    users = {row["id"].casefold() for row in catalog.load_registry(strict=True)["items"]}
    factory = {}
    for path in candidates:
        if sanitize_name(path.stem).casefold() in users:
            continue
        group = validate_group(json.loads(path.read_bytes()), path.name)
        factory[path.stem] = group["name"]
    if not factory:
        raise ValueError("No factory actions to package")

    # Keep music and translations intact. Only the build copy receives the filtered index.
    data = json.loads(manifest.read_bytes())
    labels = {row[1]: row[0] for row in data.get("actions", []) if row[1] in factory}
    for key, name in factory.items():
        labels.setdefault(key, name)
    data["actions"] = [[name, key] for key, name in labels.items()]
    for field in ("action_map", "action_selectable"):
        data[field] = {k: v for k, v in data.get(field, {}).items() if k in factory}
    staged = work / "factory" / "data.json"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Packaging {len(factory)} factory actions, excluding {len(candidates) - len(factory)} user actions")
    return [(str(library / f"{key}.json"), "HttpServer/actions_group") for key in factory] + [
        (str(staged), "HttpServer/static")
    ]
