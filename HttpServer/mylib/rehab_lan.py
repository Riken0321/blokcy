"""On-demand HTTPS for the camera page only. No Blockly or device control routes."""

from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Interface, IPv4Network, ip_address
from pathlib import Path
import socket
from socketserver import TCPServer
import ssl
import threading

import psutil
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from flask import Flask, abort, render_template, request
from werkzeug.serving import ThreadedWSGIServer

from HttpServer.mylib import data_paths

PRIVATE_RANGES = tuple(map(IPv4Network, ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12")))


def lan_interfaces():
    stats = psutil.net_if_stats()
    result = {}
    for name, addresses in psutil.net_if_addrs().items():
        label = name.lower()
        if name not in stats or not stats[name].isup:
            continue
        if label.startswith(("tun", "utun", "tap", "vethernet", "docker", "veth", "br-")) or any(
            word in label for word in ("virtualbox", "vmware", "vpn", "tailscale", "wireguard")
        ):
            continue
        for addr in addresses:
            if addr.family != socket.AF_INET or not addr.netmask:
                continue
            interface = IPv4Interface((addr.address, addr.netmask))
            if any(interface.ip in block for block in PRIVATE_RANGES):
                result[addr.address] = (name, interface.network)

    def priority(address):
        label = result[address][0].lower()
        return not any(x in label for x in ("wi-fi", "wifi", "wlan", "无线", "無線"))

    return {address: result[address] for address in sorted(result, key=priority)}


def camera_tls(address):
    # Keep one local identity per IP across launches. Never bundle a shared private key.
    folder = Path(data_paths.get_data_root()) / "runtime" / "rehab-tls"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{address}.pem"
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    now = datetime.now(timezone.utc)
    try:
        cert = x509.load_pem_x509_certificate(path.read_bytes())
        if cert.not_valid_before_utc <= now < cert.not_valid_after_utc - timedelta(days=1):
            context.load_cert_chain(path)
            return context
    except (OSError, ValueError):
        pass

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, address)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=90))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address(address))]), False)
        .add_extension(x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.SERVER_AUTH]), False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    path.write_bytes(cert.public_bytes(pem) + key.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ))
    context.load_cert_chain(path)
    return context


def camera_app(network):
    root = Path(__file__).resolve().parents[1]
    app = Flask(__name__, template_folder=str(root / "templates"),
                static_folder=str(root / "static" / "rehab"), static_url_path="/static/rehab")

    @app.before_request
    def require_lan():
        if ip_address(request.remote_addr) not in network:
            abort(403)

    @app.get("/to_habcam")
    def camera():
        return render_template("RehabCam.html", mobile_camera=True)

    return app


class CameraServer(ThreadedWSGIServer):
    def server_bind(self):
        # The QR contains a numeric IP. HTTPServer's reverse DNS lookup can stall offline.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class LanCamera:
    def __init__(self):
        self._lock = threading.Lock()
        self._server = None
        self._address = None
        self._network = None

    def start(self, address=None):
        with self._lock:
            interfaces = lan_interfaces()
            if not interfaces:
                self._stop()
                raise ValueError("no_lan")
            if address is None:
                address = self._address if self._address in interfaces else next(iter(interfaces))
            if not isinstance(address, str) or address not in interfaces:
                raise ValueError("invalid_address")
            network = interfaces[address][1]
            if (self._address, self._network) != (address, network):
                context = camera_tls(address)
                server = CameraServer(address, 0, camera_app(network), ssl_context=context)
                self._stop()
                self._server, self._address, self._network = server, address, network
                threading.Thread(target=server.serve_forever, daemon=True).start()
            return {
                "url": f"https://{address}:{self._server.server_port}/to_habcam",
                "address": address,
                "interfaces": [{"address": ip, "name": data[0]} for ip, data in interfaces.items()],
            }

    def _stop(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = self._address = self._network = None

    def stop(self):
        with self._lock:
            self._stop()
