import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from HttpServer.services import action_upgrade
from HttpServer.services.action_catalog import ActionGroupCatalog


@pytest.fixture
def library(tmp_path):
    bundle = tmp_path / "bundle/actions_group"
    root = tmp_path / "profile"
    active = root / "actions_group"
    bundle.mkdir(parents=True)
    active.mkdir(parents=True)
    sample = Path(__file__).resolve().parents[1] / "HttpServer/actions_group/行礼.json"
    (bundle / sample.name).write_bytes(sample.read_bytes())
    labels = tmp_path / "bundle/static/data.json"
    labels.parent.mkdir()
    labels.write_text(json.dumps({"action_map": {"行礼": {"en": "Bow"}}}))
    registry = root / "runtime/action_group_user_registry.json"
    return bundle, root, active, ActionGroupCatalog(active, registry, labels)


def test_upgrade_mixed_library_with_verified_local_backup(library):
    bundle, root, active, catalog = library
    (active / "行礼.json").write_text("[]")
    (active / "旧动作.json").write_text('{"frames":[],"start_delay":1}')
    (active / "旧编号.json").write_text('[{"servo":[1,2,3]}]')
    (active / "保留.json").write_bytes((bundle / "行礼.json").read_bytes())
    (active / "readme.txt").write_text("note")
    catalog.upsert("行礼", "曾经重名")
    catalog.upsert("旧动作", "旧动作")
    catalog.upsert("保留", "保留", selectable=False)
    manifest = {"music": ["demo"], "actions": [["旧名", "行礼"]],
                "action_map": {"行礼": {"en": "Old"}, "旧动作": {}, "旧编号": {}}}
    (root / "data.json").write_text(json.dumps(manifest))
    before = {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*.json")}
    changed = action_upgrade.sync_factory_actions(bundle, root)
    assert changed == {"行礼", "旧动作", "旧编号"}
    assert (active / "行礼.json").read_bytes() == (bundle / "行礼.json").read_bytes()
    assert (active / "保留.json").read_bytes() == before["actions_group/保留.json"]
    assert (active / "readme.txt").read_text() == "note"
    assert {r["id"]: r["factory"] for r in catalog.list_actions()} == {"行礼": True, "保留": False}
    payload = catalog.rebuild_manifest(lambda: manifest, changed)
    assert payload["action_selectable"] == {"行礼": True, "保留": False}
    assert payload["music"] == ["demo"]
    assert ["行礼", "行礼"] in payload["actions"]
    assert set(payload["action_map"]) == {"保留", "行礼"}
    assert payload["action_map"]["行礼"]["en"] == "Bow"
    archive, = (root / "action_backups").glob("*.zip")
    with ZipFile(archive) as old:
        assert {key: old.read(key) for key in old.namelist()} == before
    assert not action_upgrade.sync_factory_actions(bundle, root)
    assert list(archive.parent.iterdir()) == [archive]


def test_user_v2_name_collision_and_restart(library):
    bundle, root, active, catalog = library
    factory = (bundle / "行礼.json").read_bytes()
    user = dict(json.loads(factory), start_delay_s=45)
    (active / "行礼.json").write_text(json.dumps(user))
    (active / "行礼（用户）.json").write_bytes(factory)
    catalog.upsert("行礼", "行礼", selectable=False)
    catalog.upsert("行礼（用户）", "行礼（用户）")
    action_upgrade.sync_factory_actions(bundle, root)
    assert (active / "行礼.json").read_bytes() == factory
    assert (active / "行礼（用户）.json").read_bytes() == factory
    assert json.loads((active / "行礼（用户2）.json").read_bytes()) == dict(user, name="行礼（用户2）")
    assert catalog.registry_by_id()["行礼（用户2）"]["selectable"] is False
    (active / "后来创建.json").write_bytes(factory)
    catalog.upsert("后来创建", "后来创建")
    assert not action_upgrade.sync_factory_actions(bundle, root)
    assert len(catalog.list_actions()) == 4


def test_fresh_profile_and_updated_factory(library):
    bundle, root, active, _ = library
    assert action_upgrade.sync_factory_actions(bundle, root) == {"行礼"}
    assert not (root / "action_backups").exists()
    updated = dict(json.loads((bundle / "行礼.json").read_bytes()), start_delay_s=66)
    (bundle / "行礼.json").write_text(json.dumps(updated))
    assert action_upgrade.sync_factory_actions(bundle, root) == {"行礼"}
    assert json.loads((active / "行礼.json").read_bytes()) == updated


@pytest.mark.parametrize("failure", ["backup", "replace"])
def test_upgrade_does_not_lose_originals_on_failure(library, monkeypatch, failure):
    bundle, root, active, catalog = library
    (active / "行礼.json").write_text("[]")
    (active / "旧动作.json").write_text("[]")
    catalog.upsert("旧动作", "旧动作")
    replace = action_upgrade.os.replace

    def fail(*args):
        raise OSError("blocked")

    def replace_except_registry(src, dst):
        if Path(dst).name == "action_group_user_registry.json":
            fail()
        replace(src, dst)

    if failure == "backup":
        monkeypatch.setattr(action_upgrade, "_backup", fail)
    else:
        monkeypatch.setattr(action_upgrade.os, "replace", replace_except_registry)
    with pytest.raises(OSError, match="blocked"):
        action_upgrade.sync_factory_actions(bundle, root)
    assert (active / "行礼.json").read_text() == (active / "旧动作.json").read_text() == "[]"
    assert "旧动作" in catalog.registry_by_id()
