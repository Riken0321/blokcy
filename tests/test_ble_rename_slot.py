"""改蓝牙名必须打到请求里的机位，不能偷偷改到 A。"""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask

_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from HttpServer.myFlask import FlaskApp


class _FakeWorker:
    def __init__(self, connected=True):
        self.connected = connected
        self.loop = object()
        self.calls = []

    def is_connected(self):
        return self.connected

    async def set_name(self, new_name):
        self.calls.append(new_name)
        return True


class _FakeMagos:
    def __init__(self, worker):
        self.BLE_worker = worker


class _BoomMagos:
    """如果改名又走了写死的 self.magos，这里会直接失败。"""

    @property
    def BLE_worker(self):
        raise AssertionError("rename must not use self.magos")


class BleRenameSlotTests(unittest.TestCase):
    def setUp(self):
        self.server = FlaskApp.__new__(FlaskApp)
        self.server.app = Flask("ble-rename-slot-test")
        self.server.logger = Mock()
        self.server.ROBOT_SLOTS = tuple("ABCDEF")
        self.worker_a = _FakeWorker(connected=True)
        self.worker_b = _FakeWorker(connected=True)
        self.server._magos_by_slot = {
            "A": _FakeMagos(self.worker_a),
            "B": _FakeMagos(self.worker_b),
        }
        self.server.magos = _BoomMagos()
        self.server._register_routes()
        self.client = self.server.app.test_client()
        self.loops = []

    def _run_on_worker_loop(self, coro, loop):
        self.loops.append(loop)
        future = Mock()
        future.result = lambda timeout=None: asyncio.run(coro)
        return future

    def _post(self, payload):
        with patch(
            "HttpServer.myFlask.asyncio.run_coroutine_threadsafe",
            side_effect=self._run_on_worker_loop,
        ):
            return self.client.post("/api/ble/rename", json=payload)

    def test_slot_b_renames_only_b_when_both_connected(self):
        response = self._post({"new_name": "Magos_B", "slot": "B"})
        body = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(body["status"], "success")
        self.assertEqual(body["slot"], "B")
        self.assertEqual(self.worker_b.calls, ["Magos_B"])
        self.assertEqual(self.worker_a.calls, [])
        self.assertIs(self.loops[0], self.worker_b.loop)

    def test_only_b_connected_still_renames_b(self):
        self.worker_a.connected = False
        response = self._post({"new_name": "OnlyB", "slot": "b"})
        body = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(body["slot"], "B")
        self.assertEqual(self.worker_b.calls, ["OnlyB"])
        self.assertEqual(self.worker_a.calls, [])

    def test_disconnected_slot_does_not_fall_back_to_a(self):
        self.worker_b.connected = False
        response = self._post({"new_name": "Nope", "slot": "B"})
        body = response.get_json()
        self.assertEqual(response.status_code, 400)
        self.assertEqual(body["status"], "failed")
        self.assertEqual(body["code"], "slot_not_connected")
        self.assertIn("B", body["message"])
        self.assertEqual(self.worker_a.calls, [])
        self.assertEqual(self.worker_b.calls, [])
        self.assertEqual(self.loops, [])

    def test_missing_or_unknown_slot_fails(self):
        missing = self._post({"new_name": "Nope"})
        unknown = self._post({"new_name": "Nope", "slot": "Z"})
        self.assertEqual(missing.status_code, 400)
        self.assertEqual(missing.get_json()["code"], "invalid_slot")
        self.assertEqual(unknown.status_code, 400)
        self.assertEqual(unknown.get_json()["code"], "invalid_slot")
        self.assertEqual(self.worker_a.calls, [])
        self.assertEqual(self.worker_b.calls, [])

    def test_frontend_rename_request_includes_slot(self):
        index_js = (
            Path(__file__).resolve().parents[3]
            / "MagosFrontend"
            / "Magos_Webpack_V3"
            / "src"
            / "index.js"
        )
        text = index_js.read_text(encoding="utf-8")
        # 函数内部也会检查 BtnRename。只在顶格的函数结束处截断。
        rename_fn = text.split("async function submitBleRename", 1)[1].split("\n}", 1)[0]
        self.assertIn('fetch("/api/ble/rename"', rename_fn)
        self.assertIn("JSON.stringify({ new_name: trimmed, slot })", rename_fn)
        self.assertIn("getSelectedOtaSlot()", rename_fn)
        self.assertNotIn("AboutBleRenameSlotSelect", text)
        html = (
            Path(__file__).resolve().parents[3]
            / "MagosFrontend"
            / "Magos_Webpack_V3"
            / "src"
            / "index.html"
        ).read_text(encoding="utf-8")
        self.assertNotIn('id="AboutBleRenameSlotSelect"', html)
        self.assertEqual(html.count('id="OtaSlotSelect"'), 1)


if __name__ == "__main__":
    unittest.main()
