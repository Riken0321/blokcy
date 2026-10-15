"""B6 0x04 音色上报解析与帧格式。"""
import sys
import unittest
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from HttpServer.mylib.BLE import (
    BLEController,
    FOOTER,
    HEADER,
    decode_b6_voice_id_report,
)

VOICE_ID = "7481299960428888103"


def build_b6_voice_report_frame(voice_id: str) -> bytes:
    payload = voice_id.encode("utf-8")
    return bytes([0xAA, 0x55, 0xB6, 0x04, len(payload)]) + payload + bytes([0x0D, 0x0A])


def build_b6_music_sync_start_frame() -> bytes:
    return bytes([0xAA, 0x55, 0xB6, 0x04, 0x00, 0x0D, 0x0A])


def build_b6_tts_completion_frame(ok: int) -> bytes:
    return bytes([0xAA, 0x55, 0xB6, 0x05, 0x01, ok, 0x0D, 0x0A])


class DecodeB6VoiceReportTests(unittest.TestCase):
    def test_valid_voice_id_payload(self):
        self.assertEqual(decode_b6_voice_id_report(VOICE_ID.encode("utf-8")), VOICE_ID)

    def test_invalid_payload_returns_none(self):
        self.assertIsNone(decode_b6_voice_id_report(b"invalid"))
        self.assertIsNone(decode_b6_voice_id_report(b"123"))

    def test_voice_report_frame_layout(self):
        frame = build_b6_voice_report_frame(VOICE_ID)
        self.assertTrue(frame.startswith(HEADER))
        self.assertTrue(frame.endswith(FOOTER))
        self.assertEqual(frame[2], 0xB6)
        self.assertEqual(frame[3], 0x04)
        self.assertEqual(frame[4], 0x13)
        payload = frame[5:-2]
        self.assertEqual(decode_b6_voice_id_report(payload), VOICE_ID)

    def test_music_sync_start_frame_has_zero_payload(self):
        frame = build_b6_music_sync_start_frame()
        self.assertEqual(frame[4], 0x00)
        self.assertEqual(len(frame), 7)


class B6TtsCompletionTests(unittest.TestCase):
    class _Characteristic:
        uuid = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"

    def test_success_completion_sets_event_and_ok(self):
        controller = BLEController()
        controller.prepare_tts_completion()
        controller.notification_handler(
            self._Characteristic(), bytearray(build_b6_tts_completion_frame(1))
        )
        self.assertIs(controller.wait_tts_completion(0), True)

    def test_failure_completion_sets_event_and_false(self):
        controller = BLEController()
        controller.prepare_tts_completion()
        controller.notification_handler(
            self._Characteristic(), bytearray(build_b6_tts_completion_frame(0))
        )
        self.assertIs(controller.wait_tts_completion(0), False)


if __name__ == "__main__":
    unittest.main()
