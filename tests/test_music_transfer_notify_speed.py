"""Music upload characteristic capabilities and early-ACK behavior."""

import asyncio
import os
import tempfile
import time
import unittest

from HttpServer.mylib.MusicTransferManager import (
    MUSIC_CMD_CHAR_UUID,
    MUSIC_DATA_CHAR_UUID,
    MusicTransferManager,
    logger,
)


class _Characteristic:
    def __init__(self, uuid, properties, max_write_without_response_size=244):
        self.uuid = uuid
        self.properties = list(properties)
        self.max_write_without_response_size = max_write_without_response_size


class _Services:
    def __init__(self, data_properties, cmd_properties):
        self.characteristics = {
            MUSIC_DATA_CHAR_UUID.upper(): _Characteristic(
                MUSIC_DATA_CHAR_UUID, data_properties
            ),
            MUSIC_CMD_CHAR_UUID.upper(): _Characteristic(
                MUSIC_CMD_CHAR_UUID, cmd_properties
            ),
        }

    def get_characteristic(self, uuid):
        return self.characteristics.get(str(uuid).upper())


class _Controller:
    def __init__(self, client):
        self.client = client
        self.is_connected = True
        self.music_ack_event = None
        self.music_ack_data = None

    def notification_handler(self, characteristic, data):
        if self.music_ack_event is not None:
            self.music_ack_data = bytes(data)
            self.music_ack_event.set()


class _Client:
    def __init__(self, data_properties=None, cmd_properties=None):
        self.services = _Services(
            data_properties or ["write-without-response", "notify"],
            cmd_properties or ["write"],
        )
        self.mtu_size = 247
        self.notify_starts = []
        self.notify_stops = []
        self.data_writes = 0
        self.command_writes = 0
        self.controller = None

    async def start_notify(self, uuid, callback):
        self.notify_starts.append(str(uuid).upper())

    async def stop_notify(self, uuid):
        self.notify_stops.append(str(uuid).upper())

    async def write_gatt_char(self, uuid, data, response=False):
        uuid_upper = str(uuid).upper()
        packet = bytes(data)
        if uuid_upper == MUSIC_CMD_CHAR_UUID.upper():
            self.command_writes += 1
            return
        self.data_writes += 1
        if packet[2] == 0xFF and self.controller is not None:
            sector = int.from_bytes(packet[:2], "big")
            ack = b"\xaa\x55" + sector.to_bytes(2, "big") + b"\x00"
            self.controller.notification_handler(
                self.services.get_characteristic(MUSIC_DATA_CHAR_UUID), ack
            )


def _run_transfer(client, payload=b"x" * 700):
    manager = MusicTransferManager()
    controller = _Controller(client)
    client.controller = controller
    with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as handle:
        handle.write(payload)
        file_path = handle.name
    try:
        transfer_id = "test-transfer"
        manager._transfers[transfer_id] = {
            "transfer_id": transfer_id,
            "transfer_status": "queued",
            "created_at": time.time(),
            "updated_at": time.time(),
        }
        asyncio.run(
            manager._do_transfer(
                transfer_id, file_path, "notify_speed_test.mp3", controller
            )
        )
        return manager.get_status(transfer_id), client
    finally:
        os.remove(file_path)


class MusicTransferNotifySpeedTests(unittest.TestCase):
    def test_music_logger_does_not_duplicate_via_root_logger(self):
        self.assertFalse(logger.propagate)

    def test_capability_reader_normalizes_properties(self):
        manager = MusicTransferManager()
        client = _Client(data_properties=["WRITE_WITHOUT_RESPONSE", "Notify"])
        self.assertEqual(
            manager._get_characteristic_properties(client, MUSIC_DATA_CHAR_UUID),
            {"write-without-response", "notify"},
        )

    def test_notify_capability_accepts_notify(self):
        self.assertTrue(MusicTransferManager._supports_notify(["notify"]))

    def test_notify_capability_accepts_indicate(self):
        self.assertTrue(MusicTransferManager._supports_notify(["indicate"]))

    def test_notify_capability_rejects_write_only(self):
        self.assertFalse(MusicTransferManager._supports_notify(["write"]))

    def test_write_only_6020_is_not_subscribed_or_stopped(self):
        status, client = _run_transfer(_Client(cmd_properties=["write"]))
        self.assertEqual(status["transfer_status"], "done")
        self.assertEqual(client.notify_starts, [MUSIC_DATA_CHAR_UUID.upper()])
        self.assertEqual(client.notify_stops, [MUSIC_DATA_CHAR_UUID.upper()])

    def test_notify_capable_6020_is_optionally_subscribed_and_stopped(self):
        status, client = _run_transfer(_Client(cmd_properties=["write", "notify"]))
        self.assertEqual(status["transfer_status"], "done")
        self.assertEqual(
            client.notify_starts,
            [MUSIC_DATA_CHAR_UUID.upper(), MUSIC_CMD_CHAR_UUID.upper()],
        )
        self.assertEqual(client.notify_stops, client.notify_starts)

    def test_6021_without_notify_fails_fast_with_uuid_and_properties(self):
        started = time.perf_counter()
        status, client = _run_transfer(
            _Client(data_properties=["write-without-response"])
        )
        elapsed = time.perf_counter() - started
        self.assertEqual(status["transfer_status"], "error")
        self.assertIn(MUSIC_DATA_CHAR_UUID, status["error"])
        self.assertIn("write-without-response", status["error"])
        self.assertLess(elapsed, 1.0)
        self.assertEqual(client.notify_starts, [])

    def test_synchronous_final_write_ack_is_not_lost_or_retried(self):
        client = _Client()
        started = time.perf_counter()
        status, client = _run_transfer(client)
        elapsed = time.perf_counter() - started
        self.assertEqual(status["transfer_status"], "done")
        self.assertEqual(client.data_writes, 3)
        self.assertEqual(client.command_writes, 3)
        self.assertLess(elapsed, 1.0)


if __name__ == "__main__":
    unittest.main()
