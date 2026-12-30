"""Resolve a BLE binding and prepare a newly connected robot for Blockly."""

import time
from contextlib import suppress


def device_binding(handle, target: dict, display_name: str) -> dict:
    """Prefer the address and name reported by the connected device."""
    address = str(getattr(handle, "device_address", "") or target.get("address") or "")
    address = address.strip().upper()
    name = str(getattr(handle, "device_name", "") or target.get("name") or "").strip()
    return {"address": address, "name": name, "display_name": display_name or name or address}


def _wait_for_write(future, slot: str, operation: str):
    if future is None:
        return
    try:
        future.result(timeout=2)
    except Exception as exc:
        # A timed-out write must not skip the next command or undo the connection.
        print(f"{operation} write wait failed (slot={slot}): {exc}")


def _restore_speech_rate(worker, slot: str):
    try:
        # Protocol rate 0 means 1x, even if the device kept its previous setting.
        _wait_for_write(worker.set_speech_rate(0), slot, "[Speech] Default 1x rate")
        print(f"[Speech] Default 1x rate applied after connect (slot={slot})")
    except Exception as exc:
        print(f"[Speech] Default 1x rate after connect failed (slot={slot}): {exc}")


def _sync_music(worker, slot: str, begin_music_sync):
    try:
        begin_music_sync(message="auto sync after connect", slot=slot)
        worker.request_music_sync()
        print(f"[Music] Auto sync requested after connect (slot={slot})")
    except Exception as exc:
        print(f"[Music] Auto sync request failed after connect (slot={slot}): {exc}")


def _enable_battery_display(worker, slot: str):
    try:
        future = worker.set_battery_display_mode(True)
    except Exception as exc:
        print(f"[Battery] Auto enable display failed (slot={slot}): {exc}")
        return
    _wait_for_write(future, slot, "[Battery] Enable display")
    try:
        worker.read_single(worker.DEV_BATTERY)
    except Exception as exc:
        print(f"[Battery] Post-connect read_single failed (slot={slot}): {exc}")
    print(f"[Battery] Auto enable display after connect (slot={slot})")


def _pause(seconds: float):
    with suppress(Exception):
        time.sleep(seconds)


def configure_after_connect(worker, slot: str, *, enter_blockly, begin_music_sync):
    """Let notifications settle first, then leave a gap around the music sync frame."""
    try:
        handle = worker.ble_handle
        if handle and hasattr(handle, "reset_battery_state"):
            handle.reset_battery_state()
    except Exception as exc:
        print(f"[Battery] Reset state failed after connect (slot={slot}): {exc}")

    _pause(0.3)
    enter_blockly(worker, slot)
    _restore_speech_rate(worker, slot)
    _pause(0.1)
    _sync_music(worker, slot, begin_music_sync)
    _pause(0.1)
    _enable_battery_display(worker, slot)
