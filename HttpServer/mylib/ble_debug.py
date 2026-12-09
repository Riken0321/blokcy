import threading
import uuid
from collections import deque
from datetime import datetime, timezone

from HttpServer.mylib import ble_angle

_lock = threading.Lock()
_events = deque(maxlen=500)
_sequence = 0
_instance = uuid.uuid4().hex


def _motion_frame(data):
    frame = bytes(data)
    if len(frame) < 7 or frame[:2] != b'\xaa\x55' or frame[-2:] != b'\x0d\x0a':
        return None
    if frame[2] == 2 and 1 <= frame[3] <= 10 and frame[4] == 4 and len(frame) == 11:
        return frame
    if frame[2:4] == bytes((ble_angle.OP, ble_angle.WRITE)):
        items = frame[7:-2]
        if frame[4] != len(frame) - 7 or frame[5:7] == b'\x00\x00':
            return None
        if not len(items) or len(items) % 6 or len(items) > 6 * ble_angle.SERVO_COUNT:
            return None
        commands = [
            (items[i], int.from_bytes(items[i + 2:i + 4], 'little'), int.from_bytes(items[i + 4:i + 6], 'little'))
            for i in range(0, len(items), 6)
        ]
        try:
            _, expected = ble_angle.encode_items(commands)
        except ValueError:
            return None
        return frame if expected == items else None
    if frame[2:4] != b'\x04\xff' or frame[4] != len(frame) - 7:
        return None
    position = 5
    while position < len(frame) - 2:
        if position + 2 > len(frame) - 2 or not 1 <= frame[position] <= 10 or frame[position + 1] != 4:
            return None
        position += 6
    return frame if position == len(frame) - 2 and position > 5 else None


def record(slot, state, data, motion_candidate=False):
    global _sequence
    if len(data) >= 3 and bytes(data[:2]) == b'\xaa\x55' and data[2] in (1, 3):
        return
    safe_frame = _motion_frame(data) if motion_candidate else None
    servos = []
    if safe_frame:
        if safe_frame[2] == 2:
            entries = [(safe_frame[3], safe_frame[5:9])]
        else:
            start = 7 if safe_frame[2] == ble_angle.OP else 5
            entries = [(safe_frame[pos], safe_frame[pos + 2:pos + 6]) for pos in range(start, len(safe_frame) - 2, 6)]
        servos = [{'id': address, 'position': int.from_bytes(value[:2], 'little'), 'speed': int.from_bytes(value[2:], 'little')} for address, value in entries]
    with _lock:
        _sequence += 1
        _events.append({
            'id': _sequence,
            'time': datetime.now(timezone.utc).isoformat(),
            'slot': str(slot),
            'state': state,
            'kind': 'motion' if safe_frame else 'hidden',
            'frame': safe_frame.hex(' ').upper() if safe_frame else None,
            'servos': servos,
            **({'position_unit': 'degree'} if safe_frame and safe_frame[2] == ble_angle.OP else {}),
        })


def snapshot(after=0):
    with _lock:
        return {'events': [dict(event) for event in _events if event['id'] > after], 'cursor': _sequence, 'instance': _instance}


def clear():
    with _lock:
        _events.clear()
        return _sequence
