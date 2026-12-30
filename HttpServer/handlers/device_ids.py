"""Shared HTTP contract for the robot's voice and AI agent identifiers."""

import re
from typing import Literal

from flask import jsonify, request


def update_device_id(server, field: Literal["agent_id", "voice_id"]):
    """Both endpoints accept 19-digit IDs and the same legacy slot aliases."""
    alias = "voiceId" if field == "voice_id" else "agentId"
    try:
        data = request.get_json(silent=True) or {}
        value = str(data.get(field) or data.get(alias) or "").strip()
        if not value:
            return jsonify(status="failed", message=f"Missing '{field}' parameter"), 400
        if len(value.encode("utf-8")) > 64:
            return jsonify(status="failed", message=f"{field} too long (max 64 bytes)"), 400
        if not re.fullmatch(r"\d{19}", value):
            return jsonify(status="failed", message=f"Invalid {field} (19 digits required)"), 400

        raw_slot = data.get("slot") or data.get("Slot") or data.get("slot_id")
        slot = server._normalize_robot_slot(raw_slot, "A")
        robots = getattr(server, "_magos_by_slot", None) or {}
        robot = robots.get(slot) or server.magos
        if not robot:
            return jsonify(status="failed", message="Magos not initialized"), 500
        worker = getattr(robot, "BLE_worker", None)
        if not worker or not worker.is_connected():
            return jsonify(
                status="failed",
                code="slot_not_connected",
                message=f"Slot {slot} is not connected",
                slot=slot,
            ), 409

        if field == "voice_id":
            if not robot.set_voice_id(value):
                return jsonify(status="failed", message="Failed to set voice ID", slot=slot), 500
            if worker.ble_handle:
                worker.ble_handle.voice_id = value
            return jsonify(
                status="success", message="Voice ID updated", slot=slot,
                voice_id=value, voiceId=value, ble_pending=False,
            )

        if not robot.set_ai_agent_id(value):
            return jsonify(status="failed", message="Failed to set AI agent ID", slot=slot), 500
        if worker.ble_handle:
            worker.ble_handle.agent_id = value
        return jsonify(
            status="success", message="AI agent ID updated", slot=slot,
            agent_id=value, agentId=value,
        )
    except Exception as exc:
        operation = "[set_voice_id]" if field == "voice_id" else "Set AI agent"
        print(f"{operation} failed: {exc}")
        return jsonify(status="failed", message=str(exc)), 500
