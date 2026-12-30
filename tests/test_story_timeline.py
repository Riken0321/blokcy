import json
from types import SimpleNamespace

import pytest

from HttpServer.handlers.story_export import _export
from HttpServer.mylib.Magos import RESET_INITIAL_POSITIONS
from HttpServer.mylib.story_timeline import compile_timeline


def chain(*blocks):
    first = None
    for block in reversed(blocks):
        first = {**block, **({"next": {"block": first}} if first else {})}
    return first


def workspace(*blocks, extra=()):
    start = chain({"type": "magos_program_start"}, *blocks, {"type": "magos_program_end"})
    return {"blocks": {"languageVersion": 0, "blocks": [start, *extra]}}


def robot(kind, **fields):
    return {"type": kind, "fields": {"robotId": "A", **fields}}


def servo(joint, angle):
    return robot("ServoControl", servoIndex="magos." + joint, angle=angle)


def group(name):
    return robot("animations_start", actions_name=name)


def repeat(count, *blocks):
    return {"type": "controls_repeat_ext", "inputs": {
        "TIMES": {"block": {"type": "math_number", "fields": {"NUM": count}}},
        "DO": {"block": chain(*blocks)},
    }}


def v2(*steps, delay=0):
    return {"_comment": "MagosAction V2", "version": 2, "name": "测试", "music": "",
            "servo_ids": list(range(6)), "joint_angles_unit": "signed_degree",
            "start_delay_s": delay, "frame_buffer_s": 0.3,
            "frames": [{"joint_angles": pose, "speed": speed, "gap_after_s": gap, "emoji": emoji}
                       for pose, speed, gap, emoji in steps]}


def test_compiles_only_called_procedures_and_keeps_each_group_instance():
    call = {"type": "procedures_callnoreturn", "extraState": {"name": "动作"}}
    procedure = {"type": "procedures_defnoreturn", "fields": {"NAME": "动作"},
                 "inputs": {"STACK": {"block": group("伸展")}}}
    program = workspace(
        repeat(2, call), robot("magos_time", _time=0.02), call, group("收手"),
        extra=[procedure, group("未连接"), robot("magos_time", _time=60)],
    )
    groups = {
        "伸展": v2(([0] * 6, 300, 0.2, 3), ([-90] * 6, 470, 0.4, None)),
        "收手": v2(([0] * 6, 120, 0.7, 2), delay=0.3),
    }
    result = compile_timeline(program, groups)
    assert [c["t"] for c in result["cues"]] == [0, 0.5, 1.3, 1.8, 2.52, 3.02, 4.02]
    assert result["duration"] == 5.02
    assert result["strict"] == [
        {"t": 0, "key": "group:伸展", "emotion": 3},
        {"t": 1.3, "key": "group:伸展", "emotion": 3},
        {"t": 2.52, "key": "group:伸展", "emotion": 3},
        {"t": 4.02, "key": "group:收手", "emotion": 2},
    ]
    home = [392, 534, 572, 672, 453, 451] + [None] * 4
    assert result["cues"][0] == {
        "t": 0, "action_name": "伸展", "emotion": 3, "duration": 0.5, "speed": 300,
        "joint_angles_unit": "raw", "joint_angles": home,
    }
    assert result["cues"][-1]["joint_angles"] == home
    assert [c.get("speed") for c in result["cues"]] == [300, 470, 300, 470, 300, 470, 120]
    assert result["labels"] == {"group:伸展": "伸展", "group:收手": "收手"}


def test_servo_merging_preserves_repeated_writes_and_robot_calibration():
    program = workspace(
        servo("LeftShoulder", 21), servo("LeftArm", 19), servo("LeftHand", 30),
        servo("RightShoulder", 21), servo("RightArm", 19), servo("RightHand", 30),
        servo("LeftArm", 110), servo("RightArm", 110), robot("magos_time", _time=2),
        servo("RightArm", 110), servo("LeftArm", 110), servo("LeftArm", 110),
    )
    result = compile_timeline(program, {})
    cues = result["cues"]
    assert [(c["t"], c["duration"]) for c in cues] == [(0, 0.1), (0.1, 2), (2.1, 0.1), (2.2, 0)]
    assert cues[0]["joint_angles"] == [562, 333, 377, 502, 654, 647, None, None, None, None]
    assert cues[1]["joint_angles"] == [None, 591, None, None, 396] + [None] * 5
    assert result["strict"][1]["key"] == result["strict"][2]["key"]
    assert len(result["labels"]) == 3


def test_local_preview_track_does_not_become_device_music():
    choice = {"localPreview": "练习.mp3", "deviceName": "设备曲", "deviceSlot": "A", "active": "local"}
    program = workspace(robot("play_background_audio", background_audio_index=choice), servo("LeftArm", 90))
    assert compile_timeline(program, {}, simulation=True)["music"] == [
        {"t": 0, "value": "练习.mp3", "localPreview": True}
    ]
    assert compile_timeline(program, {})["music"] == []
    choice["active"] = "device"
    assert compile_timeline(program, {})["music"] == [{"t": 0, "value": "设备曲"}]
    choice["deviceSlot"] = "B"
    with pytest.raises(ValueError, match="当前设备"):
        compile_timeline(program, {})


def test_default_face_is_inherited_and_music_events_keep_time_and_original_name():
    program = workspace(
        robot("change_emoji", emoji_index="0"), robot("magos_time", _time=1),
        robot("play_background_audio", background_audio_index="2 mins demo for DOT coffee"),
        servo("Header", 90), servo("Base", 0), servo("Body", 180),
        robot("magos_time", _time=3), robot("stop_background_audio"),
    )
    result = compile_timeline(program, {})
    assert result["cues"][0] == {"t": 0, "emotion": 0}
    assert result["cues"][1]["joint_angles"] == [None] * 6 + [500, 460, 540, None]
    assert result["music"] == [{"t": 1, "value": "2 mins demo for DOT coffee"}, {"t": 4, "value": ""}]
    assert result["strictError"] == ""
    assert len(result["strict"]) == 1
    assert result["strict"][0]["emotion"] == 0


def test_standalone_emotion_has_no_invented_action():
    result = compile_timeline(workspace(
        robot("change_emoji", emoji_index="3"), servo("LeftHand", 90),
        robot("magos_time", _time=1), robot("change_emoji", emoji_index="1"),
    ), {})
    assert len(result["cues"]) == 2
    assert result["cues"][0]["emotion"] == 3
    assert result["cues"][1] == {"t": 1, "emotion": 1}
    assert len(result["strict"]) == 1
    assert result["strictError"]


def test_preview_and_export_preserve_music_switch_and_stop_times(tmp_path):
    server = SimpleNamespace(_persistent_actions_group_dir=lambda: tmp_path)
    program = workspace(
        servo("LeftArm", 90), robot("magos_time", _time=1),
        robot("play_background_audio", background_audio_index="甲"),
        robot("magos_time", _time=2), robot("stop_background_audio"),
        robot("magos_time", _time=0.5), robot("play_background_audio", background_audio_index="乙"),
        robot("magos_time", _time=1),
    )
    data = {"name": "示例", "workspace": program}
    simulation = _export({**data, "format": "simulation"}, server)
    events = [{"t": 1, "value": "甲"}, {"t": 3, "value": ""}, {"t": 3.5, "value": "乙"}]
    assert simulation["music"] == _export({**data, "format": "inspect"}, server)["music"] == events
    urls = {"甲": "https://example.test/1.mp3", "乙": "https://example.test/2.mp3"}
    row = _export({**data, "format": "full", "musicUrls": urls}, server)["tt_holy_story"][0]
    payload = json.loads(row["payload"])
    assert payload["value"] == urls["甲"]
    assert payload["music"] == [{"t": 1, "value": urls["甲"]}, {"t": 3, "value": ""}, {"t": 3.5, "value": urls["乙"]}]
    with pytest.raises(ValueError, match="一首音乐"):
        _export({**data, "format": "strict", "musicUrls": urls}, server)


def test_strict_music_link_never_embeds_local_paths(tmp_path):
    server = SimpleNamespace(_persistent_actions_group_dir=lambda: tmp_path,
                             _action_catalog=SimpleNamespace(registry_by_id=lambda: {}))
    data = {"name": "示例", "format": "strict", "workspace": workspace(
        robot("play_background_audio", background_audio_index="甲"), servo("LeftArm", 90))}
    for invalid in ({}, {"甲": "C:/music/song.mp3"}, {"甲": "/api/preview_music/audio"}):
        with pytest.raises(ValueError, match="音乐链接"):
            _export({**data, "musicUrls": invalid}, server)
    url = "https://example.test/song.mp3"
    row = _export({**data, "musicUrls": {"甲": url}}, server)["tt_holy_story"][0]
    assert json.loads(row["payload"])["value"] == url


def test_empty_program_is_rejected_and_face_alone_requires_full_export():
    with pytest.raises(ValueError):
        compile_timeline(workspace(robot("magos_time", _time=1)), {})
    face = compile_timeline(workspace(robot("change_emoji", emoji_index="0")), {})
    assert face["cues"] == [{"t": 0, "emotion": 0}]
    assert face["strict"] == []
    assert face["strictError"]


def test_skips_disabled_and_unselected_blocks_and_uses_shadow_count():
    loop = repeat(2, servo("RightArm", 90))
    times = loop["inputs"]["TIMES"]
    times["shadow"] = times.pop("block")
    branch = {"type": "controls_if", "inputs": {
        "IF0": {"block": {"type": "logic_boolean", "fields": {"BOOL": "FALSE"}}},
        "DO0": {"block": group("未执行")}, "ELSE": {"block": loop},
    }}
    result = compile_timeline(workspace({**group("禁用"), "disabledReasons": ["MANUALLY_DISABLED"]}, branch), {})
    assert [c["t"] for c in result["strict"]] == [0, 0.1]


@pytest.mark.parametrize("block", [
    {"id": "missing-type"},
    repeat(1000000, group("未执行")),
    repeat(100, repeat(200, robot("magos_time", _time=0.01))),
    {"type": "controls_if", "inputs": {"IF0": {"block": {"type": "magos_key_pressed"}}}},
    {"type": "controls_whileUntil"}, {"type": "parallel_wait_all"},
    {"type": "procedures_callnoreturn", "extraState": {"name": "缺失"}},
    group("找不到的动作"), servo("Unknown", 10), robot("magos_time", _time="nan"),
    robot("ServoControl", robotId="B", servoIndex="magos.LeftHand", angle=90),
])
def test_unrepresentable_program_does_not_return_a_partial_export(block):
    with pytest.raises(ValueError):
        compile_timeline(workspace(servo("RightHand", 30), block), {})


def test_recursive_function_is_rejected():
    call = {"type": "procedures_callnoreturn", "extraState": {"name": "循环"}}
    recursive = {"type": "procedures_defnoreturn", "fields": {"NAME": "循环"},
                 "inputs": {"STACK": {"block": call}}}
    with pytest.raises(ValueError):
        compile_timeline(workspace(call, extra=[recursive]), {})


def test_simulation_uses_workspace_clock_and_first_block_of_each_pose(tmp_path):
    server = SimpleNamespace(_persistent_actions_group_dir=lambda: tmp_path)
    first = {**servo("RightHand", 30), "id": "hand"}
    first["fields"]["robotId"] = "__none__"
    program = workspace(
        robot("change_emoji", emoji_index=2), robot("magos_time", _time=1),
        first, {**servo("LeftArm", 110), "id": "arm"},
        {**servo("LeftArm", 90), "id": "next"}, robot("magos_time", _time=2),
    )
    result = _export({"format": "simulation", "workspace": program}, server)
    assert result["duration"] == 3.1
    assert result["cues"][0]["action_name"] == "右手-60°、左臂20°"
    assert [(c["t"], c["duration"], c["blockId"], c["angles"]) for c in result["cues"]] == [
        (1, 0.1, "hand", [30, None, None, None, 110, None]),
        (1.1, 2, "next", [None, None, None, None, 90, None]),
    ]
    with pytest.raises(ValueError):
        _export({"format": "full", "name": "动作", "workspace": program}, server)


def test_expression_track_keeps_waits_without_generating_joint_positions():
    blink = {**robot("change_emoji", emoji_index="7"), "id": "blink"}
    wait = robot("magos_time", _time=1.25)
    program = workspace(blink, wait, blink, wait)
    result = compile_timeline(program, {}, simulation=True)
    assert result["duration"] == 2.5 and result["cues"] == []
    assert result["expressions"] == [
        {"t": 0, "emotion": 7, "blockId": "blink"},
        {"t": 1.25, "emotion": 7, "blockId": "blink"},
    ]
    assert compile_timeline(None, {}, simulation=True, block=blink)["expressions"] == result["expressions"][:1]
    exported = compile_timeline(program, {})
    assert "expressions" not in exported
    assert exported["cues"] == [{"t": 0, "emotion": 7}, {"t": 1.25, "emotion": 7}]


def test_group_expression_changes_keep_their_own_time_and_skip_duplicate_holds():
    source = {"伸展": v2(*[([0] * 6, 300, 0.2, index) for index in (3, 3, 1)])}
    result = compile_timeline(workspace(
        {**robot("change_emoji", emoji_index="0"), "id": "face"},
        robot("magos_time", _time=1), {**group("伸展"), "id": "group"},
    ), source, simulation=True)
    assert [cue["t"] for cue in result["cues"]] == [1, 1.5, 2]
    assert result["expressions"] == [
        {"t": 0, "emotion": 0, "blockId": "face"},
        {"t": 1, "emotion": 3, "blockId": "group"},
        {"t": 2, "emotion": 1, "blockId": "group"},
    ]


def test_simulation_of_detached_blocks_ignores_next_and_maps_v2_angles(tmp_path):
    server = SimpleNamespace(_persistent_actions_group_dir=lambda: tmp_path)
    action = v2(([-90, -90, -90, 0, 90, -90], 470, 0.1, None), ([90] * 6, 300, 0.3, None))
    (tmp_path / "伸展.json").write_text(json.dumps(action), encoding="utf-8")
    block = chain({**group("伸展"), "id": "stretch"}, group("未连接"))
    block["fields"]["robotId"] = "__none__"
    result = _export({"format": "simulation", "block": block}, server)
    assert result["duration"] == 1
    assert [(c["blockId"], c["angles"], c["speed"]) for c in result["cues"]] == [
        ("stretch", [0, 0, 0, 90, 180, 0], 470),
        ("stretch", [180] * 6, 300),
    ]
    single = {**servo("LeftShoulder", 21), "id": "shoulder"}
    cue, = _export({"format": "simulation", "block": single}, server)["cues"]
    assert cue["blockId"] == "shoulder" and cue["angles"] == [None] * 5 + [21]


def test_strict_custom_program_exports_six_raw_values_and_keeps_last_pose(tmp_path):
    server = SimpleNamespace(
        _persistent_actions_group_dir=lambda: tmp_path,
        _action_catalog=SimpleNamespace(registry_by_id=lambda: {}),
    )
    (tmp_path / "双手抱胸.json").write_text(json.dumps(
        v2(([-90] * 6, 470, 0.7, 2))
    ), encoding="utf-8")
    data = {
        "format": "strict", "name": "伸展", "words": [" 开始", "开始", "伸展"],
        "workspace": workspace(
            servo("LeftArm", 110), robot("magos_time", _time=2),
            group("双手抱胸"), servo("RightArm", 70), robot("magos_time", _time=2),
            servo("LeftArm", 135)
        ),
    }
    row = _export(data, server)["tt_holy_story"][0]
    assert json.loads(row["trigger_words"]) == ["开始", "伸展"]
    payload = json.loads(row["payload"])
    assert set(payload) == {"cues", "value", "action"}
    first, group_frame, third, last = payload["cues"]
    pose = RESET_INITIAL_POSITIONS[:6]
    pose[4] = 396
    assert first["servo"] == pose and first["emotion"] == 0
    assert group_frame == {"t": 2, "servo": [647, 279, 317, 417, 708, 706], "speed": 470, "emotion": 2}
    assert third["servo"] == [647, 477, 317, 417, 708, 706]
    assert last["servo"] == [647, 477, 317, 417, 326, 706]
    assert set(last) == {"t", "speed", "servo"}
    assert [c["t"] for c in payload["cues"]] == [0, 2, 3, 5]

    data["workspace"] = workspace(group("双手抱胸"))
    preset = _export(data, server)["tt_holy_story"][0]
    assert json.loads(preset["payload"])["cues"] == [{"t": 0, "action": 23, "emotion": 2}]

def test_servo_upload_expands_registered_group_and_keeps_music(tmp_path):
    server = SimpleNamespace(_persistent_actions_group_dir=lambda: tmp_path)
    pose = [647, 279, 317, 417, 708, 706]
    (tmp_path / "双手抱胸.json").write_text(json.dumps(
        v2(([-90] * 6, 470, 0.7, 2))
    ), encoding="utf-8")
    url = "https://example.test/audio.mp3"
    data = {
        "format": "servo", "name": "双手抱胸", "words": ["练习", " 开始 ", "练习"],
        "code": "blockly_" + "a" * 32, "musicUrls": {"甲": url},
        "workspace": workspace(robot("play_background_audio", background_audio_index="甲"),
                               group("双手抱胸"), robot("magos_time", _time=2)),
    }
    row, = _export(data, server)["tt_holy_story"]
    assert row["code"] == data["code"]
    assert row["trigger_words"] == ["练习", "开始"]
    assert row["is_enabled"] is True and row["is_holy_story"] is False
    assert row["payload"] == {
        "action": "music", "value": url, "duration": 3, "music": [{"t": 0, "value": url}],
        "cues": [{"t": 0, "servo": pose, "speed": 470, "emotion": 2}],
    }


@pytest.mark.parametrize("joint", ["Header", "Base", "Body"])
def test_preflight_blocks_unsupported_poses_before_audio_upload(tmp_path, joint):
    server = SimpleNamespace(_persistent_actions_group_dir=lambda: tmp_path)
    data = {"format": "inspect", "servo": True, "workspace": workspace(
        robot("play_background_audio", background_audio_index="甲"), servo(joint, 90))}
    with pytest.raises(ValueError, match="六轴格式无法表示"):
        _export(data, server)
