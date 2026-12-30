"""Blockly control-mode connect/disconnect ordering without BLE hardware."""

import asyncio
import unittest
from unittest.mock import patch

from HttpServer.myFlask import FlaskApp
from HttpServer.mylib.BLE import BLEController, BLEWorker, WRITE_UUID


class _FakeClient:
    def __init__(self, events, *, connected=True, write_error=None, hang_write=False):
        self.events = events
        self.is_connected = connected
        self.write_error = write_error
        self.hang_write = hang_write

    async def write_gatt_char(self, uuid, data):
        self.events.append(("write", uuid, bytes(data)))
        if self.write_error:
            raise self.write_error
        if self.hang_write:
            await asyncio.Event().wait()

    async def disconnect(self):
        self.events.append(("disconnect",))
        self.is_connected = False


def _controller(client, *, connected=True):
    with patch("HttpServer.mylib.BLE.MusicManager"):
        controller = BLEController()
    controller.client = client
    controller.is_connected = connected
    controller.CONTROL_MODE_WRITE_TIMEOUT_SEC = 0.01
    return controller


class _CompletedWrite:
    def __init__(self, error=None):
        self.error = error
        self.wait_timeouts = []

    def result(self, timeout=None):
        self.wait_timeouts.append(timeout)
        if self.error:
            raise self.error


class _ConnectWorker:
    def __init__(self, error=None):
        self.writes = []
        self.connected = True
        self.future = _CompletedWrite(error)

    def send_control_mode(self, mode):
        self.writes.append(bytes(BLEWorker.build_control_mode_frame(mode)))
        return self.future


class BlocklyModeConnectDisconnectTests(unittest.TestCase):
    def test_control_mode_frames_match_protocol(self):
        self.assertEqual(
            bytes(BLEWorker.build_control_mode_frame("blockly")).hex(),
            "aa55b802000d0a",
        )
        self.assertEqual(
            bytes(BLEWorker.build_control_mode_frame("llm")).hex(),
            "aa55b801000d0a",
        )

    def test_active_disconnect_writes_exit_before_gatt_disconnect(self):
        events = []
        client = _FakeClient(events)

        asyncio.run(_controller(client).disconnectBLE())

        self.assertEqual(events[0], ("write", WRITE_UUID, b"\xaaU\xb8\x01\x00\r\n"))
        self.assertEqual(events[1], ("disconnect",))
        self.assertLess(
            next(i for i, event in enumerate(events) if event[0] == "write"),
            next(i for i, event in enumerate(events) if event[0] == "disconnect"),
        )

    def test_connect_success_helper_writes_blockly_frame_from_real_builder(self):
        worker = _ConnectWorker()

        result = FlaskApp._send_blockly_mode_after_connect(worker, "A")

        self.assertTrue(result)
        self.assertEqual(worker.writes, [b"\xaaU\xb8\x02\x00\r\n"])
        self.assertEqual(worker.future.wait_timeouts, [2])

    def test_disconnected_disconnect_does_not_write_or_disconnect(self):
        events = []
        client = _FakeClient(events, connected=False)

        asyncio.run(_controller(client, connected=False).disconnectBLE())

        self.assertEqual(events, [])

    def test_exit_write_error_still_disconnects(self):
        events = []
        client = _FakeClient(events, write_error=RuntimeError("write failed"))

        asyncio.run(_controller(client).disconnectBLE())

        self.assertEqual([event[0] for event in events], ["write", "disconnect"])

    def test_exit_write_timeout_still_disconnects(self):
        events = []
        client = _FakeClient(events, hang_write=True)

        asyncio.run(_controller(client).disconnectBLE())

        self.assertEqual([event[0] for event in events], ["write", "disconnect"])

    def test_device_drop_callback_does_not_write_exit_frame(self):
        events = []
        controller = BLEController()
        controller.client = _FakeClient(events)
        controller.is_connected = True

        controller.on_disconnect(controller.client)

        self.assertFalse(controller.is_connected)
        self.assertEqual(events, [])

    def test_worker_disconnect_awaits_controller_directly(self):
        events = []

        class _Handle:
            is_connected = True

            async def disconnectBLE(self):
                events.append("disconnectBLE complete")

        worker = BLEWorker(_Handle(), loop=None)
        asyncio.run(worker.disconnect())

        self.assertEqual(events, ["disconnectBLE complete"])

    def test_connect_mode_write_failure_keeps_connection(self):
        worker = _ConnectWorker(RuntimeError("write failed"))

        result = FlaskApp._send_blockly_mode_after_connect(worker, "B")

        self.assertFalse(result)
        self.assertTrue(worker.connected)
        self.assertEqual(worker.writes, [b"\xaaU\xb8\x02\x00\r\n"])


if __name__ == "__main__":
    unittest.main()
