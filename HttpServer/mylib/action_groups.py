"""Validate MagosAction V2 before importing, saving or scheduling a group."""

import math

from HttpServer.mylib.ble_angle import SERVO_COUNT


SERVO_CLAMP_KEYS = (
    "RightHand", "RightArm", "RightShoulder", "LeftHand", "LeftArm", "LeftShoulder",
)
SERVO_KEYS = (
    "right_hand", "right_arm", "right_shoulder", "left_hand", "left_arm", "left_shoulder",
)
FRAME_BUFFER_S = 0.3
RAW_SERVO_COUNT = 10
PROTOCOL_COMMENT = "MagosAction V2 | UTF-8 | 0~5:右手、右臂、右肩、左手、左臂、左肩 | joint_angles:六个整数角度 -90~90°,0°为中位 | speed:10~1000 | emoji:0~7,null不改变 | 秒:先等start_delay_s,逐帧先表情再六轴,每帧等待0.3+gap_after_s,末帧含收尾"
GROUP_FIELDS = ("_comment", "version", "name", "joint_angles_unit", "servo_ids",
                "music", "start_delay_s", "frame_buffer_s", "frames")
FRAME_FIELDS = {"joint_angles", "speed", "emoji", "gap_after_s"}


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


def validate_group(group, source="动作组"):
    """Only full six-axis V2 frames cross the file/API boundary. Validate before any motion."""
    if not isinstance(group, dict) or type(group.get("version")) is not int or group["version"] != 2:
        raise ValueError(f"{source} 仅支持 MagosAction V2")
    if group.keys() != set(GROUP_FIELDS):
        raise ValueError(f"{source} V2 字段不符：{', '.join(sorted(set(group) ^ set(GROUP_FIELDS)))}")
    for key in ("name", "_comment", "music"):
        if not isinstance(group[key], str) or (key != "music" and not group[key].strip()):
            raise ValueError(f"{source} 的 {key} 无效")
    ids = group["servo_ids"]
    if group["joint_angles_unit"] != "signed_degree" or ids != list(range(SERVO_COUNT)) or any(type(i) is not int for i in ids):
        raise ValueError(f"{source} 必须使用 signed_degree 和固定舵机顺序 [0,1,2,3,4,5]")
    number(group["start_delay_s"], 0, 120, f"{source} 的开始等待")
    number(group["frame_buffer_s"], FRAME_BUFFER_S, FRAME_BUFFER_S, f"{source} 的每帧缓冲")
    if not isinstance(group["frames"], list) or not group["frames"]:
        raise ValueError(f"{source} 缺少动作帧")
    for i, frame in enumerate(group["frames"], 1):
        location = f"{source} 第 {i} 帧"
        if not isinstance(frame, dict) or frame.keys() != FRAME_FIELDS:
            raise ValueError(f"{location} 必须且只能包含 joint_angles、speed、emoji、gap_after_s")
        angles = frame["joint_angles"]
        if not isinstance(angles, list) or len(angles) != SERVO_COUNT:
            raise ValueError(f"{location} 需要六个角度")
        for j, angle in enumerate(angles):
            integer(angle, -90, 90, f"{location} 舵机 ID {j} 角度")
        integer(frame["speed"], 10, 1000, f"{location} 速度")
        if frame["emoji"] is not None:
            integer(frame["emoji"], 0, 7, f"{location} 表情")
        number(frame["gap_after_s"], 0.05, 120, f"{location} 间隔")
    result = {key: group[key] for key in GROUP_FIELDS}
    if not result["_comment"].startswith(PROTOCOL_COMMENT):
        result["_comment"] = PROTOCOL_COMMENT + " | " + result["_comment"]
    return result


def frame_positions(frame, calibration):
    """Convert signed targets once, only at the controller / timeline boundary."""
    return [angle_to_raw(angle + 90, calibration[key])
            for angle, key in zip(frame["joint_angles"], SERVO_CLAMP_KEYS)]
