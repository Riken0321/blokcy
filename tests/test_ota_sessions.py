import threading
from pathlib import Path
from types import SimpleNamespace

from HttpServer.services.ota_sessions import OtaSessions


class CleanupTestDriver:
    def __init__(self, directory):
        self.ota_dir = directory
        self.cloud_cleanup_started = threading.Event()
        self.release_cloud_cleanup = threading.Event()
        self.local_transfer_started = threading.Event()
        self.local_cleanup_finished = threading.Event()
        self.cloud_cleanup_worker = None
        self.local_firmware = None

    def start_cloud_update(self, report, force_update=False):
        report(100, "Updated", "done")
        self.cloud_cleanup_started.set()
        if self.release_cloud_cleanup.wait(5):
            self.cloud_cleanup_worker = self.ble_worker

    def _flash_firmware(self, report):
        self.local_transfer_started.set()
        self.local_firmware = Path(self.firmware_bin_path).read_bytes()

    def _cleanup(self):
        self.local_cleanup_finished.set()


def test_next_ota_waits_until_the_previous_driver_finishes_cleanup(tmp_path):
    worker_a = SimpleNamespace(is_connected=lambda: True)
    worker_b = SimpleNamespace(is_connected=lambda: True)
    robots = {"A": SimpleNamespace(BLE_worker=worker_a), "B": SimpleNamespace(BLE_worker=worker_b)}
    driver = CleanupTestDriver(tmp_path)
    sessions = OtaSessions(driver, robots, tmp_path)

    cloud_id = sessions.start_cloud("A", False)
    try:
        assert driver.cloud_cleanup_started.wait(2)
        assert sessions.snapshot()["session_id"] == cloud_id
        assert sessions.snapshot()["status"] == "done"

        local_id = sessions.start_local("B", "firmware.bin", lambda path: Path(path).write_bytes(b"firmware"))
        assert not driver.local_transfer_started.wait(0.15)
    finally:
        driver.release_cloud_cleanup.set()

    assert driver.local_cleanup_finished.wait(2)
    assert driver.cloud_cleanup_worker is worker_a
    assert driver.ble_worker is worker_b
    assert driver.local_firmware == b"firmware"
    assert sessions.snapshot()["session_id"] == local_id
    assert sessions.snapshot()["status"] == "done"
