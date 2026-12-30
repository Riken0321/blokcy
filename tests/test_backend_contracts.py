"""Compatibility checks at the Flask and Blockly boundaries, without BLE hardware."""

import io
import json
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from flask import Flask

from HttpServer.myFlask import FlaskApp
from HttpServer.mylib import BLE, ble_notes


@pytest.fixture
def server(tmp_path):
    server = FlaskApp.__new__(FlaskApp)
    server.app = Flask(__name__)
    server.current_dir = str(tmp_path / "app" / "server" / "HttpServer")
    server.actions_group_path = str(tmp_path / "actions_group")
    server._init_music_manifest_runtime()
    server._register_routes()
    server.slot_bindings = {"A": {"display_name": "Last A"}}
    server.task_manager = SimpleNamespace(status_code="idle", check_status=lambda: True)
    server._magos_by_slot = {}
    for slot in ("A", "H"):
        worker = Mock(ble_handle=SimpleNamespace(battery_val=120, voice_id="v"))
        worker.is_connected.return_value = slot == "H"
        server._magos_by_slot[slot] = SimpleNamespace(BLE_worker=worker, name=slot)
    server.magos = server._magos_by_slot["A"]
    return server


@pytest.mark.parametrize("connected", [True, 1], ids=["boolean", "numeric"])
def test_connect_keeps_the_slot_and_finishes_setup_after_a_write_timeout(server, monkeypatch, connected):
    worker = server._magos_by_slot["H"].BLE_worker
    worker.ble_handle.reset_battery_state = Mock()
    worker.set_speech_rate.return_value.result.side_effect = TimeoutError
    worker.DEV_BATTERY = 7
    worker.begin_sync = Mock()
    server._begin_music_sync_session = worker.begin_sync
    future = Mock()
    future.result.return_value = connected
    monkeypatch.setattr("asyncio.run_coroutine_threadsafe", lambda coro, loop: future)
    monkeypatch.setattr("time.sleep", lambda seconds: None)

    response = server.app.test_client().post(
        "/BLE_Connect", json={"slot": "h", "name": "Robot", "address": "aa:bb"}
    )
    assert response.get_json() == ["True"]
    assert server.slot_bindings["H"]["address"] == "AA:BB"
    assert server.slot_bindings["A"] == {"display_name": "Last A"}
    assert worker.mock_calls == [
        call.connect({"address": "aa:bb", "name": "Robot"}),
        call.send_control_mode("blockly"),
        call.send_control_mode().result(timeout=2),
        call.set_speech_rate(0),
        call.set_speech_rate().result(timeout=2),
        call.begin_sync(message="auto sync after connect", slot="H"),
        call.request_music_sync(),
        call.set_battery_display_mode(True),
        call.set_battery_display_mode().result(timeout=2),
        call.read_single(7),
    ]


def test_old_music_sync_timeout_cannot_overwrite_a_new_session(server, monkeypatch):
    monkeypatch.setattr("threading.Timer", Mock())
    server._init_music_sync_runtime()
    first = server._begin_music_sync_session(slot="H")
    current = server._begin_music_sync_session(slot="H")
    server._music_sync_watchdog_fire(first, "H")
    snapshot = server._get_music_sync_snapshot("H")
    assert snapshot["sync_session_id"] == current
    assert snapshot["sync_state"] == "syncing"
    server._music_sync_watchdog_fire(current, "H")
    assert server._get_music_sync_snapshot("H")["error"] == "music sync timeout"
    assert server._get_music_sync_snapshot("A")["sync_state"] == "idle"


def test_legacy_status_uses_a_for_details_even_when_only_h_is_online(server):
    client = server.app.test_client()
    for endpoint in ("/api/status", "/api/robot/status"):
        body = client.get(endpoint).get_json()
        assert body["connected"] is body["isConnected"] is body["any_connected"] is True
        assert body["device_name"] == body["connected_device"] == "Last A"
        assert body["voice_id"] is body["voiceId"] is None
        assert [slot["slot"] for slot in body["slots"] if slot["connected"]] == ["H"]
        assert body["slots"][-1]["voice_id"] == "v"
        assert body["slots"][-1]["battery"] == 100
        assert body["slots"][1]["battery"] is None


def test_music_delete_preserves_other_slots_and_reports_device_errors(server):
    server._save_music_manifest({
        "music": [{"name": "one"}],
        "music_by_slot": {"H": [
            {"name": "One.mp3"}, {"name": "one"}, {"url": "./static/two.mp3"},
            {"name": "keep"},
        ]},
    })
    delete = Mock(side_effect=[None, RuntimeError("write failed")])
    server._magos_by_slot["H"].delete_background_audio = delete
    response = server.app.test_client().post(
        "/api/delete_music", json={"slot": "h", "name": "ONE", "files_to_delete": ["two.mp3"]}
    )
    body = response.get_json()
    assert response.status_code == 200
    assert body["removed_count"] == 3
    assert body["device_deleted"] == ["One"]
    assert body["device_dispatch_errors"] == [{"name": "two", "error": "write failed"}]
    assert [call.args for call in delete.call_args_list] == [("One",), ("two",)]
    assert all(call.kwargs == {"wait_ack": False} for call in delete.call_args_list)
    manifest = server._load_music_manifest()
    assert manifest["music"] == [{"name": "one"}]
    assert manifest["music_by_slot"]["H"] == [{"name": "keep"}]


def test_mixed_action_upload_preserves_v2_and_error_order(server):
    from HttpServer.mylib.action_groups import PROTOCOL_COMMENT
    frames = {"_comment": PROTOCOL_COMMENT, "version": 2, "name": "Bow", "music": "",
              "joint_angles_unit": "signed_degree", "servo_ids": list(range(6)),
              "start_delay_s": 0, "frame_buffer_s": 0.3,
              "frames": [{"joint_angles": [0] * 6, "emoji": None, "speed": 300, "gap_after_s": 1}]}
    files = [
        (io.BytesIO(b"[]"), "empty.json"),
        (io.BytesIO(json.dumps(frames).encode("utf-8-sig")), "bow.json"),
        (io.BytesIO(b"{"), "broken.json"),
    ]
    client = server.app.test_client()
    result = client.post(
        "/api/action_group/import", data={"files": files, "selectable": "no"}
    ).get_json()
    assert result["imported"] == [{"id": "bow", "name": "Bow", "selectable": False}]
    assert result["errors"][0]["id"] == "empty"
    assert result["errors"][1]["file"] == "broken.json"
    export = client.post("/api/action_group/export_bundle", json={"ids": ["bow"]}).get_json()
    assert export["items"][0] == {**result["imported"][0], "content": frames}


def test_shortcut_and_parallel_branches_share_the_selected_robot_and_write_ticket(server):
    worker = Mock(spec=BLE.BLEWorker)
    worker.capture_write.return_value = object()
    robot = server._magos_by_slot["H"]
    robot.BLE_worker = worker
    robot.ticket = lambda: BLE.program_write_tickets.get()[worker]
    server.shortcut_repo = SimpleNamespace(
        get_item=lambda key: SimpleNamespace(
            execution_code="print(label, magos.name, magos['H'].ticket() is ticket)"
        )
    )
    runner = server._build_python_task_runner(
        "label = 'nested'\n"
        "ticket = magos['H'].ticket()\n"
        "magos_parallel_wait_all([lambda: shortcut_action_start('test')])",
        target_slots=["H"],
    )
    previous = BLE.program_write_tickets.get()
    assert runner() == "nested H True\n"
    assert runner() == "nested H True\n"
    assert BLE.program_write_tickets.get() is previous


def test_parallel_note_errors_reach_the_task_manager_and_release_write_tickets(server):
    server._magos_by_slot["H"].play = Mock(side_effect=ble_notes.NoteProtocolError("missing note"))
    runner = server._build_python_task_runner("magos_parallel_wait_all([magos['H'].play])")
    previous = BLE.program_write_tickets.get()
    with pytest.raises(ble_notes.NoteProtocolError, match="missing note"):
        runner()
    assert BLE.program_write_tickets.get() is previous
