"""Local Blockly story export. Never execute generated Python or send device commands."""

import json
import re
from urllib.parse import urlsplit
from datetime import datetime, timezone
from pathlib import Path

from flask import jsonify, request
from opencc import OpenCC

from HttpServer.mylib.Magos import RESET_INITIAL_POSITIONS, get_global_servo_speed_actual
from HttpServer.mylib.story_timeline import compile_timeline
from HttpServer.services.action_catalog import sanitize_name


# Device action codes from magos_python/routers/magos/api/action.py, not database IDs.
ACTIONS = {
    3: "否定", 5: "挥手示意", 7: "行礼", 9: "双手摊开", 17: "欢迎",
    19: "拍肩膀", 21: "挥手告别", 23: "双手抱胸", 33: "安静", 35: "侧身邀请",
    37: "双手放在", 39: "抬左手", 41: "抬右手", 49: "抬双手", 51: "打招呼",
    105: "双手上下运动", 113: "双手伸展运动", 117: "转身运动", 135: "健体操", 137: "八段锦",
}
_BY_NAME = {name: code for code, name in ACTIONS.items()}
_SIMPLIFY = OpenCC("tw2sp")
_NOISE = re.compile(r"[\s《》「」『』。．\.，,、；;：:！!？?…—\-·]+")


class _LocalGroups:
    """Look up only groups actually reached from the program's start block."""

    def __init__(self, directory):
        self.directory = Path(directory).resolve()

    def get(self, name):
        if not name or sanitize_name(name) != name:
            raise ValueError(f"动作组名称无效：{name}")
        path = self.directory / f"{name}.json"
        if path.resolve().parent != self.directory:
            raise ValueError("动作组文件不在当前动作库内")
        try:
            return json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise ValueError(f"无法读取动作组「{name}」，请检查文件内容") from exc


def _words(values):
    if not isinstance(values, list) or not all(isinstance(w, str) for w in values):
        raise ValueError("触发词必须是文字列表")
    return list(dict.fromkeys(w.strip() for w in values if w.strip()))


def _normalize(text):
    return _NOISE.sub("", _SIMPLIFY.convert(text))


def _servo_cues(frames):
    """11.10 #371 每帧都要求完整的六轴原值。未改动的关节沿用上一帧。"""
    position = RESET_INITIAL_POSITIONS[:6]
    default_speed = get_global_servo_speed_actual()
    result = []
    emotion = None
    for frame in frames:
        values = frame.get("joint_angles")
        if values is None:
            # 初始默认表情随首个动作下发，避免为了表情额外发送一次复位姿势。
            if not result:
                continue
        else:
            if all(value is None for value in values[:6]) and any(value is not None for value in values[6:]):
                raise ValueError("六轴格式无法表示头部、底座或身体单独动作")
            for i, value in enumerate(values[:6]):
                if value is not None:
                    position[i] = value
        cue = {"t": frame["t"], "servo": position.copy(), "speed": frame.get("speed", default_speed)}
        if frame["emotion"] != emotion:
            emotion = cue["emotion"] = frame["emotion"]
        result.append(cue)
    if not result:
        raise ValueError("至少需要一个六轴动作")
    return result


def _strict_cues(track, custom_groups):
    """整条时间轴使用一种协议。包含自定义姿势时展开所有组，避免两种帧混用。"""
    if track["strictError"]:
        return _servo_cues(track["cues"])
    resolved = []
    for event in track["strict"]:
        key = event["key"]
        label = track["labels"][key]
        # 同名用户动作可能已重编。同名简繁文件也可能是不同姿势。
        code = None
        if key.startswith("group:") and label not in custom_groups:
            code = _BY_NAME.get(label)
        if code is None:
            return _servo_cues(track["cues"])
        t = event["t"]
        resolved.append({"t": int(t) if t == int(t) else t, "action": code, "emotion": event["emotion"]})
    return resolved


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _export(data, server):
    mode = data.get("format")
    if mode == "simulation":
        return compile_timeline(
            data.get("workspace"), _LocalGroups(server._persistent_actions_group_dir()),
            simulation=True, block=data.get("block"),
        )
    words = _words(data.get("words", []))
    if mode == "preview":
        text = data.get("text", "")
        if not isinstance(text, str):
            raise ValueError("请输入测试语句")
        normalized = _normalize(text)
        terms = [word for word in map(_normalize, words) if word]
        return {"matched": bool(terms) and all(word in normalized for word in terms)}
    if mode not in ("inspect", "full", "strict", "servo") or not isinstance(data.get("workspace"), dict):
        raise ValueError("需要选择导出格式并提供编程工作区")
    track = compile_timeline(data["workspace"], _LocalGroups(server._persistent_actions_group_dir()))
    if mode == "inspect":
        if data.get("servo") is True:
            _servo_cues(track["cues"])  # Validate before uploading any audio.
        return {"cueCount": len(track["cues"]), "music": track["music"]}
    music = track["music"]
    if "musicUrls" in data:
        urls = data["musicUrls"]
        if not isinstance(urls, dict):
            raise ValueError("音乐链接格式错误")
        for event in music:
            if not event["value"]:
                continue
            url = urls.get(event["value"])
            parsed = urlsplit(url) if isinstance(url, str) else None
            if not parsed or parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise ValueError("未取得音乐链接，请重新上传")
            event["value"] = url
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("请填写工程名称")
    name = name.strip()
    if mode == "strict":
        if len(music) > 1 or (music and not music[0]["value"]):
            raise ValueError("11.10 只能引用一首音乐，含切换或停止指令时请下载完整版")
        strict = _strict_cues(track, server._action_catalog.registry_by_id())
    payload = {
        "cues": strict if mode == "strict" else track["cues"],
        "value": music[0]["value"] if music else "",
        "action": "music",
    }
    if mode in ("full", "servo"):
        # Retain leading/trailing waits and music switches even if no pose changes there.
        payload["duration"] = track["duration"]
        if music:
            payload["music"] = music
    if mode == "servo":
        code = data.get("code")
        if not isinstance(code, str) or not re.fullmatch(r"blockly_[0-9a-f]{32}", code):
            raise ValueError("原书编码无效")
        payload["cues"] = _servo_cues(track["cues"])
        return {"tt_holy_story": [{
            "code": code, "name": name, "trigger_words": words, "aliases": [code, name],
            "payload": payload, "is_enabled": True, "is_holy_story": False,
        }]}
    stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    code = "blockly_" + re.sub(r"\s+", "_", name)
    return {"tt_holy_story": [{
        "id": 0 if mode == "strict" else None,
        "code": code, "name": name,
        "trigger_words": _encoded(words),
        "aliases": _encoded([code, name]),
        "payload": _encoded(payload), "is_enabled": False,
        "created_at": stamp if mode == "strict" else None,
        "updated_at": stamp if mode == "strict" else None,
        "is_holy_story": False,
    }]}


def story_export_api(server):
    try:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ValueError("请求内容必须是 JSON 对象")
        return jsonify(_export(data, server))
    except (ValueError, RecursionError) as exc:
        message = "积木嵌套过深，请分段导出" if isinstance(exc, RecursionError) else str(exc)
        return jsonify(message=message), 400
