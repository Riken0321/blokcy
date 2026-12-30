"""TTS 单次整段下发回归（u16 LE Len，≤1024；多 GATT 片时片间 pace）。"""
import asyncio
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from HttpServer.mylib.BLE import BLEController, BLEWorker  # noqa: E402
from HttpServer.mylib.Magos import (  # noqa: E402
    TTS_MAX_UTF8,
    MagosRobot,
    _split_tts_utf8_chunks,
    _truncate_utf8_bytes,
    _tts_frame_preview_hex,
    _tts_playback_timeout_sec,
)


class TtsFramePreviewTests(unittest.TestCase):
    def test_short_payload_uses_u16_le_len(self):
        payload = "你好".encode("utf-8")
        preview = _tts_frame_preview_hex(payload)
        self.assertTrue(preview.startswith("aa5502b1"))
        self.assertTrue(preview.endswith("0d0a"))
        # Len u16 LE right after B1
        self.assertEqual(preview[8:12], f"{len(payload):02x}00")

    def test_over_255_still_frames_once(self):
        payload = b"a" * 333
        preview = _tts_frame_preview_hex(payload)
        self.assertTrue(preview.startswith("aa5502b1"))
        self.assertEqual(preview[8:12], "4d01")  # 333 = 0x014D LE
        self.assertTrue(preview.endswith("0d0a"))

    def test_over_1024_marks_na(self):
        payload = b"a" * (TTS_MAX_UTF8 + 1)
        self.assertIn("N/A", _tts_frame_preview_hex(payload))
        self.assertIn(str(TTS_MAX_UTF8 + 1), _tts_frame_preview_hex(payload))


class TruncateUtf8Tests(unittest.TestCase):
    def test_truncate_on_char_boundary(self):
        raw = ("中" * 400).encode("utf-8")  # 1200 bytes
        out, truncated = _truncate_utf8_bytes(raw, TTS_MAX_UTF8)
        self.assertTrue(truncated)
        self.assertLessEqual(len(out), TTS_MAX_UTF8)
        # 1024 非 3 倍数，字符边界截断后为 1023
        self.assertEqual(len(out), 1023)
        out.decode("utf-8")


class PlayAudioSingleSendTests(unittest.TestCase):
    def test_traditional_text_sends_simplified_utf8(self):
        ble = MagicMock()
        ble.write_tts.return_value = MagicMock()
        robot = MagosRobot(ble, MagicMock(), slot_id="A")

        robot.play_audio("請連接網路")

        self.assertEqual(
            ble.write_tts.call_args.args[0], "请连接网络".encode("utf-8")
        )

    def test_simplified_text_bytes_are_unchanged(self):
        ble = MagicMock()
        ble.write_tts.return_value = MagicMock()
        robot = MagosRobot(ble, MagicMock(), slot_id="A")

        robot.play_audio("你好")

        self.assertEqual(ble.write_tts.call_args.args[0], "你好".encode("utf-8"))

    def test_hundred_chars_sends_one_write_tts(self):
        ble = MagicMock()
        fut = MagicMock()
        ble.write_tts.return_value = fut
        task_mgr = MagicMock()

        text = "中" * 100
        robot = MagosRobot(ble, task_mgr, slot_id="B")
        robot.play_audio(text)

        self.assertEqual(ble.write_tts.call_count, 1)
        ble.write_single.assert_not_called()
        (payload,) = ble.write_tts.call_args.args
        self.assertEqual(payload, text.encode("utf-8"))
        fut.result.assert_called_once()
        task_mgr.smart_sleep.assert_not_called()

    def test_long_333_bytes_one_write_tts(self):
        ble = MagicMock()
        fut = MagicMock()
        ble.write_tts.return_value = fut

        payload_text = "a" * 333
        robot = MagosRobot(ble, MagicMock(), slot_id="A")
        robot.play_audio(payload_text)

        self.assertEqual(ble.write_tts.call_count, 1)
        (payload,) = ble.write_tts.call_args.args
        self.assertEqual(len(payload), 333)

    def test_over_1024_chunks_relay_complete(self):
        ble = MagicMock()
        fut = MagicMock()
        ble.write_tts.return_value = fut
        ble.wait_tts_completion.return_value = True

        text = "中" * 400  # 1200 bytes
        robot = MagosRobot(ble, MagicMock(), slot_id="A")
        robot.play_audio(text)

        self.assertGreaterEqual(ble.write_tts.call_count, 2)
        payloads = [call.args[0] for call in ble.write_tts.call_args_list]
        for payload in payloads:
            self.assertLessEqual(len(payload), TTS_MAX_UTF8)
            payload.decode("utf-8")
        self.assertEqual(b"".join(payloads), text.encode("utf-8"))

    def test_short_text_one_write(self):
        ble = MagicMock()
        fut = MagicMock()
        ble.write_tts.return_value = fut
        task_mgr = MagicMock()

        robot = MagosRobot(ble, task_mgr, slot_id="A")
        robot.play_audio("你好")

        self.assertEqual(ble.write_tts.call_count, 1)
        self.assertEqual(ble.write_tts.call_args.args[0], "你好".encode("utf-8"))
        task_mgr.smart_sleep.assert_not_called()

    def test_empty_and_none_skip_write(self):
        ble = MagicMock()
        robot = MagosRobot(ble, MagicMock(), slot_id="A")
        robot.play_audio("")
        robot.play_audio(None)
        ble.write_tts.assert_not_called()

    def test_no_ble_worker_skips_write(self):
        robot = MagosRobot(None, MagicMock(), slot_id="A")
        robot.play_audio("你好")  # should not raise

    def test_logs_tx_details(self):
        ble = MagicMock()
        ble.write_tts.return_value = MagicMock()
        robot = MagosRobot(ble, MagicMock(), slot_id="C")
        with patch("builtins.print") as mock_print:
            robot.play_audio("测")
        lines = []
        for c in mock_print.call_args_list:
            lines.append(str(c.args[0]) if c.args else "")
            self.assertIs(c.kwargs.get("file"), sys.stderr)
            self.assertTrue(c.kwargs.get("flush"))
        joined = " ".join(lines)
        self.assertIn("[TTS_TX]", joined)
        self.assertIn("slot=C", joined)
        self.assertIn("utf8_bytes=", joined)
        self.assertIn("hex=", joined)
        self.assertIn("frame=", joined)
        self.assertIn("result=ok", joined)


class TtsRelayTests(unittest.TestCase):
    def test_2048_plus_bytes_split_on_utf8_boundaries(self):
        text = "中" * 800  # 2400 bytes
        chunks = _split_tts_utf8_chunks(text)
        self.assertGreaterEqual(len(chunks), 3)
        self.assertEqual(b"".join(chunks), text.encode("utf-8"))
        for chunk in chunks:
            self.assertLessEqual(len(chunk), TTS_MAX_UTF8)
            chunk.decode("utf-8")

    def test_sentence_punctuation_precedes_comma(self):
        text = ("甲" * 300) + "，" + ("乙" * 30) + "。" + ("丙" * 100)
        chunks = _split_tts_utf8_chunks(text)
        self.assertTrue(chunks[0].decode("utf-8").endswith("。"))
        self.assertEqual(b"".join(chunks), text.encode("utf-8"))

    def test_comma_is_fallback_cut(self):
        text = ("甲" * 300) + "，" + ("乙" * 100)
        chunks = _split_tts_utf8_chunks(text)
        self.assertTrue(chunks[0].decode("utf-8").endswith("，"))
        self.assertEqual(b"".join(chunks), text.encode("utf-8"))

    def test_single_chunk_does_not_wait_for_completion(self):
        ble = MagicMock()
        ble.write_tts.return_value = MagicMock()
        robot = MagosRobot(ble, MagicMock(), slot_id="A")
        robot.play_audio("短文本")
        self.assertEqual(ble.write_tts.call_count, 1)
        ble.prepare_tts_completion.assert_not_called()
        ble.wait_tts_completion.assert_not_called()

    def test_completion_timeout_abandons_remaining_chunks(self):
        ble = MagicMock()
        ble.write_tts.return_value = MagicMock()
        ble.wait_tts_completion.return_value = None
        text = "中" * 800  # 2400 bytes, at least three chunks
        robot = MagosRobot(ble, MagicMock(), slot_id="A")
        with patch("builtins.print") as mock_print:
            robot.play_audio(text)

        self.assertEqual(ble.write_tts.call_count, 1)
        first_payload = ble.write_tts.call_args.args[0]
        ble.wait_tts_completion.assert_called_once_with(
            _tts_playback_timeout_sec(first_payload)
        )
        self.assertIn(
            "completion_timeout",
            " ".join(str(call.args[0]) for call in mock_print.call_args_list),
        )

    def test_firmware_failure_abandons_remaining_chunks(self):
        ble = MagicMock()
        ble.write_tts.return_value = MagicMock()
        ble.wait_tts_completion.return_value = False
        robot = MagosRobot(ble, MagicMock(), slot_id="A")
        with patch("builtins.print") as mock_print:
            robot.play_audio("中" * 800)

        self.assertEqual(ble.write_tts.call_count, 1)
        self.assertIn(
            "firmware_playback_failed",
            " ".join(str(call.args[0]) for call in mock_print.call_args_list),
        )

    def test_next_chunk_is_sent_only_after_success_completion(self):
        calls = []

        class _Future:
            def result(self, timeout):
                calls.append(("write_done", timeout))
                return True

        class _RelayWorker:
            def prepare_tts_completion(self):
                calls.append(("prepare",))

            def write_tts(self, payload):
                calls.append(("write", payload))
                return _Future()

            def wait_tts_completion(self, timeout):
                calls.append(("wait", timeout))
                return True

        text = "中" * 400  # two relay chunks
        MagosRobot(_RelayWorker(), MagicMock(), slot_id="A").play_audio(text)

        write_positions = [i for i, call in enumerate(calls) if call[0] == "write"]
        wait_position = next(i for i, call in enumerate(calls) if call[0] == "wait")
        self.assertEqual(len(write_positions), 2)
        self.assertLess(write_positions[0], wait_position)
        self.assertLess(wait_position, write_positions[1])


class WriteTtsGattPaceTests(unittest.TestCase):
    def setUp(self):
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._thread.start()

    def tearDown(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(timeout=2.0)
        self.loop.close()

    def make_handle(self, mtu):
        with patch("HttpServer.mylib.BLE.MusicManager"):
            handle = BLEController()
        handle.is_connected = True
        handle.client = MagicMock()
        handle.client.mtu_size = mtu
        handle.client.write_gatt_char = AsyncMock()
        return handle

    def test_multi_chunk_awaits_pace_between_sends(self):
        handle = self.make_handle(23)
        worker = BLEWorker(handle, self.loop)
        worker.TTS_GATT_CHUNK_PACE_SEC = 0.01

        # frame = 8 + 100 = 108 → ceil(108/20) = 6 chunks → 5 sleeps
        payload = b"a" * 100
        with patch("HttpServer.mylib.BLE.asyncio.sleep", new_callable=AsyncMock) as sleep_mock:
            fut = worker.write_tts(payload)
            self.assertTrue(fut.result(timeout=5.0))
            self.assertEqual(handle.client.write_gatt_char.await_count, 6)
            self.assertEqual(sleep_mock.await_count, 5)
            for call in sleep_mock.await_args_list:
                self.assertAlmostEqual(call.args[0], 0.01, places=3)

    def test_single_chunk_no_pace_sleep(self):
        handle = self.make_handle(247)

        worker = BLEWorker(handle, self.loop)
        with patch("HttpServer.mylib.BLE.asyncio.sleep", new_callable=AsyncMock) as sleep_mock:
            fut = worker.write_tts(b"hi")
            self.assertTrue(fut.result(timeout=5.0))
            self.assertEqual(handle.client.write_gatt_char.await_count, 1)
            sleep_mock.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
