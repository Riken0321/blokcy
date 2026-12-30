import json
from pathlib import Path

import pytest

from HttpServer.services.action_catalog import ActionGroupCatalog
from HttpServer.services.factory_actions import factory_action_data


def test_packaging_excludes_user_actions_and_their_labels_without_editing_source(tmp_path):
    http = tmp_path / "HttpServer"
    library = http / "actions_group"
    registry = http / "runtime/action_group_user_registry.json"
    manifest = http / "static/data.json"
    library.mkdir(parents=True)
    manifest.parent.mkdir()
    catalog = ActionGroupCatalog(library, registry, manifest)
    sample = Path(__file__).resolve().parents[1] / "HttpServer/actions_group/行礼.json"
    for key in ("行礼", "练习", "Reset"):
        group = json.loads(sample.read_bytes())
        group["name"] = key
        (library / f"{key}.json").write_text(json.dumps(group), encoding="utf-8")
    catalog.upsert("练习", "新建的用户动作", selectable=False)
    catalog.upsert("Reset", "复位")
    data = {
        "actions": [["新建的用户动作", "练习"], ["行禮", "行礼"], ["复位", "Reset"]],
        "action_map": {"行礼": {"en": "Bow"}, "练习": {"en": "Practice"}},
        "action_selectable": {"行礼": True, "练习": False, "Reset": True, "已删除": True},
        "music": [{"name": "原有音乐"}],
    }
    manifest.write_text(json.dumps(data), encoding="utf-8")
    before = {p: p.read_bytes() for p in http.rglob("*.json")}
    assets = factory_action_data(http, tmp_path / "work")
    assert [Path(p).name for p, folder in assets if folder == "HttpServer/actions_group"] == ["行礼.json"]
    staged, = [Path(p) for p, folder in assets if folder == "HttpServer/static"]
    assert json.loads(staged.read_bytes()) == {
        "actions": [["行禮", "行礼"]], "action_map": {"行礼": {"en": "Bow"}},
        "action_selectable": {"行礼": True}, "music": data["music"],
    }
    assert {p: p.read_bytes() for p in http.rglob("*.json")} == before


@pytest.mark.parametrize("text", [None, "{", "{}", '{"items":[{"name":"无ID"}]}'])
def test_build_cannot_treat_broken_registry_as_no_user_actions(tmp_path, text):
    library = tmp_path / "actions_group"
    library.mkdir()
    (library / "用户.json").write_bytes((Path(__file__).resolve().parents[1] / "HttpServer/actions_group/行礼.json").read_bytes())
    (tmp_path / "static").mkdir()
    (tmp_path / "static/data.json").write_text("{}", encoding="utf-8")
    if text is not None:
        (tmp_path / "runtime").mkdir()
        (tmp_path / "runtime/action_group_user_registry.json").write_text(text, encoding="utf-8")
    with pytest.raises((FileNotFoundError, ValueError)):
        factory_action_data(tmp_path, tmp_path / "work")
