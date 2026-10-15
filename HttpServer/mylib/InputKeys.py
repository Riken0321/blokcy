"""Global single-key edge detection for Blockly programs."""

import threading
import time
import sys
from pathlib import Path
from typing import Callable, Optional


KEY_ALIASES = {
    "spacebar": "space",
    "return": "enter",
    "escape": "esc",
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
}
SUPPORTED_KEYS = {
    *"abcdefghijklmnopqrstuvwxyz0123456789",
    "space", "up", "down", "left", "right", "enter", "esc",
}


def normalize_input_key(value: str) -> str:
    token = str(value or "").strip().lower()
    token = KEY_ALIASES.get(token, token)
    return token if token in SUPPORTED_KEYS else ""


class KeyPressTracker:
    """Capture global key-down edges and consume each edge exactly once."""

    def __init__(
        self,
        stop_checker: Optional[Callable[[], bool]] = None,
        consume_callback: Optional[Callable[[str, str, str], None]] = None,
    ):
        self._condition = threading.Condition()
        self._held = set()
        self._pending = set()
        self._pending_source = {}
        self._listener = None
        self._running = False
        self._available = False
        self._last_error = ""
        self._stop_checker = stop_checker
        self._consume_callback = consume_callback

    @property
    def running(self):
        return self._running

    @property
    def last_error(self):
        return self._last_error

    def start(self) -> bool:
        if self._running:
            return True
        self._inject_local_vendor_path()
        try:
            from pynput import keyboard
        except Exception as exc:
            self._last_error = f"pynput unavailable: {exc}"
            self._available = False
            self._running = False
            return False
        try:
            self._listener = keyboard.Listener(
                on_press=self._on_press,
                on_release=self._on_release,
            )
            self._listener.daemon = True
            self._listener.start()
            self._available = True
            self._running = True
            self._last_error = ""
            return True
        except Exception as exc:
            self._listener = None
            self._available = False
            self._running = False
            self._last_error = str(exc)
            return False

    @staticmethod
    def _inject_local_vendor_path() -> None:
        vendor = Path(__file__).resolve().parent.parent.parent / "_vendor"
        if vendor.is_dir() and str(vendor) not in sys.path:
            sys.path.insert(0, str(vendor))

    def stop(self) -> None:
        listener = self._listener
        self._listener = None
        self._running = False
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                pass
        with self._condition:
            self._held.clear()
            self._pending.clear()
            self._pending_source.clear()
            self._condition.notify_all()

    def _notify_consumed(self, token: str, source: str, consumer: str) -> None:
        if self._consume_callback is None:
            return
        try:
            self._consume_callback(token, source, consumer)
        except Exception:
            # Logging must never break a Blockly program consuming an edge.
            pass

    def pressed(self, key: str) -> bool:
        token = normalize_input_key(key)
        if not token or not self._available:
            return False
        with self._condition:
            if token not in self._pending:
                return False
            self._pending.remove(token)  # edge-triggered: read then clear
            source = self._pending_source.pop(token, "tracker")
        self._notify_consumed(token, source, "pressed")
        return True

    def wait(self, key: str, timeout: Optional[float] = None) -> bool:
        token = normalize_input_key(key)
        if not token or not self._available:
            return False
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        with self._condition:
            while True:
                if token in self._pending:
                    self._pending.remove(token)  # edge-triggered: read then clear
                    source = self._pending_source.pop(token, "tracker")
                    break
                if self._is_stopped():
                    return False
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return False
                    self._condition.wait(timeout=min(remaining, 0.1))
                else:
                    self._condition.wait(timeout=0.1)
        self._notify_consumed(token, source, "wait")
        return True

    def feed_key_press(self, key: str, source: str = "tracker") -> None:
        """Record a normalized key edge; used by deterministic runtime tests."""
        self._record_press(normalize_input_key(key), source)

    def feed_key_release(self, key: str) -> None:
        token = normalize_input_key(key)
        with self._condition:
            self._held.discard(token)

    def clear_key(self, key: str) -> None:
        """Discard a key edge and held state without reporting a consumer."""
        token = normalize_input_key(key)
        if not token:
            return
        with self._condition:
            self._pending.discard(token)
            self._pending_source.pop(token, None)
            self._held.discard(token)
            self._condition.notify_all()

    def _is_stopped(self) -> bool:
        try:
            return bool(self._stop_checker and not self._stop_checker())
        except Exception:
            return True

    def _record_press(self, token: str, source: str = "tracker") -> None:
        if not token:
            return
        with self._condition:
            if token in self._held:
                return
            self._held.add(token)
            self._pending.add(token)
            self._pending_source[token] = source or "tracker"
            self._condition.notify_all()

    def _on_press(self, key) -> None:
        self._record_press(self._key_to_token(key), "pynput")

    def _on_release(self, key) -> None:
        token = self._key_to_token(key)
        with self._condition:
            self._held.discard(token)

    def _key_to_token(self, key) -> str:
        try:
            from pynput import keyboard
        except Exception:
            return ""
        char = getattr(key, "char", None)
        if isinstance(char, str) and char:
            token = normalize_input_key(char)
            if token:
                return token
        key_map = {
            keyboard.Key.space: "space",
            keyboard.Key.up: "up",
            keyboard.Key.down: "down",
            keyboard.Key.left: "left",
            keyboard.Key.right: "right",
            keyboard.Key.enter: "enter",
            keyboard.Key.esc: "esc",
        }
        return key_map.get(key, "")
