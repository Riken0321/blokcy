import asyncio
import json
import threading
import time
from types import SimpleNamespace

from flask import Flask

from HttpServer.myFlask import FlaskApp
from HttpServer.mylib import BLE, Magos, ble_notes
from HttpServer.mylib.TaskManager import TaskManager


def entry(number, name):
    return {"n": number, "name": name, "file": f"{number:02}_{name}.mp3"}


def report(seq, total, count, *entries):
    payload = json.dumps(
        {"seq": seq, "total": total, "count": count, "status": 0, "items": entries},
        ensure_ascii=False, separators=(",", ":"),
    ).encode()
    return b"\xaa\x55\xd2\x01" + bytes([len(payload)]) + payload + b"\x0d\x0a"


class SimulatedNoteGatt:
    def __init__(self, proactive_report=None):
        self.proactive_report = proactive_report
        self.writes = []
        self.is_connected = False
        self.queried = asyncio.Event()

    async def connect(self):
        self.is_connected = True
        self.connected_at = time.monotonic()

    async def start_notify(self, uuid, callback):
        assert uuid == BLE.NOTIFY_UUID
        self.notify = callback
        if self.proactive_report is not None:
            self.deliver(self.proactive_report)

    def deliver(self, data):
        self.notify(SimpleNamespace(uuid=BLE.NOTIFY_UUID), bytearray(data))

    async def disconnect(self):
        self.is_connected = False
        self.disconnected(self)

    async def write_gatt_char(self, uuid, data):
        assert uuid == BLE.WRITE_UUID
        frame = bytes(data)
        self.writes.append((time.monotonic() - self.connected_at, frame))
        if frame == ble_notes.QUERY_FRAME:
            self.queried.set()

    @property
    def query_times(self):
        return [t for t, frame in self.writes if frame == b"\xaa\x55\xd2\x02\x00\x0d\x0a"]

    @property
    def played(self):
        return [frame for _, frame in self.writes if frame.startswith(b"\xaa\x55\xd1")]


async def connect(controller, monkeypatch, gatt):
    def make_client(device, disconnected_callback):
        gatt.disconnected = disconnected_callback
        return gatt

    monkeypatch.setattr(BLE, "BleakClient", make_client)
    address = f"02:00:00:00:00:{ord(controller.slot_id):02X}"
    controller._scan_device_cache[address] = SimpleNamespace(name=controller.slot_id, address=address)
    assert await controller.connect_directly(target_address=address)


def test_eight_slots_connect_and_route_independently(monkeypatch, tmp_path):
    async def exercise():
        server = FlaskApp.__new__(FlaskApp)
        assert server._normalize_robot_slot("H", "") == "H"
        slots = tuple("ABCDEFGH")
        assert server.ROBOT_SLOTS == slots
        manager = TaskManager.__new__(TaskManager)
        manager._init()
        server.task_manager = manager
        server.slot_bindings = {}
        server._control_mode_lock = threading.Lock()
        server._control_mode_by_slot = {}
        monkeypatch.setattr(server, "_begin_music_sync_session", lambda **kwargs: None)
        server._magos_by_slot = {}
        gatts = {}
        addresses = {}
        for slot in slots:
            address = addresses[slot] = f"02:00:00:00:00:{ord(slot):02X}"
            controller = BLE.BLEController(data_json_path=str(tmp_path / "music.json"), slot_id=slot)
            controller._scan_device_cache[address] = SimpleNamespace(name=slot, address=address)
            worker = BLE.BLEWorker(controller, asyncio.get_running_loop())
            server._magos_by_slot[slot] = Magos.MagosRobot(worker, manager, slot_id=slot)
            gatts[address] = SimulatedNoteGatt(report(0, 1, 1, entry(8, "中音+哆（do）")))
        server.magos = server._magos_by_slot["A"]

        def make_client(device, disconnected_callback):
            gatt = gatts[device.address]
            gatt.disconnected = disconnected_callback
            return gatt

        monkeypatch.setattr(BLE, "BleakClient", make_client)
        app = Flask(__name__)
        app.add_url_rule("/BLE_Connect", view_func=server.BLE_Connect, methods=["POST"])
        app.add_url_rule("/BLE_Disconnect", view_func=server.BLE_Disconnect)
        app.add_url_rule("/api/status", view_func=server.robot_status)
        app.add_url_rule("/api/piano/play", view_func=server.play_piano_note, methods=["POST"])

        def connect_slot(slot):
            payload = {"address": addresses[slot]}
            if slot != "A":
                payload["slot"] = slot
            with app.test_client() as client:
                assert client.post("/BLE_Connect", json=payload).get_json() == ["True"]

        def verify_routing_and_disconnect():
            with app.test_client() as client:
                status = client.get("/api/status").get_json()
                connected = [(row["slot"], row["address"]) for row in status["slots"] if row["connected"]]
                assert connected == list(addresses.items())
                assert client.post("/BLE_Connect", json={"slot": "I", "address": addresses["H"]}).status_code == 400
                assert client.get("/BLE_Disconnect?slot=I").status_code == 400
                response = client.post("/api/piano/play", json={"slots": ["G", "H"], "note_id": 8})
                assert response.get_json() == {"ok": True, "sent": ["G", "H"]}
                frame = bytes.fromhex("AA 55 D1 01 01 08 0D 0A")
                frames = {slot: gatts[address].played for slot, address in addresses.items() if gatts[address].played}
                assert frames == {"G": [frame], "H": [frame]}
                assert client.get("/BLE_Disconnect?slot=H").get_json() == ["True"]
                status = client.get("/api/status").get_json()
                assert [row["slot"] for row in status["slots"] if row["connected"]] == list(slots[:-1])

        try:
            await asyncio.gather(*(asyncio.to_thread(connect_slot, slot) for slot in slots))
            await asyncio.to_thread(verify_routing_and_disconnect)
        finally:
            for gatt in gatts.values():
                if gatt.is_connected:
                    await gatt.disconnect()

    asyncio.run(exercise())


def test_notes_try_three_queries_within_five_seconds_and_accept_a_late_report(monkeypatch):
    async def exercise():
        controller = BLE.BLEController(slot_id="A")
        gatt = SimulatedNoteGatt()
        await connect(controller, monkeypatch, gatt)
        assert controller.note_list_pending
        await asyncio.sleep(ble_notes.QUERY_WINDOW_SECONDS + 0.05)
        assert len(gatt.query_times) == 3
        assert gatt.query_times == sorted(gatt.query_times)
        assert gatt.query_times[-1] < 5
        assert not controller.note_list_pending
        assert controller.note_list is None
        gatt.deliver(report(0, 1, 0))
        assert controller.note_list == ()
        await gatt.disconnect()
        assert controller.note_list is None

    asyncio.run(exercise())


def test_notes_reassemble_per_slot_and_play_one_chord_through_the_program_route(monkeypatch):
    async def exercise():
        manager = object.__new__(TaskManager)
        manager._init()
        server = FlaskApp.__new__(FlaskApp)
        server.task_manager = manager
        server.slot_bindings = {}
        server._control_mode_lock = threading.Lock()
        server._control_mode_by_slot = {}
        controllers = {slot: BLE.BLEController(slot_id=slot) for slot in "AB"}
        server._magos_by_slot = {
            slot: Magos.MagosRobot(BLE.BLEWorker(controller, asyncio.get_running_loop()), manager, slot_id=slot)
            for slot, controller in controllers.items()
        }
        app = Flask(__name__)
        app.add_url_rule("/RunPythonCode", view_func=server.RunPythonCode, methods=["POST"])
        app.add_url_rule("/api/status", view_func=server.robot_status)

        def run_program(code):
            with app.test_client() as client:
                assert client.post("/RunPythonCode", json={"code": code}).status_code == 200
                task = manager.current_thread
                if task is not None:
                    task.join(3)
                    assert not task.is_alive()
                return client.get("/api/status").get_json()

        note_a = entry(1, "低音+哆（do）")
        notes_b = [entry(3, "低音+咪（mi）"), entry(5, "低音+嗦（sol）"), entry(22, "超高音+哆（do）")]
        gatt_a = SimulatedNoteGatt(report(0, 1, 1, note_a))
        gatt_b = SimulatedNoteGatt()
        await connect(controllers["A"], monkeypatch, gatt_a)
        await connect(controllers["B"], monkeypatch, gatt_b)
        query_b = controllers["B"]._note_query_task
        await asyncio.wait_for(gatt_b.queried.wait(), timeout=2)

        first = report(0, 3, 3, notes_b[0])
        second = report(1, 3, 3, notes_b[1])
        third = report(2, 3, 3, notes_b[2])
        gatt_b.deliver(first + third + second)
        assert controllers["B"].note_list is None
        split = first.index("低".encode()) + 1
        gatt_b.deliver(first[:split])
        gatt_b.deliver(first[split:] + second + third)
        await asyncio.gather(query_b, return_exceptions=True)
        assert not gatt_a.query_times
        assert len(gatt_b.query_times) == 1

        status = await asyncio.to_thread(run_program, 'magos["B"].play_note([22, 3, 5])')
        assert status["status"] == "done"
        assert status["slots"][0]["note_list"] == [note_a]
        assert status["slots"][1]["note_list"] == notes_b
        assert not status["slots"][1]["note_list_pending"]
        assert gatt_a.played == []
        assert gatt_b.played == [bytes.fromhex("AA 55 D1 01 03 16 03 05 0D 0A")]

        status = await asyncio.to_thread(run_program, 'magos["A"].play_note([3])')
        assert status["status"] == "error"
        assert "机位 A 缺少音符 3" in status["motion_error"]
        assert gatt_a.played == []

        status = await asyncio.to_thread(run_program, 'magos["B"].play_note([22, None])')
        assert status["status"] == "error"
        assert "请选择每个和声的音符" in status["motion_error"]
        assert len(gatt_b.played) == 1

        await gatt_b.disconnect()
        replacement = SimulatedNoteGatt()
        await connect(controllers["B"], monkeypatch, replacement)
        gatt_b.deliver(first + second + third)
        assert controllers["B"].note_list is None
        assert controllers["A"].note_list == (note_a,)
        pending = controllers["B"]._note_query_task
        await replacement.disconnect()
        await asyncio.gather(pending, return_exceptions=True)
        assert not replacement.query_times
        assert not controllers["B"].note_list_pending

    asyncio.run(exercise())


def test_piano_route_sends_only_to_requested_robots_supporting_all_notes(monkeypatch):
    async def exercise():
        server = FlaskApp.__new__(FlaskApp)
        server.ROBOT_SLOTS = tuple("ABCDEF")
        controllers = {slot: BLE.BLEController(slot_id=slot) for slot in "AB"}
        server._magos_by_slot = {
            slot: Magos.MagosRobot(BLE.BLEWorker(controller, asyncio.get_running_loop()), slot_id=slot)
            for slot, controller in controllers.items()
        }
        app = Flask(__name__)
        app.add_url_rule("/api/piano/play", view_func=server.play_piano_note, methods=["POST"])

        def post_note(slots, **notes):
            with app.test_client() as client:
                response = client.post("/api/piano/play", json={"slots": slots, **notes})
                return response.status_code, response.get_json()

        shared = entry(3, "低音+咪（mi）")
        gatt_a = SimulatedNoteGatt(report(0, 1, 2, entry(1, "低音+哆（do）"), shared))
        gatt_b = SimulatedNoteGatt(
            report(0, 2, 3, shared, entry(5, "低音+嗦（sol）"))
            + report(1, 2, 3, entry(8, "中音+哆（do）"))
        )
        await connect(controllers["A"], monkeypatch, gatt_a)
        await connect(controllers["B"], monkeypatch, gatt_b)

        assert await asyncio.to_thread(post_note, ["B"], note_id=3) == (200, {"ok": True, "sent": ["B"]})
        frame3 = bytes.fromhex("AA 55 D1 01 01 03 0D 0A")
        assert not gatt_a.played
        assert gatt_b.played == [frame3]

        assert await asyncio.to_thread(post_note, ["A", "B"], note_id=3) == (
            200, {"ok": True, "sent": ["A", "B"]}
        )
        assert await asyncio.to_thread(post_note, ["A", "B"], note_id=5) == (
            200, {"ok": True, "sent": ["B"], "failed": ["A"]}
        )
        assert gatt_a.played == [frame3]
        assert gatt_b.played == [frame3, frame3, bytes.fromhex("AA 55 D1 01 01 05 0D 0A")]

        assert await asyncio.to_thread(post_note, ["B"], note_ids=[5, 3, 8]) == (
            200, {"ok": True, "sent": ["B"]}
        )
        assert await asyncio.to_thread(post_note, ["A", "B"], note_ids=[3, 1]) == (
            200, {"ok": True, "sent": ["A"], "failed": ["B"]}
        )
        assert (await asyncio.to_thread(post_note, ["B"], note_ids=[3, 1]))[0] == 409
        assert gatt_a.played == [frame3, bytes.fromhex("AA 55 D1 01 02 03 01 0D 0A")]
        assert gatt_b.played[-1] == bytes.fromhex("AA 55 D1 01 03 05 03 08 0D 0A")

        await gatt_b.disconnect()
        assert (await asyncio.to_thread(post_note, ["A", "B"], note_id=5))[0] == 409
        assert (await asyncio.to_thread(post_note, ["A", "A"], note_id=3))[0] == 400
        assert (await asyncio.to_thread(post_note, ["A"], note_id=True))[0] == 400
        assert (await asyncio.to_thread(post_note, ["A"], note_ids=[]))[0] == 400
        assert (await asyncio.to_thread(post_note, ["A"], note_ids=[3, None]))[0] == 400
        assert len(gatt_a.played) == 2
        assert len(gatt_b.played) == 4
        await gatt_a.disconnect()

    asyncio.run(exercise())
