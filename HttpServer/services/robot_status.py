"""Build the per-slot status and its legacy single-robot view."""


def _battery_percent(handle) -> int | None:
    value = getattr(handle, "battery_val", None) if handle else None
    if value is None:
        return None
    try:
        return max(0, min(100, int(value)))
    except (TypeError, ValueError):
        return None


def _agent_allowed(license_manager, agent_id) -> bool | None:
    agent_id = str(agent_id or "").strip()
    if not agent_id or not license_manager:
        return None
    try:
        return bool(license_manager.is_agent_allowed(agent_id))
    except Exception:
        # A failed license lookup is distinct from a denied agent.
        return None


def _connection_flags(connected: bool) -> dict:
    return {"is_connected": connected, "connected": connected, "isConnected": connected}


def _device_ids(firmware, agent_id, voice_id) -> dict:
    return {
        "firmware_version": firmware,
        "firmwareVersion": firmware,
        "agent_id": agent_id,
        "agentId": agent_id,
        "voice_id": voice_id,
        "voiceId": voice_id,
    }


def slot_status(slot: str, worker, binding: dict, license_manager) -> dict:
    """Keep the binding visible offline, but only expose live voice and note data."""
    connected = bool(worker.is_connected()) if worker else False
    handle = worker.ble_handle if worker else None
    name = str(getattr(handle, "device_name", "") or "").strip()
    address = getattr(handle, "device_address", "") or binding.get("address") or ""
    firmware = getattr(handle, "firmware_version", None) if handle else None
    agent_id = getattr(handle, "agent_id", None) if handle else None
    voice_id = getattr(handle, "voice_id", None) if handle and connected else None
    battery = _battery_percent(handle)
    allowed = _agent_allowed(license_manager, agent_id)
    return {
        "slot": slot,
        **_connection_flags(connected),
        "device_name": name or str(binding.get("display_name") or binding.get("name") or "").strip(),
        "address": str(address).strip().upper(),
        "battery": battery,
        **_device_ids(firmware, agent_id, voice_id),
        "note_list": getattr(handle, "note_list", None) if connected else None,
        "note_list_pending": connected and getattr(handle, "note_list_pending", False),
        "license_agent_allowed": allowed,
        "licenseAgentAllowed": allowed,
        "conn_interval_target_units": getattr(handle, "conn_interval_target_units", None) if handle else None,
        "conn_interval_target_ms": getattr(handle, "conn_interval_target_ms", None) if handle else None,
        "conn_interval_rx_units": getattr(handle, "conn_interval_rx_units", None) if handle else None,
        "conn_interval_rx_ms": getattr(handle, "conn_interval_rx_ms", None) if handle else None,
    }


def robot_status_payload(slots: list[dict], task_status, motion_error, updated_at: str) -> dict:
    """Legacy clients use fleet connectivity but always read device details from A."""
    connected = any(row["is_connected"] for row in slots)
    primary = next((row for row in slots if row["slot"] == "A"), {})
    name = primary.get("device_name", "")
    return {
        **_connection_flags(connected),
        "any_connected": connected,
        "device_name": name,
        "connected_device": name,
        "name": name,
        "status": task_status,
        "motion_error": motion_error,
        "battery": primary.get("battery"),
        **_device_ids(primary.get("firmware_version"), primary.get("agent_id"), primary.get("voice_id")),
        "conn_interval_target_units": primary.get("conn_interval_target_units"),
        "connIntervalTargetUnits": primary.get("conn_interval_target_units"),
        "conn_interval_target_ms": primary.get("conn_interval_target_ms"),
        "connIntervalTargetMs": primary.get("conn_interval_target_ms"),
        "conn_interval_rx_units": primary.get("conn_interval_rx_units"),
        "connIntervalRxUnits": primary.get("conn_interval_rx_units"),
        "conn_interval_rx_ms": primary.get("conn_interval_rx_ms"),
        "connIntervalRxMs": primary.get("conn_interval_rx_ms"),
        "updated_at": updated_at,
        "slots": slots,
    }
