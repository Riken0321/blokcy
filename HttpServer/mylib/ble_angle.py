"""The desktop wire format for the six arm servos."""

from struct import pack

OP = 0x0B
CAPABILITIES = 0xFE
WRITE = 0xFF
VERSION = 1
SERVO_COUNT = 6
SERVO_MASK = (1 << SERVO_COUNT) - 1
ITEM_BYTES = 6
REPLY_BYTES = {CAPABILITIES: 6, WRITE: 4}


class MotionProtocolError(RuntimeError):
    pass


class AngleProtocolError(MotionProtocolError):
    pass


def frame_size(item_count):
    return 9 + ITEM_BYTES * item_count


def packet(target, data):
    return bytes((0xAA, 0x55, OP, target, len(data))) + data + b"\x0d\x0a"


def encode_items(commands):
    items = sorted(commands)
    addresses = tuple(item[0] for item in items)
    if not 1 <= len(items) <= SERVO_COUNT or len(set(addresses)) != len(addresses):
        raise ValueError("角度指令要求 1～6 个不同的舵机地址")
    for address, angle, speed in items:
        if type(address) is not int or not 1 <= address <= SERVO_COUNT:
            raise ValueError("角度协议只支持舵机 1～6")
        if type(angle) is not int or not 0 <= angle <= 180:
            raise ValueError(f"舵机 {address} 的角度必须是 0～180 的整数")
        if type(speed) is not int or not 10 <= speed <= 1000:
            raise ValueError(f"舵机 {address} 的实际速度必须是 10～1000 的整数")
    return addresses, b"".join(pack("<BBHH", address, 4, angle, speed) for address, angle, speed in items)
