"""Decode desktop action files and prepare calibrated positions for motion."""

import math

from HttpServer.mylib.ble_angle import SERVO_COUNT


SERVO_CLAMP_KEYS = (
    "RightHand", "RightArm", "RightShoulder", "LeftHand", "LeftArm", "LeftShoulder",
)
SERVO_KEYS = (
    "right_hand", "right_arm", "right_shoulder", "left_hand", "left_arm", "left_shoulder",
)
ANGLE_UNITS = ("degree", "signed_degree")
RAW_SERVO_COUNT = 10
RAW_POSITION_MAX = 1500


def number(value, minimum, maximum, field):
    if type(value) not in (int, float) or not minimum <= value <= maximum:
        raise ValueError(f"{field} 必须在 {minimum}～{maximum} 之间")
    return value


def integer(value, minimum, maximum, field):
    if type(value) is not int:
        raise ValueError(f"{field} 必须是 {minimum}～{maximum} 的整数")
    return number(value, minimum, maximum, field)


def angle_to_raw(angle, calibration):
    """Mirror the device's integer rounding for a degree target."""
    first, middle, last = calibration
    start, end, offset = (first, middle, angle) if angle <= 90 else (middle, last, angle - 90)
    return (start * (90 - offset) + end * offset + 45) // 90


def raw_to_angle(value, calibration):
    if not isinstance(calibration, (tuple, list)) or len(calibration) != 3:
        raise ValueError("缺少匹配的舵机标定")
    first, middle, last = calibration
    if any(type(anchor) is not int or not 0 <= anchor <= 65535 for anchor in calibration):
        raise ValueError("舵机标定值无效")
    if not (first < middle < last or first > middle > last):
        raise ValueError("舵机标定顺序无效")
    if not min(first, last) <= value <= max(first, last):
        raise ValueError(f"超出机型标定范围 {min(first, last)}～{max(first, last)}")
    in_first_half = min(first, middle) <= value <= max(first, middle)
    start, end, base = (first, middle, 0) if in_first_half else (middle, last, 90)
    inverse = base + (value - start) * 90 / (end - start)
    lower = math.floor(inverse)
    upper = math.ceil(inverse)
    candidates = (lower, upper) if inverse - lower < 0.5 else (upper, lower)
    angle = min(candidates, key=lambda item: abs(value - angle_to_raw(item, calibration)))
    error = abs(value - angle_to_raw(angle, calibration))
    if error > math.ceil(abs(end - start) / 90) // 2:
        raise ValueError(f"换回原值的误差为 {error}，超出整数角度的量化范围")
    return angle


def _servo_ids(ids, maximum=SERVO_COUNT - 1):
    if not isinstance(ids, list) or not 1 <= len(ids) <= maximum + 1:
        raise ValueError("无效的舵机列表")
    for servo_id in ids:
        integer(servo_id, 0, maximum, "舵机 ID")
    if len(ids) != len(set(ids)):
        raise ValueError("舵机 ID 重复")
    return ids


def _joint_positions(frame, unit, declared_ids):
    values = frame.get("joint_angles", frame.get("servo"))
    if not isinstance(values, list) or not values:
        raise ValueError("缺少 joint_angles 或 servo 列表")
    if declared_ids is not None:
        ids = declared_ids
    elif unit in ANGLE_UNITS and ("servo_map" in frame or len(values) == SERVO_COUNT + 1):
        servo_map = frame.get("servo_map")
        if servo_map is None and len(values) == SERVO_COUNT + 1:
            # The legacy mobile layout has a placeholder followed by left-to-right joints.
            ids = list(reversed(range(SERVO_COUNT)))
            values = values[1:]
        elif isinstance(servo_map, dict):
            entries = [servo_map.get(str(index)) for index in range(len(values))]
            if any(not isinstance(entry, dict) for entry in entries):
                raise ValueError("servo_map 没有覆盖所有位置")
            joints = [(entry.get("servo_id"), value) for entry, value in zip(entries, values) if entry.get("placeholder") is not True]
            ids = _servo_ids([servo_id for servo_id, _ in joints])
            values = [value for _, value in joints]
        else:
            raise ValueError("无效的 servo_map")
    else:
        ids = _servo_ids(list(range(len(values))), SERVO_COUNT - 1 if unit in ANGLE_UNITS else 9)
    if len(values) != len(ids):
        raise ValueError("角度列表长度与舵机列表不一致")
    return zip(ids, values)


def normalize_payload(payload, *, source, default_speed, calibration=None, preserve_raw=False, raw_output=False):
    """Normalize positions for playback or preserve the existing file representation.

    Playback uses raw output. A position already stored as raw stays exact.
    """
    root = {"frames": payload} if isinstance(payload, list) else payload
    if not isinstance(root, dict) or not isinstance(root.get("frames"), list) or not root["frames"]:
        raise ValueError(f"{source} 缺少动作帧")
    frames = root["frames"]
    root_unit = root.get("joint_angles_unit")
    has_raw = False
    position_count = RAW_SERVO_COUNT if raw_output else SERVO_COUNT
    compact = {
        "joint_angles_unit": "raw" if raw_output else "degree",
        "servo_ids": list(range(position_count)),
        "frames": [],
    }
    for key in ("name", "music"):
        if key in root:
            if not isinstance(root[key], str):
                raise ValueError(f"{source} 的 {key} 必须是字符串")
            compact[key] = root[key]
    if "default_emoji" in root and root["default_emoji"] is not None:
        compact["default_emoji"] = integer(root["default_emoji"], 0, 7, f"{source} 的默认表情")
    first_time = frames[0].get("t", 0) if isinstance(frames[0], dict) else 0
    start_delay = root.get("start_delay", first_time)
    compact["start_delay"] = number(0 if start_delay is None else start_delay, 0, 120, f"{source} 的开始等待")
    tails = []
    for index, frame in enumerate(frames):
        location = f"{source} 第 {index + 1} 帧"
        if not isinstance(frame, dict):
            raise ValueError(f"{location} 必须是对象")
        unit = frame.get("joint_angles_unit", root_unit)
        if unit not in (*ANGLE_UNITS, None, "raw"):
            raise ValueError(f"{location} 不支持角度单位 {unit!r}")
        raw = unit not in ANGLE_UNITS
        has_raw = has_raw or raw
        try:
            declared_ids = root.get("servo_ids")
            if declared_ids is not None:
                declared_ids = _servo_ids(declared_ids, 9 if raw else SERVO_COUNT - 1)
            elif root_unit in ANGLE_UNITS:
                raise ValueError("需要声明 servo_ids")
            joints = _joint_positions(frame, unit, declared_ids)
        except ValueError as error:
            raise ValueError(f"{location}：{error}") from error

        positions = [None] * position_count
        tail = []
        for servo_id, value in joints:
            if value is None:
                continue
            joint = f"{location} 舵机 {servo_id + 1} 目标 {value!r}"
            if raw:
                if isinstance(value, float) and value.is_integer():
                    value = int(value)
                value = integer(value, 0, RAW_POSITION_MAX if raw_output else 65535, joint)
                if raw_output:
                    positions[servo_id] = value
                elif servo_id >= SERVO_COUNT:
                    tail.append((servo_id + 1, value))
                elif not preserve_raw:
                    model = frame.get("robot_model", root.get("robot_model", root.get("device_model", root.get("model"))))
                    anchors = (calibration or {}).get(SERVO_CLAMP_KEYS[servo_id])
                    try:
                        if model is not None and str(model).strip().casefold() != "magos":
                            raise ValueError(f"无法匹配机型 {model!r} 的标定")
                        positions[servo_id] = raw_to_angle(value, anchors)
                    except ValueError as error:
                        raise ValueError(f"{joint}：{error}") from error
            else:
                offset = 90 if unit == "signed_degree" else 0
                degree = integer(value, -offset, 180 - offset, joint) + offset
                if raw_output:
                    anchors = (calibration or {}).get(SERVO_CLAMP_KEYS[servo_id])
                    if anchors is None:
                        raise ValueError(f"{joint}：缺少匹配的舵机标定")
                    raw_position = angle_to_raw(degree, anchors)
                    positions[servo_id] = integer(raw_position, 0, RAW_POSITION_MAX, joint)
                else:
                    positions[servo_id] = degree

        duration = frame.get("duration")
        if duration is None:
            next_frame = frames[index + 1] if index + 1 < len(frames) else None
            if isinstance(next_frame, dict) and "t" in frame and "t" in next_frame:
                duration = number(next_frame["t"], 0, math.inf, "t") - number(frame["t"], 0, math.inf, "t")
            else:
                duration = 1
        speed = frame.get("speed")
        normalized = {
            "joint_angles": positions,
            "duration": number(duration, 0.001, 120, f"{location} 的时长"),
            "speed": integer(default_speed if speed is None else speed, 10, 1000, f"{location} 的实际速度"),
        }
        if "emoji" in frame:
            emoji = frame["emoji"]
            normalized["emoji"] = None if emoji is None else integer(emoji, 0, 7, f"{location} 的表情")
        if frame.get("action_name"):
            normalized["action_name"] = str(frame["action_name"])
        compact["frames"].append(normalized)
        tails.append(sorted(tail))
    return (payload if has_raw and preserve_raw else compact), tails
