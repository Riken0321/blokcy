"""Pure persistence helpers for UI preferences and process-scoped launch URLs."""

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


PREFS_FILENAME = "magos_ui_prefs.json"
LAUNCH_OPEN_PATH = "/magos-open"
DEFAULT_PREFS = {"first_experience_on_launch": False}


def _default_base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[4]


def prefs_path(base_dir=None):
    """Return the source/frozen preference path without touching data.json."""
    if base_dir is not None:
        return Path(base_dir) / "magos_runtime" / PREFS_FILENAME
    if getattr(sys, "frozen", False):
        return _default_base_dir() / PREFS_FILENAME
    return _default_base_dir() / "magos_runtime" / PREFS_FILENAME


def _normalise(payload):
    return {
        "first_experience_on_launch": (
            isinstance(payload, dict)
            and payload.get("first_experience_on_launch") is True
        )
    }


def load_prefs(base_dir=None):
    try:
        with prefs_path(base_dir).open("r", encoding="utf-8") as handle:
            return _normalise(json.load(handle))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return dict(DEFAULT_PREFS)


def save_prefs(first_experience_on_launch, base_dir=None):
    try:
        path = prefs_path(base_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                _normalise({"first_experience_on_launch": first_experience_on_launch}),
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return True
    except OSError:
        return False


def evaluate_launch_show(switch_on, pending, consume):
    """Return (should_show, new_pending). First homepage fetch consumes the process flag."""
    show = bool(switch_on) and bool(pending)
    new_pending = False if consume else bool(pending)
    return show, new_pending


def build_open_url(base_url, launch_id=None):
    """Open a dedicated start path so an existing `/` tab still navigates, then redirect home."""
    del launch_id
    parts = urlsplit(str(base_url))
    return urlunsplit((parts.scheme, parts.netloc, LAUNCH_OPEN_PATH, "", ""))
