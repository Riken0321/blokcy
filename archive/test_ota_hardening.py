# -*- coding: utf-8 -*-
import asyncio
import os
import struct
import tempfile

from HttpServer.mylib import MagosOTA as MagosOTA_module
from HttpServer.mylib.MagosOTA import (
    ACK_SUCCESS,
    CMD_OTA_END,
    CMD_OTA_START,
    COMMAND_CHAR_UUID,
    FAILURE_NO_REBOOT,
    FAILURE_START_ACK,
    MagosOTAManager,
    RECV_FW_CHAR_UUID,
)


class _MockCharacteristic:
    def __init__(self, uuid):
        self.uuid = uuid


def _build_command_ack(cmd_id: int) -> bytes:
    return struct.pack("<H H", 3, cmd_id) + (b"\x00" * 14)


class FakeBLEController:
    def __init__(self, connected=True):
        self.ota_ack_event = None
        self.ota_ack_data = None
        self.ota_transfer_raw_progress = 0
        self.ota_status = "idle"
        self.pause_state = []
        self.is_connected = connected

    def set_battery_update_pause(self, paused, duration=0):
        self.pause_state.append((paused, duration))

    def notification_handler(self, characteristic, data):
        uuid_upper = str(characteristic.uuid).upper()
        if uuid_upper.startswith("00008020") or uuid_upper.startswith("00008022"):
            if self.ota_ack_event:
                self.ota_ack_data = bytes(data)
                self.ota_ack_event.set()


class FakeBleakClient:
    def __init__(self, end_mode="unreachable"):
        self._callbacks = {}
        self.write_log = []
        self.mtu_size = 247
        self.end_mode = end_mode  # unreachable | success

    async def start_notify(self, uuid, callback):
        self._callbacks[str(uuid).upper()] = callback

    async def stop_notify(self, uuid):
        self._callbacks.pop(str(uuid).upper(), None)

    def _emit_cmd_ack(self, cmd_id, delay=0.0):
        cb = self._callbacks.get(COMMAND_CHAR_UUID.upper())
        if not cb:
            return
        ack = bytearray(_build_command_ack(cmd_id))

        def _fire():
            cb(_MockCharacteristic(COMMAND_CHAR_UUID), ack)

        loop = asyncio.get_running_loop()
        if delay <= 0:
            _fire()
        else:
            loop.call_later(delay, _fire)

    async def write_gatt_char(self, uuid, data, response=False):
        uuid_upper = str(uuid).upper()
        packet = bytes(data)
        self.write_log.append((uuid_upper, packet))

        if uuid_upper == COMMAND_CHAR_UUID.upper():
            cmd_id = struct.unpack_from("<H", packet, 0)[0]
            if cmd_id == CMD_OTA_START:
                self._emit_cmd_ack(CMD_OTA_START, delay=0.0)
                return
            if cmd_id == CMD_OTA_END:
                if self.end_mode == "unreachable":
                    raise Exception(
                        f"Could not write value {packet!r} to characteristic 0015: Unreachable"
                    )
                self._emit_cmd_ack(CMD_OTA_END, delay=0.0)
                return

        if uuid_upper == RECV_FW_CHAR_UUID.upper():
            if len(packet) >= 3 and packet[2] == 0xFF:
                sector = struct.unpack_from("<H", packet, 0)[0]
                ack = struct.pack("<H H H", sector, ACK_SUCCESS, sector + 1)
                cb = self._callbacks.get(RECV_FW_CHAR_UUID.upper())
                if cb:
                    loop = asyncio.get_running_loop()
                    loop.call_later(
                        0.01,
                        cb,
                        _MockCharacteristic(RECV_FW_CHAR_UUID),
                        bytearray(ack),
                    )
            return


async def _make_ota(end_mode="unreachable", connected=True):
    tf = tempfile.NamedTemporaryFile(delete=False, suffix=".bin")
    tf.write(os.urandom(10_000))
    tf.close()
    firmware_path = tf.name

    client = FakeBleakClient(end_mode=end_mode)
    ctrl = FakeBLEController(connected=connected)
    ota = MagosOTAManager(client=client, file_path=firmware_path)
    ota.set_controller(ctrl)
    return ota, ctrl, client, firmware_path


async def test_end_unreachable_success():
    ota, ctrl, _, firmware_path = await _make_ota(end_mode="unreachable", connected=True)
    try:
        ok = await ota.start_ota()
        assert ok, "OTA should succeed when END is unreachable after full sectors"
        assert ctrl.ota_status == "done"
        assert ctrl.ota_transfer_raw_progress == 100
        print("[PASS] end_unreachable_success")
    finally:
        os.remove(firmware_path)


async def test_end_success_without_reboot_fails():
    original_wait = MagosOTA_module.OTA_REBOOT_WAIT_SEC
    MagosOTA_module.OTA_REBOOT_WAIT_SEC = 0.4
    ota, ctrl, _, firmware_path = await _make_ota(end_mode="success", connected=True)
    try:
        ok = await ota.start_ota()
        assert not ok, "OTA should fail when device stays connected after END"
        assert ctrl.ota_status == "error"
        assert ota.last_failure_reason == FAILURE_NO_REBOOT
        print("[PASS] end_success_without_reboot_fails")
    finally:
        MagosOTA_module.OTA_REBOOT_WAIT_SEC = original_wait
        os.remove(firmware_path)


async def test_start_ack_race():
    ota, ctrl, client, firmware_path = await _make_ota(end_mode="unreachable", connected=True)
    try:
        original_write = client.write_gatt_char

        async def write_with_instant_start_ack(uuid, data, response=False):
            uuid_upper = str(uuid).upper()
            if uuid_upper == COMMAND_CHAR_UUID.upper():
                cmd_id = struct.unpack_from("<H", bytes(data), 0)[0]
                if cmd_id == CMD_OTA_START:
                    client._emit_cmd_ack(CMD_OTA_START, delay=0.0)
            return await original_write(uuid, data, response=response)

        client.write_gatt_char = write_with_instant_start_ack
        ok = await ota.start_ota()
        assert ok
        print("[PASS] start_ack_race")
    finally:
        os.remove(firmware_path)


async def test_start_ack_missing_fails():
    ota, ctrl, client, firmware_path = await _make_ota(end_mode="unreachable", connected=True)
    try:
        original_write = client.write_gatt_char

        async def write_without_start_ack(uuid, data, response=False):
            uuid_upper = str(uuid).upper()
            packet = bytes(data)
            client.write_log.append((uuid_upper, packet))
            if uuid_upper == COMMAND_CHAR_UUID.upper():
                cmd_id = struct.unpack_from("<H", packet, 0)[0]
                if cmd_id == CMD_OTA_END:
                    raise Exception("Unreachable")
                return
            if uuid_upper == RECV_FW_CHAR_UUID.upper():
                if len(packet) >= 3 and packet[2] == 0xFF:
                    sector = struct.unpack_from("<H", packet, 0)[0]
                    ack = struct.pack("<H H H", sector, ACK_SUCCESS, sector + 1)
                    cb = client._callbacks.get(RECV_FW_CHAR_UUID.upper())
                    if cb:
                        loop = asyncio.get_running_loop()
                        loop.call_later(
                            0.01,
                            cb,
                            _MockCharacteristic(RECV_FW_CHAR_UUID),
                            bytearray(ack),
                        )
                return

        client.write_gatt_char = write_without_start_ack
        ok = await ota.start_ota()
        assert not ok
        assert ota.last_failure_reason == FAILURE_START_ACK
        print("[PASS] start_ack_missing_fails")
    finally:
        os.remove(firmware_path)


async def test_reset_clears_stale_ack():
    ota, ctrl, _, firmware_path = await _make_ota()
    try:
        ctrl.ota_ack_data = b"\x01\x02\x03"
        ota.ack_event.set()
        ota._reset_ota_ack_state()
        assert ota._consume_ack() is None
        assert not ota.ack_event.is_set()
        print("[PASS] reset_clears_stale_ack")
    finally:
        os.remove(firmware_path)


async def _run_all():
    await test_reset_clears_stale_ack()
    await test_start_ack_missing_fails()
    await test_start_ack_race()
    await test_end_success_without_reboot_fails()
    await test_end_unreachable_success()
    print("[PASS] all OTA hardening tests passed")


if __name__ == "__main__":
    asyncio.run(_run_all())
