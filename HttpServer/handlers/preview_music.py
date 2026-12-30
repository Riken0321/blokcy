"""Local Blockly preview audio, independent of BLE transfer and device storage."""

import hashlib
import re
import threading
from functools import wraps
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

import requests
from flask import jsonify, request, send_file, url_for
from werkzeug.exceptions import HTTPException

from HttpServer.handlers.network import CLOUD_PROXY_BASE_URL, CLOUD_PROXY_TIMEOUT_SECONDS
from HttpServer.mylib.data_paths import get_data_root

_CLOUD = CLOUD_PROXY_BASE_URL + "/api"
_upload_lock = threading.Lock()


def _errors(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except HTTPException as exc:
            return jsonify(message=exc.description), exc.code
        except requests.RequestException:
            return jsonify(message="云端音乐服务暂时不可用"), 502
        except OSError:
            return jsonify(message="本地音乐文件读写失败"), 500

    return wrapped


def _name(value):
    if not isinstance(value, str):
        return ""
    if _link(value):
        return value
    return re.sub(r"(?i)\.mp3$", "", " ".join(value.split())).strip().casefold()


def _link(value):
    if not isinstance(value, str) or "\\" in value:
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme in ("http", "https") and parsed.hostname and not parsed.username:
            return value
    except ValueError:
        pass
    return None


def _root():
    return Path(get_data_root()) / "preview_music"


def _cached(name):
    return _root() / (hashlib.sha256(name.encode()).hexdigest() + ".mp3")


def _static_mp3(server, filename):
    if not re.fullmatch(r'[^/\\:\x00]+\.mp3', filename, re.I):
        return None
    path = Path(server._music_static_dir()) / filename
    if path.is_file() and not path.is_symlink() and path.stat().st_size:
        return path
    return None


def _resolve(server, name):
    path = _cached(name)
    if path.is_file() and not path.is_symlink() and path.stat().st_size:
        return path
    if _link(name):
        return name
    manifest = server._load_music_manifest()
    remote = None
    for songs in manifest.get("music_by_slot", {}).values():
        for song in songs:
            if not isinstance(song, dict) or _name(song.get("name")) != name:
                continue
            url = str(song.get("url") or "").strip()
            remote = remote or _link(url)
            path = _static_mp3(server, re.sub(r"^(?:\.?/)?static/", "", url))
            if path:
                return path
    return _static_mp3(server, name + ".mp3") or remote


def _local_url(name, path):
    return url_for("preview_music_audio", name=name, v=path.stat().st_mtime_ns)


def _mp3_header(stream):
    # Skip an optional ID3v2 tag and check for a Layer III frame.
    tag = stream.read(10)
    offset = 0
    if tag.startswith(b"ID3"):
        if len(tag) < 10 or any(n >= 128 for n in tag[6:]):
            return False
        for n in tag[6:]:
            offset = offset * 128 + n
        offset += 10
    stream.seek(offset)
    frame = stream.read(5)
    stream.seek(0)
    return (len(frame) == 5 and frame[0] == 255 and frame[1] & 0xE6 == 0xE2
            and frame[1] & 0x18 != 8 and frame[2] >> 4 != 15 and frame[2] & 12 != 12)


@_errors
def preview_music(server):
    raw = request.form.get("name") if request.method == "POST" else request.args.get("name")
    name = _name(raw)
    if not name:
        return jsonify(message="缺少音乐名称"), 400
    if request.method == "GET":
        source = _resolve(server, name)
        return jsonify(url=_local_url(name, source) if isinstance(source, Path) else source)

    file = request.files.get("file")
    if not file or not file.filename.lower().endswith(".mp3") or not _mp3_header(file.stream):
        return jsonify(message="请选择有效的 MP3 文件"), 400
    path = _cached(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        file.save(temporary)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return jsonify(url=_local_url(name, path))


@_errors
def preview_music_audio(server):
    name = _name(request.args.get("name"))
    path = _resolve(server, name) if name else None
    if not isinstance(path, Path):
        return jsonify(message="未找到本地音乐"), 404
    return send_file(path, mimetype="audio/mpeg", conditional=True)


def _cloud_data(response):
    if response.status_code in (401, 403):
        return None
    if response.status_code == 200:
        body = response.json()
        if isinstance(body, dict) and body.get("code") == 200 and isinstance(body.get("data"), dict):
            return body["data"]
    raise requests.RequestException()


@_errors
def preview_music_upload(server):
    auth = request.headers.get("Authorization", "").strip()
    unauthorized = jsonify(message="请先登录云端账号"), 401
    if not re.fullmatch(r"Bearer \S+", auth, re.I):
        return unauthorized
    body = request.get_json(silent=True)
    name = _name(body.get("name")) if isinstance(body, dict) else ""
    if not name:
        return jsonify(message="缺少音乐名称"), 400
    options = dict(headers={"Authorization": auth}, timeout=CLOUD_PROXY_TIMEOUT_SECONDS, allow_redirects=False)
    user = _cloud_data(requests.get(f"{_CLOUD}/auth/me", **options))
    if user is None:
        return unauthorized
    if not isinstance(user.get("id"), int):
        return jsonify(message="云端用户信息无效"), 502
    path = _resolve(server, name)
    if not isinstance(path, Path):
        return jsonify(message="未找到本地音乐，请先选择 MP3 文件"), 404

    with path.open("rb") as audio, _upload_lock:
        digest = hashlib.file_digest(audio, "sha256").hexdigest()
        cache = _root() / "uploads"
        if _CLOUD != "https://magos.cenjiawen.com/api":
            cache /= hashlib.sha256(_CLOUD.encode()).hexdigest()
        record = cache / str(user["id"]) / digest
        if record.is_file():
            url = _link(record.read_text(encoding="utf-8"))
            if url:
                return jsonify(url=url)
        record.parent.mkdir(parents=True, exist_ok=True)
        audio.seek(0)
        files = {"file": (f"{digest}.mp3", audio, "audio/mpeg")}
        result = _cloud_data(requests.post(f"{_CLOUD}/common/upload", files=files, **options))
        if result is None:
            return unauthorized
        url = _link(result.get("url")) or _link(result.get("full_path"))
        if not url:
            return jsonify(message="云端未返回有效的音乐链接"), 502
        record.write_text(url, encoding="utf-8")
        return jsonify(url=url)
