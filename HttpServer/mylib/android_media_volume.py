"""Android host STREAM_MUSIC volume adapter.

The Android bridge is imported lazily so desktop hosts can start the Flask
server without pyjnius being installed.
"""

from __future__ import annotations

import os
import platform
import sys
import threading
from typing import Any, Dict, Optional, Tuple


LEVEL_MIN = 0
LEVEL_MAX = 10
STREAM_NAME = "STREAM_MUSIC"


def clamp(value: int, lower: int, upper: int) -> int:
    return max(lower, min(upper, int(value)))


def level_to_index(level: int, max_index: int) -> int:
    """Map UI level 0..10 to an Android index using round-half-up."""
    maximum = max(0, int(max_index))
    normalized_level = clamp(level, LEVEL_MIN, LEVEL_MAX)
    return clamp((normalized_level * maximum + 5) // 10, 0, maximum)


def index_to_level(index: int, max_index: int) -> int:
    """Map an Android index to UI level 0..10 using round-half-up."""
    maximum = max(0, int(max_index))
    if maximum == 0:
        return 0
    normalized_index = clamp(index, 0, maximum)
    return clamp((2 * LEVEL_MAX * normalized_index + maximum) // (2 * maximum), LEVEL_MIN, LEVEL_MAX)


def is_android_host() -> bool:
    """Return true only when the Python process is running in an Android host."""
    if sys.platform.lower() == "android" or platform.system().lower() == "android":
        return True
    return any(
        os.environ.get(name)
        for name in ("ANDROID_ARGUMENT", "ANDROID_PRIVATE", "ANDROID_BOOTLOGO")
    )


class AndroidMediaVolume:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._audio_manager: Optional[Any] = None
        self._stream_id: Optional[int] = None
        self._load_error: Optional[str] = None

    def _load(self) -> bool:
        with self._lock:
            if self._audio_manager is not None and self._stream_id is not None:
                return True
            if self._load_error is not None:
                return False
            if not is_android_host():
                self._load_error = "not_android_host"
                return False

            try:
                from jnius import autoclass  # type: ignore

                audio_manager_class = autoclass("android.media.AudioManager")
                context_class = autoclass("android.content.Context")
                try:
                    activity_class = autoclass("org.kivy.android.PythonActivity")
                except Exception:
                    activity_class = autoclass("org.renpy.android.PythonActivity")
                activity = activity_class.mActivity
                manager = activity.getSystemService(context_class.AUDIO_SERVICE)
                if manager is None:
                    raise RuntimeError("AudioManager service unavailable")
                self._audio_manager = manager
                self._stream_id = int(audio_manager_class.STREAM_MUSIC)
                return True
            except Exception as exc:
                self._load_error = f"{type(exc).__name__}: {exc}"
                return False

    def _unsupported(self) -> Tuple[Dict[str, Any], int]:
        detail = self._load_error or "android_bridge_unavailable"
        return (
            {
                "supported": False,
                "level": None,
                "max_index": None,
                "stream": STREAM_NAME,
                "code": 200,
                "msg": f"unsupported: {detail}",
            },
            200,
        )

    def get(self) -> Tuple[Dict[str, Any], int]:
        if not self._load():
            return self._unsupported()
        try:
            with self._lock:
                maximum = max(0, int(self._audio_manager.getStreamMaxVolume(self._stream_id)))
                current = clamp(
                    int(self._audio_manager.getStreamVolume(self._stream_id)),
                    0,
                    maximum,
                )
            return (
                {
                    "supported": True,
                    "level": index_to_level(current, maximum),
                    "max_index": maximum,
                    "stream": STREAM_NAME,
                    "code": 200,
                    "msg": "ok",
                },
                200,
            )
        except Exception as exc:
            return (
                {
                    "supported": True,
                    "level": None,
                    "max_index": None,
                    "stream": STREAM_NAME,
                    "code": 500,
                    "msg": f"read_failed: {type(exc).__name__}: {exc}",
                },
                500,
            )

    def set(self, level: Any) -> Tuple[Dict[str, Any], int]:
        if isinstance(level, bool) or not isinstance(level, int):
            return self._bad_level("level must be an integer")
        if level < LEVEL_MIN or level > LEVEL_MAX:
            return self._bad_level("level out of range [0,10]")
        if not self._load():
            return self._unsupported()
        try:
            with self._lock:
                maximum = max(0, int(self._audio_manager.getStreamMaxVolume(self._stream_id)))
                target = level_to_index(level, maximum)
                self._audio_manager.setStreamVolume(self._stream_id, target, 0)
                current = clamp(
                    int(self._audio_manager.getStreamVolume(self._stream_id)),
                    0,
                    maximum,
                )
            return (
                {
                    "supported": True,
                    "level": index_to_level(current, maximum),
                    "max_index": maximum,
                    "stream": STREAM_NAME,
                    "code": 200,
                    "msg": "ok",
                },
                200,
            )
        except Exception as exc:
            return (
                {
                    "supported": True,
                    "level": None,
                    "max_index": None,
                    "stream": STREAM_NAME,
                    "code": 500,
                    "msg": f"write_failed: {type(exc).__name__}: {exc}",
                },
                500,
            )

    @staticmethod
    def _bad_level(message: str) -> Tuple[Dict[str, Any], int]:
        return (
            {
                "supported": False,
                "level": None,
                "max_index": None,
                "stream": STREAM_NAME,
                "code": 400,
                "msg": message,
            },
            400,
        )


_MEDIA_VOLUME = AndroidMediaVolume()


def get_media_volume() -> Tuple[Dict[str, Any], int]:
    return _MEDIA_VOLUME.get()


def set_media_volume(level: Any) -> Tuple[Dict[str, Any], int]:
    return _MEDIA_VOLUME.set(level)
