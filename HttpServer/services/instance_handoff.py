"""Retire older Windows desktop instances only after a successful launch."""

import ctypes
import logging
import os
from pathlib import Path
import re
import sys
import threading
import time

import psutil
import requests

from HttpServer.mylib.data_paths import get_data_root

log = logging.getLogger(__name__)
_RELEASE = re.compile(r"MagosBlocky-v[0-9.]+-\d{8}-\d{6}-\d{6}\.exe", re.I)
_BUSY = {"starting", "downloading", "transferring"}


def _session(pid):
    value = ctypes.c_ulong()
    if not ctypes.windll.kernel32.ProcessIdToSessionId(pid, ctypes.byref(value)):
        raise ctypes.WinError()
    return value.value


def _order(launcher):
    # Compare the one-file bootloaders, not extraction completion times.
    return launcher.create_time(), launcher.pid


def _same_profile(env):
    override = (env.get("MAGOS_DATA_DIR") or "").strip()
    root = override or os.path.join(env.get("LOCALAPPDATA", ""), "Magos")
    return os.path.normcase(os.path.abspath(root)) == os.path.normcase(get_data_root())


def _older_servers():
    current = psutil.Process()
    launcher = current.parent()
    if not launcher or launcher.exe() != current.exe():
        return
    here = _session(current.pid)
    for worker in psutil.process_iter(["name"]):
        name = worker.info["name"] or ""
        if worker.pid in (current.pid, launcher.pid) or not _RELEASE.fullmatch(name):
            continue
        try:
            parent = worker.parent()
            if not parent or parent.exe() != worker.exe() or _order(parent) >= _order(launcher):
                continue
            if worker.username() != current.username() or _session(worker.pid) != here:
                continue
            env = worker.environ()
            if env.get("_PYI_PARENT_PROCESS_LEVEL") != "1" or not _same_profile(env):
                continue
            yield worker, parent
        except (psutil.Error, OSError):
            continue


def _matching_service(client, worker):
    for conn in worker.net_connections(kind="tcp4"):
        if conn.status != psutil.CONN_LISTEN or conn.laddr.ip not in ("127.0.0.1", "0.0.0.0"):
            continue
        base = f"http://127.0.0.1:{conn.laddr.port}"
        try:
            reply = client.get(base + "/api/build-info", timeout=1, allow_redirects=False)
            if reply.status_code != 200:
                continue
            info = reply.json()
            expected = f"MagosBlocky-v{info.get('version')}-{info.get('build_id')}.exe"
            if info.get("kind") == "archived" and Path(worker.exe()).name.lower() == expected.lower():
                return base, reply.headers.get("X-Magos-Launch", "")
        except (requests.RequestException, ValueError, AttributeError):
            continue
    return None


def _retire(worker, parent):
    try:
        with requests.Session() as client:
            client.trust_env = False
            # A second launch can finish extracting before the first binds.
            for _ in range(30):
                if not worker.is_running():
                    return
                match = _matching_service(client, worker)
                if match:
                    break
                time.sleep(0.5)
            else:
                log.warning("Could not verify previous Magos PID %s", worker.pid)
                return
            base, launch = match
            while worker.is_running():
                status = client.get(base + "/api/ota/status", timeout=2, allow_redirects=False)
                status.raise_for_status()
                if status.json().get("status") not in _BUSY:
                    break
                time.sleep(2)
            if not worker.is_running() or _matching_service(client, worker) != match:
                return
            response = client.post(base + "/api/app/shutdown", timeout=2, allow_redirects=False,
                                   headers={"X-Magos-Replace": launch} if launch else {})
            if response.status_code != 200 or response.json().get("status") != "success":
                log.warning("Previous Magos PID %s did not accept handoff", worker.pid)
                return
            try:
                worker.wait(timeout=7)
            except psutil.TimeoutExpired:
                # Legacy browser pings can cancel the old five-second shutdown.
                # psutil checks process identity on terminate, protecting reused PIDs.
                if worker.is_running():
                    if _matching_service(client, worker) != match:
                        return
                    status = client.get(base + "/api/ota/status", timeout=2, allow_redirects=False)
                    if status.status_code != 200 or status.json().get("status") in _BUSY:
                        return
                    worker.terminate()
                    worker.wait(timeout=5)
            # The PyInstaller parent removes its unpacked files after worker exit.
            parent.wait(timeout=10)
            log.info("Previous Magos instance exited: %s/%s", parent.pid, worker.pid)
    except psutil.NoSuchProcess:
        pass
    except (psutil.Error, OSError, ValueError, AttributeError):
        log.exception("Failed to retire previous Magos PID %s", worker.pid)


def retire_older_instances():
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return
    for worker, parent in _older_servers():
        threading.Thread(target=_retire, args=(worker, parent), daemon=True).start()
