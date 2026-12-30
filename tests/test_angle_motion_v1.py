import asyncio
import json
import threading
import time
from pathlib import Path
from struct import iter_unpack
from types import SimpleNamespace

import pytest
from flask import Flask

from HttpServer.myFlask import FlaskApp
from HttpServer.mylib import BLE, Magos, action_groups
from HttpServer.mylib.TaskManager import TaskManager


class SimulatedGatt:
    def __init__(self, *, read_positions=None, fail_motion=False):
        self.read_positions = read_positions
        self.fail_motion = fail_motion
        self.writes = []
        self.motion_written = threading.Event()
        self.battery_written = threading.Event()

    async def connect(self):
        return True

    async def start_notify(self, uuid, callback):
        assert uuid == BLE.NOTIFY_UUID
        self.notify = callback
        catalog = b'{"seq":0,"total":1,"count":0,"status":0,"items":[]}'
        frame = b"\xaa\x55\xd2\x01" + bytes([len(catalog)]) + catalog + b"\x0d\x0a"
        self.notify(SimpleNamespace(uuid=BLE.NOTIFY_UUID), bytearray(frame))

    async def disconnect(self):
        self.disconnected(self)

    async def write_gatt_char(self, uuid, data, *, response=False):
        assert uuid == BLE.WRITE_UUID
        frame = bytes(data)
        self.writes.append((time.monotonic(), frame))
        if frame[:4] == b"\xaa\x55\xb0\xfc":
            self.battery_written.set()
        if frame[:4] == b"\xaa\x55\x03\xff" and self.read_positions is not None:
            payload = b"".join(bytes((addr, 2)) + self.read_positions[addr - 1].to_bytes(2, "little") for addr in frame[5:-2])
            packet = b"\xaa\x55\x82\xff" + bytes([len(payload)]) + payload + b"\x0d\x0a"
            self.notify(SimpleNamespace(uuid=BLE.NOTIFY_UUID), bytearray(packet))
        if frame[:4] == b"\xaa\x55\x04\xff":
            self.motion_written.set()
            if self.fail_motion:
                raise OSError("GATT write failed")

    @property
    def raw_frames(self):
        return [frame for _, frame in self.writes if frame[:4] == b"\xaa\x55\x04\xff"]

    @property
    def angle_frames(self):
        return [frame for _, frame in self.writes if frame[:3] == b"\xaa\x55\x0b"]


@pytest.fixture
def rig(tmp_path, monkeypatch):
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    manager = object.__new__(TaskManager)
    manager._init()
    server = FlaskApp.__new__(FlaskApp)
    server._magos_by_slot = {}
    server._control_mode_lock = threading.Lock()
    server._control_mode_by_slot = {}
    server._music_manifest_lock = threading.RLock()
    server.task_manager = manager
    server.actions_group_path = str(tmp_path)
    server._persistent_user_registry_path = lambda: str(tmp_path / "runtime" / "registry.json")
    server._music_manifest_paths = lambda: [str(tmp_path / "runtime" / "manifest.json")]
    app = Flask(__name__)
    app.testing = True
    app.add_url_rule("/RunPythonCode", view_func=server.RunPythonCode, methods=["POST"])
    app.add_url_rule("/api/stop", view_func=server.stop_task, methods=["POST"])
    app.add_url_rule("/api/reset", view_func=server.reset_robot, methods=["POST"])
    app.add_url_rule("/api/robot/servo_speed", view_func=server.slot_servo_speed, methods=["GET", "POST"])
    app.add_url_rule("/api/robot/battery_display", view_func=server.set_battery_display, methods=["POST"])
    app.add_url_rule("/api/action_group/preview_servo", view_func=server.action_group_preview_servo, methods=["POST"])
    app.add_url_rule("/api/action_group/execute", view_func=server.action_group_execute, methods=["POST"])
    app.add_url_rule("/api/action_group/reset", view_func=server.action_group_reset, methods=["POST"])
    app.add_url_rule("/api/action_group/create", view_func=server.create_action_group, methods=["POST"])
    app.add_url_rule("/api/action_group/import", view_func=server.action_group_import, methods=["POST"])
    app.add_url_rule("/api/action_group/export_bundle", view_func=server.action_group_export_bundle, methods=["POST"])
    app.add_url_rule("/api/action_group/<action_id>", view_func=server.action_group_detail)
    monkeypatch.setattr(Magos, "resolve_actions_group_dir", lambda: str(tmp_path))
    speed = Magos.get_global_servo_speed_ui()
    Magos.set_global_servo_speed_ui(30)

    def make_client(device, disconnected_callback):
        device.gatt.disconnected = disconnected_callback
        return device.gatt

    monkeypatch.setattr(BLE, "BleakClient", make_client)

    def connect(slot, **options):
        if slot not in server._magos_by_slot:
            controller = BLE.BLEController(slot_id=slot)
            worker = BLE.BLEWorker(controller, loop)
            server._magos_by_slot[slot] = Magos.MagosRobot(worker, manager, slot_id=slot)
        controller = server._magos_by_slot[slot].BLE_worker.ble_handle
        previous = controller.client
        gatt = SimulatedGatt(**options)
        address = f"02:00:00:00:00:{ord(slot):02X}"
        device = SimpleNamespace(address=address, name=f"Test device {slot}", gatt=gatt)

        async def attach():
            if previous is not None:
                await previous.disconnect()
            controller._scan_device_cache[address] = device
            assert await controller.connect_directly(target_address=address)

        asyncio.run_coroutine_threadsafe(attach(), loop).result(5)
        return gatt

    def wait_for_task(timeout=6):
        running = manager.current_thread
        if running is not None:
            running.join(timeout)
            assert not running.is_alive()
        return manager.status_code

    yield SimpleNamespace(
        client=app.test_client(), connect=connect, task=manager,
        wait_for_task=wait_for_task, files=tmp_path,
    )
    manager.stop_task()
    Magos.set_global_servo_speed_ui(speed)
    for robot in server._magos_by_slot.values():
        robot._cancel_reset_torque_unlock()
    loop.call_soon_threadsafe(loop.stop)
    thread.join(3)
    loop.close()


def records(frame):
    assert frame[:4] == b"\xaa\x55\x04\xff"
    assert frame[-2:] == b"\x0d\x0a" and frame[4] == len(frame) - 7
    items = list(iter_unpack("<BBHH", frame[5:-2]))
    assert all(length == 4 for _, length, _, _ in items)
    return [(address, raw, speed) for address, _, raw, speed in items]


def run_code(rig, code):
    response = rig.client.post("/RunPythonCode", json={"code": code})
    assert response.status_code == 200, response.json


HOME = [392, 534, 572, 672, 453, 451]


def compact_frames(angles=(0, 90)):
    return {
        "_comment": action_groups.PROTOCOL_COMMENT, "version": 2, "name": "样板",
        "joint_angles_unit": "signed_degree", "servo_ids": list(range(6)),
        "music": "", "start_delay_s": 0, "frame_buffer_s": 0.3,
        "frames": [{"joint_angles": [angle] + [0] * 5, "speed": 300, "gap_after_s": 0.05,
                    "emoji": None} for angle in angles],
    }


def test_blockly_wire_values_and_workbench_preview(rig):
    gatt = rig.connect("A")
    run_code(rig, '\n'.join(f'magos["A"].set_robot_server(0, {degree})' for degree in (0, 90, 180)))
    assert rig.wait_for_task() == "done"
    assert gatt.angle_frames == []
    assert gatt.raw_frames[1] == bytes.fromhex("AA 55 04 FF 06 01 04 88 01 2C 01 0D 0A")
    assert [records(frame) for frame in gatt.raw_frames] == [[(1, raw, 300)] for raw in (647, 392, 137)]
    response = rig.client.post("/api/action_group/preview_servo", json={
        "slot": "A", "servos": {"left_shoulder": 0, "right_hand": 180},
    })
    assert response.status_code == 200
    assert records(gatt.raw_frames[-1]) == [(1, 137, 300), (6, 706, 300)]
    assert gatt.angle_frames == []


def test_robot_controls_use_only_the_requested_slot(rig):
    gatt_a = rig.connect("A")
    gatt_b = rig.connect("B")
    assert rig.client.post("/api/robot/servo_speed", json={"ui_speed": 67}).status_code == 400
    result = rig.client.post("/api/robot/servo_speed", json={"slot": "B", "ui_speed": 67})
    assert result.json == {"status": "success", "slot": "B", "ui_speed": 67, "actual_speed": 670}
    assert rig.client.get("/api/robot/servo_speed?slot=A").json["ui_speed"] == 30

    run_code(rig, 'magos["A"].set_robot_server(0, 90)\nmagos["B"].set_robot_server(0, 90)')
    assert rig.wait_for_task() == "done"
    assert records(gatt_a.raw_frames[-1]) == [(1, 392, 300)]
    assert records(gatt_b.raw_frames[-1]) == [(1, 392, 670)]

    action = compact_frames((-45,))
    action["frames"][0]["speed"] = 670
    action["slot"] = "B"
    assert rig.client.post("/api/action_group/execute", json=action).status_code == 200
    assert rig.wait_for_task() == "done"
    assert records(gatt_b.raw_frames[-1]) == list(zip(range(1, 7), [520] + HOME[1:], [670] * 6))

    battery = rig.client.post("/api/robot/battery_display", json={"slots": ["B"], "display_mode": 0})
    assert battery.json["target_slots"] == ["B"]
    assert battery.json["results"][0]["status"] == "success"
    assert gatt_b.battery_written.wait(3)
    assert not gatt_a.battery_written.is_set()
    assert bytes.fromhex("AA 55 B0 FC 01 00 0D 0A") in [frame for _, frame in gatt_b.writes]


def test_real_bow_action_converts_existing_angles_to_raw(rig):
    path = Path(__file__).resolve().parents[1] / "HttpServer/actions_group/行礼.json"
    (rig.files / path.name).write_bytes(path.read_bytes())
    gatt = rig.connect("A")
    run_code(rig, 'magos["A"].animations_start("行礼")')
    assert rig.wait_for_task(timeout=17) == "done"
    expected_poses = [
        [90, 90, 90, 90, 90, 90],
        [0, 14, 2, 37, 0, 164],
        [90, 90, 90, 90, 90, 90],
        [17, 0, 164, 7, 0, 0],
        [90, 90, 90, 90, 90, 90],
        [44, 5, 38, 33, 10, 43],
    ]
    clamp = Magos.MagosRobot.ServerClamp
    assert [records(frame) for frame in gatt.raw_frames] == [
        [(address, action_groups.angle_to_raw(degree, clamp[key]), 300)
         for address, (degree, key) in enumerate(zip(pose, action_groups.SERVO_CLAMP_KEYS), 1)]
        for pose in expected_poses
    ]
    assert all(len(frame) == 43 for frame in gatt.raw_frames)
    times = [timestamp for timestamp, frame in gatt.writes if frame in gatt.raw_frames]
    assert all(next_time - current >= 1.79 for current, next_time in zip(times, times[1:]))
    assert [frame[5] for _, frame in gatt.writes if frame[:4] == b"\xaa\x55\x09\xff"] == [0, 2, 0, 0, 0, 0]
    assert gatt.angle_frames == []


def test_workbench_executes_without_angle_capability(rig):
    gatt = rig.connect("A")
    action = compact_frames()
    action["frames"][0]["emoji"] = 0
    action["frames"][1]["joint_angles"] = [-90] * 6
    response = rig.client.post("/api/action_group/execute", json=action)
    assert response.status_code == 200
    assert rig.wait_for_task() == "done"
    assert gatt.angle_frames == []
    assert records(gatt.raw_frames[0]) == list(zip(range(1, 7), [392, 534, 572, 672, 453, 451], [300] * 6))
    assert records(gatt.raw_frames[1]) == list(zip(range(1, 7), [647, 279, 317, 417, 708, 706], [300] * 6))


def test_failed_raw_write_stops_the_action(rig):
    gatt = rig.connect("A", fail_motion=True)
    response = rig.client.post("/api/action_group/execute", json=compact_frames())
    assert response.status_code == 200
    assert rig.wait_for_task() == "error"
    assert "GATT write failed" in rig.task.motion_error
    assert [records(frame) for frame in gatt.raw_frames] == [list(zip(range(1, 7), HOME, [300] * 6))]
    assert gatt.angle_frames == []


def test_reset_replaces_pending_motion_and_sends_all_home_positions(rig):
    gatt = rig.connect("A")
    action = compact_frames()
    action["frames"][0]["gap_after_s"] = 1
    assert rig.client.post("/api/action_group/execute", json=action).status_code == 200
    assert gatt.motion_written.wait(2)
    result = rig.client.post("/api/reset")
    assert result.status_code == 200, result.json
    assert [records(frame) for frame in gatt.raw_frames] == [
        list(zip(range(1, 7), HOME, [300] * 6)),
        list(zip(range(1, 11), Magos.RESET_INITIAL_POSITIONS, [800] * 10)),
    ]
    assert [frame[2:4] for _, frame in gatt.writes] == [
        b"\x04\xff", b"\x04\xff", b"\x08\x01",
    ]


def test_stop_cancels_playback_while_waiting_for_the_next_frame(rig):
    gatt = rig.connect("A")
    action = compact_frames()
    action["frames"][0]["gap_after_s"] = 1
    assert rig.client.post("/api/action_group/execute", json=action).status_code == 200
    assert gatt.motion_written.wait(2)
    assert rig.client.post("/api/stop").json["status"] == "success"
    assert rig.wait_for_task() == "idle"
    assert len(gatt.raw_frames) == 1
    assert gatt.angle_frames == []


@pytest.mark.parametrize(("shoulder_raw", "verified"), [(531, True), (532, False)])
def test_workbench_reset_reports_the_sent_target_and_compares_live_readback(rig, shoulder_raw, verified):
    positions = list(Magos.RESET_INITIAL_POSITIONS)
    positions[2] = shoulder_raw
    gatt = rig.connect("A", read_positions=positions)
    result = rig.client.post("/api/action_group/reset", json={"slot": "A"})
    assert result.status_code == 200, result.json
    target = dict(zip(action_groups.SERVO_KEYS, (raw for _, raw, _ in records(gatt.raw_frames[0])[:6])))
    assert target == result.json["reset_targets_raw"]
    assert result.json["after_received_count"] == 10
    assert result.json["verified"] is verified
    assert result.json["after_servos"]["right_shoulder"] == 75
    assert result.json["after_servos_live"]["right_shoulder"] == (75 if verified else 76)
    assert gatt.angle_frames == []


def test_workbench_cache_retains_v2_endpoints_without_changing_detector():
    server = FlaskApp.__new__(FlaskApp)
    robot = Magos.MagosRobot(None)
    assert list(server._build_action_group_pose(robot).values()) == [90] * 6
    for degree in range(181):
        for i, key in enumerate(action_groups.SERVO_CLAMP_KEYS):
            robot.robotData.update_single_angle(action_groups.angle_to_raw(degree, robot.ServerClamp[key]), i)
        assert list(server._build_action_group_pose(robot).values()) == [degree] * 6
    assert robot.robotData.workbench_positions() == (137, 789, 827, 927, 198, 196)
    assert robot.robotData.extractCurrent_rawPos(0) == 260
    robot.robotData.update_single_angle(500, 6)
    assert robot.robotData.extractCurrent_rawPos(6) == 500
    assert list(server._build_action_group_pose(robot).values()) == [180] * 6


def test_reconnect_discards_old_program(rig):
    old = rig.connect("A")
    run_code(rig, 'magos["A"].set_robot_server(0, 90)\ntime.sleep(.5)\nmagos["A"].set_robot_server(0, 100)')
    assert old.motion_written.wait(2)

    new = rig.connect("A")
    assert rig.wait_for_task() == "error"
    assert "连接或任务已变更" in rig.task.motion_error
    assert new.writes == []
    run_code(rig, 'magos["A"].set_robot_server(0, 180)')
    assert rig.wait_for_task() == "done"
    assert len(old.raw_frames) == 1
    assert new.angle_frames == old.angle_frames == []
    assert [records(frame) for frame in new.raw_frames] == [[(1, 137, 300)]]


def test_parallel_blockly_branches_keep_slots_separate(rig):
    first = rig.connect("A")
    second = rig.connect("B")
    run_code(rig, """
def first_branch():
    magos["A"].set_robot_server(0, 15)
def second_branch():
    magos["B"].set_robot_server(5, 170, 80)
magos_parallel_wait_all([first_branch, second_branch])
""")
    assert rig.wait_for_task() == "done"
    assert first.angle_frames == second.angle_frames == []
    assert [records(frame) for frame in first.raw_frames] == [[(1, 605, 300)]]
    assert [records(frame) for frame in second.raw_frames] == [[(6, 224, 80)]]
    rejected = rig.client.post("/api/action_group/preview_servo", json={"slot": "C", "servo": "right_hand", "angle": 0})
    assert rejected.status_code == 409
    assert len(first.raw_frames) == len(second.raw_frames) == 1


def test_v2_round_trip_including_speed_80_and_emoji_zero(rig):
    gatt = rig.connect("A")
    obj = compact_frames((0,))
    obj.update(music="test.wav", start_delay_s=0.05)
    obj["frames"][0].update(joint_angles=[-28, -26, -49, -55, -41, -43], speed=80, emoji=0)
    response = rig.client.post("/api/action_group/import", json={
        "items": [{"id": "样板", "name": obj["name"], "content": obj}],
    })
    assert response.status_code == 200, response.json
    history = rig.client.get("/api/action_group/样板").json
    assert {k: history[k] for k in obj} == obj
    obj["name"] = "新样板"
    saved = rig.client.post("/api/action_group/create", json=obj)
    assert saved.status_code == 200, saved.json
    disk = json.loads((rig.files / "新样板.json").read_bytes())
    assert next(iter(disk)) == "_comment" and disk == obj
    exported = rig.client.post("/api/action_group/export_bundle", json={"ids": ["新样板"]}).json
    assert exported["items"][0]["content"] == disk
    assert rig.client.post("/api/action_group/execute", json=disk).status_code == 200
    assert rig.wait_for_task() == "done"
    assert [records(frame) for frame in gatt.raw_frames] == [
        list(zip(range(1, 7), [471, 460, 433, 516, 569, 573], [80] * 6))]
    assert [frame[5] for _, frame in gatt.writes if frame[:4] == bytes.fromhex("AA 55 09 FF")] == [0]


@pytest.mark.parametrize("old", [
    [{"joint_angles": [392] * 10, "duration": 1}],
    {"name": "旧", "joint_angles_unit": "degree", "frames": [{"joint_angles": [90] * 6}]},
    {**compact_frames(), "default_emoji": 0},
    {**compact_frames(), "version": 1},
])
def test_old_formats_rejected_before_writes(rig, old):
    gatt = rig.connect("A")
    file = rig.files / "旧.json"
    original = json.dumps(old).encode()
    file.write_bytes(original)
    assert rig.client.post("/api/action_group/import", json={"items": [{"id": "旧", "content": old}]}).status_code == 400
    assert rig.client.post("/api/action_group/create", json=old).status_code == 400
    assert rig.client.post("/api/action_group/execute", json=old).status_code == 400
    assert rig.client.post("/api/action_group/export_bundle", json={"ids": ["旧"]}).status_code == 422
    assert rig.client.get("/api/action_group/旧").status_code == 422
    assert file.read_bytes() == original and not gatt.writes


def test_welcome_plays_original_positions_through_blockly_and_workbench(rig):
    gatt = rig.connect("B")
    path = Path(__file__).resolve().parents[1] / "HttpServer/actions_group/欢迎.json"
    source = rig.files / path.name
    source.write_bytes(path.read_bytes())
    frames = json.loads(path.read_text(encoding="utf-8-sig"))["frames"]
    detail = rig.client.get("/api/action_group/欢迎?slot=B")
    assert detail.status_code == 200 and detail.json["frames"] == frames
    run_code(rig, 'magos["B"].animations_start("欢迎")')
    assert rig.wait_for_task() == "done"
    expected = [list(zip(range(1, 7), action_groups.frame_positions(frame, Magos.MagosRobot.ServerClamp), [300] * 6)) for frame in frames]
    assert [records(frame) for frame in gatt.raw_frames] == expected
    assert gatt.raw_frames[0][:5] == bytes.fromhex("AA 55 04 FF 24")

    playback = rig.client.post("/api/action_group/execute", json={**json.loads(source.read_bytes()), "slot": "B"})
    assert playback.status_code == 200 and rig.wait_for_task() == "done"
    assert [records(frame) for frame in gatt.raw_frames] == expected * 2
    assert gatt.angle_frames == []
    assert source.read_bytes() == path.read_bytes()


def test_invalid_last_frame_rejects_the_whole_action(rig):
    gatt = rig.connect("A")
    action = compact_frames()
    action["frames"][1]["joint_angles"][0] = 91
    (rig.files / "越界.json").write_text(json.dumps(action), encoding="utf-8")
    run_code(rig, 'magos["A"].animations_start("越界")')
    assert rig.wait_for_task() == "error"
    assert "第 2 帧 舵机 ID 0" in rig.task.motion_error
    assert gatt.writes == []


@pytest.mark.parametrize("patch", [
    {"speed": True}, {"emoji": False}, {"gap_after_s": 0}, {"duration": 1},
    {"joint_angles": [None] * 6}, {"joint_angles": [0] * 7}, {"action_name": "旧"},
])
def test_invalid_frame_fields(patch):
    group = compact_frames()
    group["frames"][-1].update(patch)
    with pytest.raises(ValueError):
        action_groups.validate_group(group)
