"""iPad 远程：纯 Python localtunnel 客户端 + 隧道请求白名单判定。"""

import select
import socket
import threading
import time

import requests


TUNNEL_HOST_SUFFIX = ".loca.lt"
TUNNEL_SERVER = "https://localtunnel.me"
TUNNEL_PASSWORD_URL = "https://loca.lt/mytunnelpassword"
TUNNEL_REQUEST_TIMEOUT_SEC = 15.0
TUNNEL_PASSWORD_TIMEOUT_SEC = 10.0
LOCAL_CONNECT_HOST = "127.0.0.1"

# (method, path)：经隧道进来的请求只放行这些，其余一律 403。
TUNNEL_ALLOWED_ROUTES = frozenset(
    {
        ("GET", "/to_habcam"),
        ("GET", "/static/magos-client-presence.js"),
        ("GET", "/static/rehab/blaze_face_short_range.tflite"),
        ("GET", "/favicon.ico"),
        ("GET", "/api/app/client/ping"),
        ("POST", "/api/app/client/ping"),
        ("GET", "/api/app/client/leave"),
        ("POST", "/api/app/client/leave"),
    }
)


def _host_without_port(value):
    host = str(value or "").strip().lower()
    if host.startswith("["):
        return host.split("]", 1)[0] + "]"
    return host.rsplit(":", 1)[0] if ":" in host else host


def _is_tunnel_hostname(value):
    host = _host_without_port(value).rstrip(".")
    return host == TUNNEL_HOST_SUFFIX[1:] or host.endswith(TUNNEL_HOST_SUFFIX)


def is_tunnel_request(host, forwarded_host=None):
    """Host 或 X-Forwarded-Host（可能是逗号列表）任一指向 *.loca.lt 即视为隧道请求。"""
    if _is_tunnel_hostname(host):
        return True
    for part in str(forwarded_host or "").split(","):
        if _is_tunnel_hostname(part):
            return True
    return False


def is_allowed_tunnel_route(method, path):
    m = str(method or "GET").upper()
    if m == "HEAD":
        m = "GET"
    if m == "GET" and path.startswith("/static/rehab/") and path.endswith((".js", ".mjs", ".wasm", ".task")):
        return path.rsplit("/", 1)[0] == "/static/rehab"
    return (m, str(path or "")) in TUNNEL_ALLOWED_ROUTES


class TunnelError(Exception):
    def __init__(self, code, message, http_status=500):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


def _close_quietly(sock):
    if sock is None:
        return
    try:
        sock.close()
    except OSError:
        pass


class LocalTunnelManager:
    """同一时间最多一条隧道。

    协议：向 localtunnel.me 申请 {url, port, max_conn_count}，再开 max_conn_count 条 TCP 连到
    localtunnel.me:port，每条收到数据后接到本机端口并双向转发。不改写 Host 头，守卫靠它识别隧道请求。
    """

    def __init__(self, port):
        self._port = int(port)
        self._lock = threading.Lock()
        self._stop_event = None
        self._sockets = set()
        self._sockets_lock = threading.Lock()
        self._url = None
        self._password = None
        self._started_at = None

    def _snapshot_unlocked(self):
        running = self._stop_event is not None and not self._stop_event.is_set()
        return {
            "running": running,
            "url": self._url if running else None,
            "password": self._password if running else None,
            "started_at": self._started_at if running else None,
        }

    def status(self):
        with self._lock:
            return self._snapshot_unlocked()

    def start(self):
        with self._lock:
            if self._stop_event is not None and not self._stop_event.is_set():
                return self._snapshot_unlocked()

            try:
                resp = requests.get(
                    f"{TUNNEL_SERVER}/?new", timeout=TUNNEL_REQUEST_TIMEOUT_SEC
                )
                resp.raise_for_status()
                info = resp.json()
                url = str(info["url"]).rstrip("/")
                remote_port = int(info["port"])
            except Exception as exc:
                raise TunnelError(
                    "tunnel_unreachable",
                    f"连不上 localtunnel 服务：{exc}",
                    http_status=502,
                )
            remote_host = info.get("ip") or TUNNEL_SERVER.split("://", 1)[1]
            conn_count = max(1, min(int(info.get("max_conn_count") or 10), 20))

            stop_event = threading.Event()
            self._stop_event = stop_event
            self._url = url
            self._password = self._fetch_password()
            self._started_at = time.time()
            for _ in range(conn_count):
                threading.Thread(
                    target=self._relay_worker,
                    args=(stop_event, remote_host, remote_port),
                    daemon=True,
                ).start()
            return self._snapshot_unlocked()

    def stop(self):
        with self._lock:
            was_running = self._stop_event is not None and not self._stop_event.is_set()
            if self._stop_event is not None:
                self._stop_event.set()
            with self._sockets_lock:
                sockets = list(self._sockets)
                self._sockets.clear()
            for sock in sockets:
                _close_quietly(sock)
            self._stop_event = None
            self._url = None
            self._password = None
            self._started_at = None
            return was_running

    def _track(self, sock):
        with self._sockets_lock:
            self._sockets.add(sock)

    def _untrack(self, sock):
        with self._sockets_lock:
            self._sockets.discard(sock)
        _close_quietly(sock)

    def _relay_worker(self, stop_event, remote_host, remote_port):
        while not stop_event.is_set():
            remote = local = None
            try:
                remote = socket.create_connection((remote_host, remote_port), timeout=10)
                remote.settimeout(None)
                self._track(remote)
                if stop_event.is_set():
                    break
                while not stop_event.is_set():
                    ready, _, _ = select.select([remote], [], [], 1.0)
                    if ready:
                        break
                if stop_event.is_set():
                    break
                first = remote.recv(65536)
                if not first:
                    continue
                local = socket.create_connection(
                    (LOCAL_CONNECT_HOST, self._port), timeout=5
                )
                local.settimeout(None)
                self._track(local)
                local.sendall(first)
                self._pump(stop_event, remote, local)
            except OSError:
                if not stop_event.is_set():
                    stop_event.wait(1.0)
            finally:
                self._untrack(local)
                self._untrack(remote)

    @staticmethod
    def _pump(stop_event, remote, local):
        pair = [remote, local]
        while not stop_event.is_set():
            ready, _, _ = select.select(pair, [], [], 1.0)
            for sock in ready:
                data = sock.recv(65536)
                if not data:
                    return
                (local if sock is remote else remote).sendall(data)

    @staticmethod
    def _fetch_password():
        try:
            resp = requests.get(TUNNEL_PASSWORD_URL, timeout=TUNNEL_PASSWORD_TIMEOUT_SEC)
            if resp.ok:
                return resp.text.strip() or None
        except Exception:
            pass
        return None
