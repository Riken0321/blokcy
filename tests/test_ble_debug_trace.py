import asyncio
import unittest
from unittest.mock import patch

from HttpServer.mylib import ble_debug
from HttpServer.mylib.BLE import BLEController


class Client:
    def __init__(self, error=False):
        self.error = error
        self.writes = []

    async def write_gatt_char(self, uuid, data):
        if self.error:
            raise RuntimeError("write failed")
        self.writes.append(bytes(data))


class DebugTraceTest(unittest.TestCase):
    def setUp(self):
        ble_debug.clear()
        with patch("HttpServer.mylib.BLE.MusicManager"):
            self.controller = BLEController(slot_id="B")
        self.controller.client = Client()
        self.controller.is_connected = True

    def test_write_success_failure_disconnect_and_redaction(self):
        frame = bytes.fromhex("AA 55 04 FF 06 01 04 E8 03 2C 01 0D 0A")
        asyncio.run(self.controller.send_data(frame, motion_candidate=True))
        self.controller.client.error = True
        with self.assertRaisesRegex(RuntimeError, "write failed"):
            asyncio.run(self.controller.send_data(frame, motion_candidate=True))
        self.controller.is_connected = False
        secret = b"\xaa\x55\xb3\xe3\x06secret\x0d\x0a"
        asyncio.run(self.controller.send_data(secret))
        events = ble_debug.snapshot()["events"]
        self.assertEqual([event["state"] for event in events], ["sending", "sent", "sending", "failed", "sending", "disconnected"])
        self.assertTrue(all(event["slot"] == "B" for event in events))
        self.assertEqual(events[1]["frame"], frame.hex(" ").upper())
        self.assertEqual(events[1]["servos"], [{"id": 1, "position": 1000, "speed": 300}])
        self.assertIsNone(events[-1]["frame"])
        self.assertNotIn("secret", str(events))
        self.assertNotIn(secret.hex(), str(events).lower())

    def test_unknown_chunks_and_mixed_frames_are_hidden(self):
        frame = bytes.fromhex("AA 55 04 FF 06 01 04 E8 03 2C 01 0D 0A")
        ble_debug.record("A", "sent", frame)
        ble_debug.record("B", "sent", b"\xaa\x55\x04\xff\x06\xb3\x04\x00\x00\x00\x00\x0d\x0a", True)
        self.assertTrue(all(event["frame"] is None for event in ble_debug.snapshot()["events"]))
        ble_debug.clear()
        self.assertEqual(ble_debug.snapshot()["events"], [])


if __name__ == "__main__":
    unittest.main()
