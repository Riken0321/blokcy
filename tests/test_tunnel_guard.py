import unittest
from unittest.mock import Mock

from flask import Flask

from HttpServer.mylib import tunnel
from HttpServer.myFlask import FlaskApp


TUNNEL_HOST = "red-dancers-tap.loca.lt"


class TunnelGuardTests(unittest.TestCase):
    def setUp(self):
        self.server = FlaskApp.__new__(FlaskApp)
        self.server.app = Flask("HttpServer.myFlask")
        self.server.logger = Mock()
        self.server._port = 5500
        self.server._register_routes()
        self.client = self.server.app.test_client()

    def assert_tunnel_forbidden(self, response):
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.get_json().get("code"), "tunnel_forbidden")

    def test_tunnel_host_blocks_dangerous_routes(self):
        cases = [
            ("POST", "/RunPythonCode"),
            ("POST", "/BLE_Connect"),
            ("GET", "/BLE_State"),
            ("POST", "/api/app/shutdown/cancel"),
            ("POST", "/api/tunnel/start"),
            ("GET", "/api/tunnel/status"),
            ("POST", "/api/tunnel/stop"),
            ("POST", "/"),
            ("GET", "/static/data.json"),
            ("GET", "/no-such-route"),
        ]
        for method, path in cases:
            with self.subTest(method=method, path=path):
                response = self.client.open(
                    path, method=method, headers={"Host": TUNNEL_HOST}, json={}
                )
                self.assert_tunnel_forbidden(response)

    def test_tunnel_host_with_port_and_case_is_blocked(self):
        response = self.client.post(
            "/RunPythonCode", headers={"Host": "ABC.Loca.LT:443"}, json={}
        )
        self.assert_tunnel_forbidden(response)

    def test_forwarded_host_alone_is_blocked(self):
        response = self.client.post(
            "/RunPythonCode",
            headers={"Host": "127.0.0.1:5500", "X-Forwarded-Host": TUNNEL_HOST},
            json={},
        )
        self.assert_tunnel_forbidden(response)

    def test_forwarded_host_list_is_blocked(self):
        response = self.client.get(
            "/BLE_State",
            headers={"Host": "localhost:5500", "X-Forwarded-Host": f"proxy.local, {TUNNEL_HOST}"},
        )
        self.assert_tunnel_forbidden(response)

    def test_tunnel_host_allows_habcam_page(self):
        response = self.client.get("/to_habcam", headers={"Host": TUNNEL_HOST})
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"PoseLandmarker", response.data)

    def test_habcam_face_model_does_not_expose_other_tflite_files(self):
        headers = {"Host": TUNNEL_HOST}
        with self.client.get("/static/rehab/blaze_face_short_range.tflite", headers=headers) as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data[4:8], b"TFL3")
        self.assert_tunnel_forbidden(self.client.get("/static/rehab/other.tflite", headers=headers))

    def test_tunnel_root_redirects_to_habcam(self):
        response = self.client.get("/", headers={"Host": TUNNEL_HOST})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/to_habcam"))

    def test_tunnel_host_allows_presence_script(self):
        response = self.client.get(
            "/static/magos-client-presence.js", headers={"Host": TUNNEL_HOST}
        )
        self.assertEqual(response.status_code, 200)
        response.close()

    def test_tunnel_method_must_match_whitelist(self):
        response = self.client.post("/to_habcam", headers={"Host": TUNNEL_HOST})
        self.assert_tunnel_forbidden(response)

    def test_local_hosts_are_not_affected(self):
        for host in ("127.0.0.1:5500", "localhost:5500"):
            with self.subTest(host=host):
                response = self.client.get("/to_habcam", headers={"Host": host})
                self.assertEqual(response.status_code, 200)
                status = self.client.get("/api/tunnel/status", headers={"Host": host})
                self.assertEqual(status.status_code, 200)
                self.assertFalse(status.get_json()["running"])

    def test_lookalike_hosts_are_not_tunnel(self):
        self.assertFalse(tunnel.is_tunnel_request("evilloca.lt"))
        self.assertFalse(tunnel.is_tunnel_request("loca.lt.example.com"))
        self.assertTrue(tunnel.is_tunnel_request("loca.lt"))
        self.assertTrue(tunnel.is_tunnel_request("x.loca.lt."))


if __name__ == "__main__":
    unittest.main()
