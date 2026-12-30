"""从 Blockly 工作区静态编排导出和预览时间轴，不执行生成的 Python。"""

import math
from decimal import Decimal

from HttpServer.mylib import action_groups
from HttpServer.mylib.Magos import MagosRobot, get_global_servo_speed_actual, interpolate_servo_position


_GAP = Decimal("0.1")
_MAX_STEPS = 10000
_MAX_CUES = 50000
_JOINTS = (*action_groups.SERVO_CLAMP_KEYS, "Header", "Base", "Body")
_JOINT_NAMES = ("右手", "右臂", "右肩", "左手", "左臂", "左肩", "头部", "底座", "身体")


def _object(value):
    if not isinstance(value, dict):
        raise ValueError("积木数据格式不正确，请检查工作区")
    return value


def _child(block, name):
    inputs = _object(block.get("inputs", {}))
    slot = _object(inputs.get(name, {}))
    # Blockly 同时保存被覆盖的默认值和用户接入的值，优先使用实际连上的积木。
    return slot.get("block") or slot.get("shadow")


def _enabled(block):
    return block.get("enabled") is not False and not block.get("disabledReasons") and not block.get("disabled")


def _location(block):
    return f"积木 {block.get('type', '未知')}（{block.get('id', '无编号')}）"


def _number(value, field):
    try:
        number = float(value) if isinstance(value, (int, float, str)) and not isinstance(value, bool) else math.nan
    except (ValueError, OverflowError):
        number = math.nan
    if not math.isfinite(number):
        raise ValueError(f"{field}必须为有效数字")
    return number


def _constant(block):
    """只读取确定的常量。键盘输入、变量和其他运行时值均不能猜测。"""
    if not block:
        raise ValueError("缺少常量输入，无法确定执行路径")
    block = _object(block)
    fields = _object(block.get("fields", {}))
    if _enabled(block):
        if block.get("type") == "math_number":
            return _number(fields.get("NUM"), "数值")
        if block.get("type") == "logic_boolean" and fields.get("BOOL") in ("TRUE", "FALSE"):
            return fields["BOOL"] == "TRUE"
    raise ValueError(f"{_location(block)} 无法静态确定，不能导出")


def _branch(block):
    inputs = _object(block.get("inputs", {}))
    index = 0
    while f"IF{index}" in inputs or index == 0:
        condition = _constant(_child(block, f"IF{index}"))
        if not isinstance(condition, bool):
            raise ValueError("条件必须是确定的布尔值")
        if condition:
            return _child(block, f"DO{index}")
        index += 1
    return _child(block, "ELSE")


def _steps(workspace):
    """沿开始积木的 next 链逐次展开调用，游离积木和未调用的函数不参与导出。"""
    top = _object(_object(workspace).get("blocks", {})).get("blocks", [])
    if not isinstance(top, list):
        raise ValueError("工作区缺少积木列表")
    starts, procedures = [], {}
    for block in top:
        if not _enabled(_object(block)):
            continue
        if block.get("type") == "magos_program_start":
            starts.append(block)
        elif block.get("type") == "procedures_defnoreturn":
            name = _object(block.get("fields", {})).get("NAME")
            if isinstance(name, str):
                procedures[name] = block
    if len(starts) != 1:
        raise ValueError("请在工作区保留一个有效的程序开始积木")

    remaining = _MAX_STEPS

    def walk(block, calls=(), depth=0):
        nonlocal remaining
        if depth > 64:
            raise ValueError("积木或函数嵌套过深，无法导出")
        while block is not None:
            current = _object(block)
            block = _object(current.get("next", {})).get("block")
            remaining -= 1
            if remaining < 0:
                raise ValueError(f"{_location(current)} 展开后超过 {_MAX_STEPS} 步，请减少循环次数")
            if not _enabled(current):
                continue
            kind = current.get("type")
            fields = _object(current.get("fields", {}))
            if kind == "magos_program_end":
                return
            if kind == "procedures_callnoreturn":
                state = _object(current.get("extraState", {}))
                name = state.get("name", fields.get("NAME"))
                if not isinstance(name, str) or name not in procedures:
                    raise ValueError(f"{_location(current)} 找不到函数「{name}」")
                if name in calls:
                    raise ValueError(f"函数「{name}」递归调用，无法导出")
                if current.get("inputs") or state.get("params"):
                    raise ValueError(f"函数「{name}」带参数，无法静态展开")
                yield from walk(_child(procedures[name], "STACK"), (*calls, name), depth + 1)
            elif kind in ("controls_repeat", "controls_repeat_ext"):
                times = fields.get("TIMES") if kind == "controls_repeat" else _constant(_child(current, "TIMES"))
                count = _number(times, "循环次数")
                if not count.is_integer() or not 0 <= count <= remaining:
                    raise ValueError(f"{_location(current)} 循环次数必须为非负整数，展开后不能超过 {_MAX_STEPS} 步")
                body = _child(current, "DO")
                if body:
                    for _ in range(int(count)):
                        yield from walk(body, calls, depth + 1)
            elif kind == "controls_if":
                yield from walk(_branch(current), calls, depth + 1)
            else:
                yield current

    yield from walk(_object(starts[0].get("next", {})).get("block"))


def _simulation_angles(positions):
    angles = []
    for key, value in zip(action_groups.SERVO_CLAMP_KEYS, positions):
        if value is None:
            angles.append(None)
            continue
        # 部分旧动作的原值超出标定端点，仅在模型上限制到可显示的角度。
        anchors = MagosRobot.ServerClamp[key]
        bounded = max(min(anchors), min(max(anchors), value))
        angles.append(action_groups.raw_to_angle(bounded, anchors))
    return angles


class _Timeline:
    """导出和预览共用编排时钟。"""

    def __init__(self, groups, simulation):
        self.groups = groups
        self.simulation = simulation
        self.pose_id = None
        self.normalized = {}
        self.time = Decimal(0)
        self.group_end = None
        self.robot = None
        self.emotion = 0
        self.expressions = []
        self.pose = {}
        self.cues = []
        self.strict = []
        self.labels = {}
        self.music = []

    def _expression(self, value, block_id, *, explicit=False):
        self.emotion = value
        if not self.simulation:
            return
        # 动作组经常在连续帧里保存同一个表情，不要每帧重播入场。
        if not explicit and value != 7 and self.expressions and self.expressions[-1]["emotion"] == value:
            return
        self.expressions.append({"t": float(self.time), "emotion": value, "blockId": block_id})

    def _frame(self, name, positions, duration, block_id, speed=None):
        # 同一时刻紧邻动作的表情可直接写入该动作。其余表情保留独立时间点。
        stamp = float(self.time)
        if self.cues and self.cues[-1] == {"t": stamp, "emotion": self.emotion}:
            self.cues.pop()
        cue = {"t": stamp, "action_name": name, "emotion": self.emotion}
        if self.simulation:
            cue.update(blockId=block_id, angles=_simulation_angles(positions))
            if speed is None:
                speed = get_global_servo_speed_actual()
        else:
            cue.update(joint_angles_unit="raw", joint_angles=positions)
        cue["duration"] = duration
        if speed is not None:
            cue["speed"] = speed
        self.cues.append(cue)

    def _action(self, key, label):
        self.labels[key] = label
        self.strict.append({"t": float(self.time), "key": key, "emotion": self.emotion})

    def _flush_pose(self, duration):
        """同刻不同关节只生成一个姿势，按桌面顺序编号，未设置的位置留空。"""
        if not self.pose:
            return
        positions = [None] * action_groups.RAW_SERVO_COUNT
        labels = []
        for joint, angle in sorted(self.pose.items()):
            if joint < len(action_groups.SERVO_CLAMP_KEYS):
                anchors = MagosRobot.ServerClamp[_JOINTS[joint]]
                positions[joint] = action_groups.angle_to_raw(math.floor(angle + 0.5), anchors)
            else:
                positions[joint] = int(interpolate_servo_position(angle, MagosRobot.ServerClamp["Header"]))
            # Blockly 的角度盘以中位为 0°，导出仍沿用原来的 0..180 标签。
            display = angle - 90 if self.simulation else angle
            labels.append(f"{_JOINT_NAMES[joint]}{display:g}°")
        name = "、".join(labels)
        key = "servo:" + ",".join(f"{joint}={positions[joint]}" for joint in sorted(self.pose))
        self._action(key, name)
        self._frame(name, positions, float(duration), self.pose_id)
        self.pose.clear()

    def _group(self, name, block_id):
        """按调用实例保留一次严格版动作，完整轨沿用桌面端归一化后的每一帧。"""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("未选择动作组")
        if name not in self.normalized:
            source = self.groups.get(name)
            if source is None:
                raise ValueError(f"找不到动作组「{name}」")
            self.normalized[name] = action_groups.validate_group(source, name)
        group = self.normalized[name]
        if len(self.cues) + len(group["frames"]) > _MAX_CUES:
            raise ValueError(f"动作组「{name}」展开后超过 {_MAX_CUES} 帧，请减少循环次数")
        delay = Decimal(str(group["start_delay_s"]))
        if not delay and (self.group_end == self.time or self.pose):
            delay = _GAP
        self._flush_pose(delay)
        self.time += delay
        for index, frame in enumerate(group["frames"]):
            emoji = frame["emoji"]
            if emoji is not None:
                self._expression(emoji, block_id)
            if index == 0:
                self._action("group:" + name, name)
            # The story timeline includes the same per-frame scheduling budget as playback.
            duration = Decimal(str(group["frame_buffer_s"])) + Decimal(str(frame["gap_after_s"]))
            positions = action_groups.frame_positions(frame, MagosRobot.ServerClamp)
            self._frame(name, positions + [None] * (action_groups.RAW_SERVO_COUNT - len(positions)),
                        float(duration), block_id, frame["speed"])
            self.time += duration
        self.group_end = self.time

    def add(self, block):
        kind = block.get("type")
        if not isinstance(kind, str) or not kind:
            raise ValueError("缺少积木类型，请检查工作区")
        fields = _object(block.get("fields", {}))
        slot = fields.get("robotId")
        if self.simulation and slot in ("", "__none__"):
            slot = None
        if slot is not None:
            if not isinstance(slot, str) or not slot.strip() or slot == "__none__":
                raise ValueError("未选择机器人")
            if self.robot is not None and self.robot != slot:
                raise ValueError("同一时间轴不能包含多个机器人机位")
            self.robot = slot
        if kind == "magos_time":
            seconds = _number(fields.get("_time"), "等待时间")
            if seconds < 0:
                raise ValueError("等待时间不能为负数")
            if seconds:
                self._flush_pose(seconds)
                self.time += Decimal(str(seconds))
        elif kind == "animations_start":
            self._group(fields.get("actions_name"), block.get("id"))
        elif kind == "ServoControl":
            servo = fields.get("servoIndex")
            if not isinstance(servo, str) or servo.removeprefix("magos.") not in _JOINTS:
                raise ValueError(f"无法识别舵机「{servo}」")
            joint = _JOINTS.index(servo.removeprefix("magos."))
            if joint in self.pose:
                self._flush_pose(_GAP)
                self.time += _GAP
            if not self.pose:
                self.pose_id = block.get("id")
            self.pose[joint] = max(0, min(180, _number(fields.get("angle"), "舵机角度")))
        elif kind == "change_emoji":
            value = _number(fields.get("emoji_index"), "表情编号")
            if not value.is_integer() or not 0 <= value <= 10:
                raise ValueError("表情编号必须是 0 到 10 的整数")
            self._expression(int(value), block.get("id"), explicit=True)
            self.cues.append({"t": float(self.time), "emotion": self.emotion})
        elif kind in ("play_background_audio", "stop_background_audio"):
            value = ""
            if kind == "play_background_audio":
                value = fields.get("background_audio_index")
                if isinstance(value, dict):
                    source = value.get("active")
                    if source == "local":
                        if self.simulation:
                            name = value.get("localPreview")
                            if not isinstance(name, str) or not name.strip():
                                raise ValueError("请选择本机 MP3")
                            self.music.append({"t": float(self.time), "value": name, "localPreview": True})
                        return
                    if source != "device" or value.get("deviceSlot") != slot:
                        raise ValueError("请在背景音乐积木中选择当前设备的歌曲")
                    value = value.get("deviceName")
                if not isinstance(value, str) or value.strip() in ("", "__MAGOS_FAKE_MUSIC_HINT__", "以下是假列表"):
                    raise ValueError("请选择要播放的背景音乐")
            self.music.append({"t": float(self.time), "value": value})
        else:
            raise ValueError("不能静态导出该积木，请改为确定的顺序动作、等待或重复次数")

    def finish(self):
        self._flush_pose(0)
        if not self.cues and not (self.simulation and self.music):
            raise ValueError("没有可导出的动作或表情，请检查程序开始积木下连接的内容")
        if not math.isfinite(float(self.time)):
            raise ValueError("编排总时长过大，请减少等待时间")
        if self.simulation:
            poses = [cue for cue in self.cues if any(a is not None for a in cue.get("angles", ()))]
            return {"cues": poses, "expressions": self.expressions, "music": self.music,
                    "duration": float(self.time)}
        error = "" if self.strict else "严格版至少需要一个动作，请下载完整版"
        for cue in self.cues:
            if "joint_angles" not in cue and cue != {"t": 0, "emotion": 0}:
                error = f"{cue['t']:g} 秒的独立表情缺少同一时刻的动作，严格版无法表示，请下载完整版"
                break
        return {
            "cues": self.cues, "strict": self.strict, "labels": self.labels,
            "music": self.music, "duration": float(self.time), "strictError": error,
        }


def compile_timeline(workspace, groups, *, simulation=False, block=None):
    """只按执行路径从 groups 读取所需动作组，不访问硬件、脚本或文件。"""
    timeline = _Timeline(groups, simulation)
    if simulation and block is not None:
        if _object(block).get("type") not in ("ServoControl", "animations_start", "change_emoji"):
            raise ValueError("单块预览只支持舵机、动作组和表情积木")
        steps = (block,)
    else:
        steps = _steps(workspace)
    for block in steps:
        try:
            timeline.add(block)
        except ValueError as error:
            raise ValueError(f"{_location(block)}：{error}") from error
    return timeline.finish()
