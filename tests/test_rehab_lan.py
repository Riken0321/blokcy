from ipaddress import IPv4Network
import socket
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from HttpServer.mylib import rehab_lan


class LanCameraTests(unittest.TestCase):
    def test_wifi_precedes_ethernet_and_ignores_tunnel_virtual_and_down_interfaces(self):
        addresses = {
            "tun0": "172.19.0.1", "vEthernet (WSL)": "172.17.16.1",
            "Ethernet": "10.0.0.2", "WLAN": "192.168.50.42", "Offline": "192.168.3.2",
        }
        stats = {name: SimpleNamespace(isup=name != "Offline") for name in addresses}
        adapters = {name: [SimpleNamespace(family=socket.AF_INET, address=ip, netmask="255.255.255.0")]
                    for name, ip in addresses.items()}
        with patch.object(rehab_lan.psutil, "net_if_addrs", return_value=adapters), \
                patch.object(rehab_lan.psutil, "net_if_stats", return_value=stats):
            self.assertEqual(list(rehab_lan.lan_interfaces()), ["192.168.50.42", "10.0.0.2"])

    def test_no_interface_or_stale_selection_does_not_open_a_listener(self):
        camera = rehab_lan.LanCamera()
        with patch.object(rehab_lan, "lan_interfaces", return_value={}):
            with self.assertRaisesRegex(ValueError, "no_lan"):
                camera.start()
        with patch.object(rehab_lan, "lan_interfaces", return_value={"192.168.1.2": ("WLAN", None)}):
            with self.assertRaisesRegex(ValueError, "invalid_address"):
                camera.start("0.0.0.0")

    def test_mobile_listener_only_serves_camera_and_its_assets_on_the_selected_subnet(self):
        app = rehab_lan.camera_app(IPv4Network("192.168.50.0/24"))
        client = app.test_client()
        client.environ_base["REMOTE_ADDR"] = "192.168.50.12"
        response = client.get("/to_habcam")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="btnCam"', response.data)
        self.assertNotIn(b'id="btnRemoteIpad"', response.data)
        with client.get("/static/rehab/vision_bundle.mjs") as module:
            self.assertEqual(module.status_code, 200)
        with client.get("/static/rehab/blaze_face_short_range.tflite") as model:
            self.assertEqual(model.status_code, 200)
            self.assertEqual(model.data[4:8], b"TFL3")
        for path in ("/", "/api/rehab/lan", "/api/app/shutdown", "/static/data.json"):
            self.assertEqual(client.get(path).status_code, 404)
        client.environ_base["REMOTE_ADDR"] = "192.168.51.12"
        self.assertEqual(client.get("/to_habcam").status_code, 403)
        self.assertEqual(client.get("/static/rehab/vision_bundle.mjs").status_code, 403)
