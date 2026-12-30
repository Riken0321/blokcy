import asyncio
import threading
import unittest
from unittest.mock import patch

from flask import Flask

from HttpServer.myFlask import FlaskApp
from HttpServer.mylib.BLE import BLEController, BLEWorker
from HttpServer.mylib.Magos import MagosRobot
from HttpServer.mylib.TaskManager import TaskManager


class RecordingClient:
    def __init__(self, block_first=False):
        self.frames = []
        self.entered = threading.Event()
        self.release = threading.Event()
        if not block_first:
            self.release.set()

    async def write_gatt_char(self, _uuid, data, *, response=False):
        self.frames.append(bytes(data))
        self.entered.set()
        await asyncio.to_thread(self.release.wait, 5)


class ResetBleWritesTests(unittest.TestCase):
    def setUp(self):
        self.loop = asyncio.new_event_loop()
        self.loop_thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.loop_thread.start()
        with patch("HttpServer.mylib.BLE.MusicManager"):
            self.controller = BLEController()
        self.worker = BLEWorker(self.controller, self.loop)
        self.manager = object.__new__(TaskManager)
        self.manager._init()
        self.robot = MagosRobot(self.worker, self.manager)
        self.server = FlaskApp.__new__(FlaskApp)
        self.server.task_manager = self.manager
        self.server._magos_by_slot = {"A": self.robot}
        self.app = Flask(__name__)
        self.app.add_url_rule("/reset", view_func=self.server.reset_robot, methods=["POST"])

    def tearDown(self):
        if self.controller.client:
            self.controller.client.release.set()
        self.manager.stop_task()
        self.robot._cancel_reset_torque_unlock()
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.loop_thread.join(3)
        self.loop.close()

    def test_reset_is_next_write_and_old_task_cannot_resume_after_restart(self):
        client = RecordingClient(block_first=True)
        self.controller.client = client
        self.controller.is_connected = True
        queued = threading.Event()
        submit_late = threading.Event()
        late_stopped = threading.Event()
        futures = []

        def performance():
            futures.append(self.worker.send_data(b"in-flight"))
            if not client.entered.wait(2):
                return
            futures.append(self.worker.send_data(b"queued-motion"))
            futures.append(self.worker.send_data(b"queued-music"))
            queued.set()
            if submit_late.wait(5):
                try:
                    self.worker.send_data(b"late-motion")
                except SystemExit:
                    late_stopped.set()
                    raise

        self.assertTrue(self.manager.start_task(performance))
        old_thread = self.manager.current_thread
        self.assertTrue(queued.wait(2))
        manual = self.worker.send_data(b"queued-manually")
        reserved = threading.Event()
        reserve_reset = self.controller.reserve_reset

        def signal_reservation():
            ticket = reserve_reset()
            reserved.set()
            return ticket

        response = []
        with patch.object(self.controller, "reserve_reset", side_effect=signal_reservation):
            reset_thread = threading.Thread(
                target=lambda: response.append(self.app.test_client().post("/reset")),
                daemon=True,
            )
            reset_thread.start()
            self.assertTrue(reserved.wait(2))
            self.assertFalse(self.manager.start_task(lambda: None))
            during_reset = self.worker.send_data(b"during-reset")
            client.release.set()
            reset_thread.join(6)

        self.assertFalse(reset_thread.is_alive())
        self.assertEqual(response[0].status_code, 200)
        self.assertEqual(response[0].json["reset_slots"], ["A"])
        self.robot._cancel_reset_torque_unlock()
        self.assertFalse(manual.result(2))
        self.assertFalse(during_reset.result(2))
        self.assertEqual([f.result(2) for f in futures], [True, False, False])
        self.assertEqual(client.frames[0], b"in-flight")
        self.assertEqual([f[:4] for f in client.frames[1:]], [
            b"\xaa\x55\x04\xff", b"\xaa\x55\x08\x01",
        ])
        self.assertEqual(list(client.frames[1][5:-2:6]), list(range(1, 11)))
        new_written = threading.Event()

        def new_performance():
            if self.worker.send_data(b"new-performance").result(2):
                new_written.set()

        self.assertTrue(self.manager.start_task(new_performance))
        submit_late.set()
        old_thread.join(2)
        self.assertTrue(late_stopped.is_set())
        self.assertTrue(new_written.wait(2))
        self.assertEqual(client.frames[-1], b"new-performance")

    def test_disconnected_reset_does_not_write_on_reconnect(self):
        response = self.app.test_client().post("/reset")
        self.assertEqual(response.status_code, 409)
        self.assertIn("A", response.json["skipped_slots"])
        client = RecordingClient()
        self.controller.client = client
        self.controller.is_connected = True
        self.assertTrue(self.worker.send_data(b"new-connection").result(2))
        self.assertEqual(client.frames, [b"new-connection"])

    def test_reset_waiting_for_write_is_bound_to_original_connection(self):
        old_client = RecordingClient(block_first=True)
        self.controller.client = old_client
        self.controller.is_connected = True
        active = self.worker.send_data(b"in-flight")
        self.assertTrue(old_client.entered.wait(2))

        reserve_reset = self.controller.reserve_reset
        reconnected = RecordingClient()

        def reconnect_after_reservation():
            ticket = reserve_reset()
            self.controller.client = reconnected
            old_client.release.set()
            return ticket

        with patch.object(self.controller, "reserve_reset", side_effect=reconnect_after_reservation):
            response = self.app.test_client().post("/reset")

        self.assertTrue(active.result(2))
        self.assertEqual(response.status_code, 500)
        self.assertEqual(old_client.frames, [b"in-flight"])
        self.assertEqual(reconnected.frames, [])
