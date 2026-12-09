"""Central writable user-data root for Magos.

Frozen builds: MAGOS_DATA_DIR (if non-empty) else %LOCALAPPDATA%\\Magos
(fallback ~/AppData/Local/Magos). Source / py app.py keeps magos_runtime /
HttpServer paths elsewhere; this module is the only place that may read
legacy paths beside the executable for one-time migration.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys

logger = logging.getLogger(__name__)

_ENV_DATA_DIR = "MAGOS_DATA_DIR"
_ROOT_NAME = "Magos"


def get_data_root() -> str:
    """Return the absolute user-data root (does not create directories)."""
    override = (os.environ.get(_ENV_DATA_DIR) or "").strip()
    if override:
        return os.path.abspath(override)
    local = (os.environ.get("LOCALAPPDATA") or "").strip()
    if local:
        return os.path.join(local, _ROOT_NAME)
    return os.path.join(os.path.expanduser("~"), "AppData", "Local", _ROOT_NAME)


def ensure_data_root() -> str:
    """Create the data root if needed; return absolute path.

    Raises OSError when the root cannot be created (callers must not
    silently fall back to writing beside the executable).
    """
    root = get_data_root()
    os.makedirs(root, exist_ok=True)
    return root


def data_json_path() -> str:
    return os.path.join(get_data_root(), "data.json")


def actions_group_dir() -> str:
    return os.path.join(get_data_root(), "actions_group")


def runtime_dir() -> str:
    return os.path.join(get_data_root(), "runtime")


def user_registry_path() -> str:
    return os.path.join(runtime_dir(), "action_group_user_registry.json")


def ui_prefs_path() -> str:
    return os.path.join(get_data_root(), "magos_ui_prefs.json")


def blockly_programs_dir() -> str:
    return os.path.join(get_data_root(), "blockly_programs")


def ota_cloud_dir() -> str:
    return os.path.join(get_data_root(), "云端OTA")


def shortcut_runtime_dir() -> str:
    return os.path.join(get_data_root(), "magos_runtime")


def _legacy_exe_dir() -> str:
    """Only for migrate_legacy_beside_exe; business code must not call this."""
    if not getattr(sys, "frozen", False):
        return ""
    return os.path.dirname(sys.executable) or ""


def _actions_group_nonempty(path: str) -> bool:
    if not os.path.isdir(path):
        return False
    try:
        with os.scandir(path) as entries:
            for _ in entries:
                return True
    except OSError:
        return False
    return False


def _copy_file_once(src: str, dst: str) -> bool:
    if not os.path.isfile(src) or os.path.exists(dst):
        return False
    parent = os.path.dirname(dst)
    if parent:
        os.makedirs(parent, exist_ok=True)
    shutil.copy2(src, dst)
    return True


def _copy_tree_files_once(src_dir: str, dst_dir: str) -> int:
    if not os.path.isdir(src_dir):
        return 0
    os.makedirs(dst_dir, exist_ok=True)
    copied = 0
    for name in os.listdir(src_dir):
        src = os.path.join(src_dir, name)
        dst = os.path.join(dst_dir, name)
        if os.path.isfile(src) and not os.path.exists(dst):
            try:
                shutil.copy2(src, dst)
                copied += 1
            except OSError as exc:
                logger.error("migrate copy failed %s -> %s: %s", src, dst, exc)
        elif os.path.isdir(src) and not os.path.exists(dst):
            try:
                shutil.copytree(src, dst)
                copied += 1
            except OSError as exc:
                logger.error("migrate tree failed %s -> %s: %s", src, dst, exc)
    return copied


def migrate_legacy_beside_exe() -> None:
    """One-time copy from exe-adjacent legacy data into the data root.

    Only when frozen. Gate: root has neither data.json nor a non-empty
    actions_group. Same-name files are never overwritten. When both sides
    already have data, root wins and exe-side files are left untouched.
    """
    if not getattr(sys, "frozen", False):
        return
    exe_dir = _legacy_exe_dir()
    if not exe_dir:
        return
    try:
        root = ensure_data_root()
    except OSError as exc:
        logger.error("migrate: cannot ensure data root: %s", exc)
        return

    root_data = os.path.join(root, "data.json")
    root_ag = os.path.join(root, "actions_group")
    if os.path.isfile(root_data) or _actions_group_nonempty(root_ag):
        return

    exe_data = os.path.join(exe_dir, "data.json")
    exe_ag = os.path.join(exe_dir, "actions_group")
    if not os.path.isfile(exe_data) and not _actions_group_nonempty(exe_ag):
        # Still try other legacy kinds below only if any legacy marker exists
        legacy_markers = (
            os.path.isfile(os.path.join(exe_dir, "magos_ui_prefs.json")),
            os.path.isdir(os.path.join(exe_dir, "blockly_programs")),
            os.path.isfile(
                os.path.join(exe_dir, "runtime", "action_group_user_registry.json")
            ),
            os.path.isfile(
                os.path.join(exe_dir, "magos_runtime", "shortcut_actions.json")
            ),
        )
        if not any(legacy_markers):
            return

    try:
        if _copy_file_once(exe_data, root_data):
            logger.info("Migrated data.json -> %s", root_data)
        n = _copy_tree_files_once(exe_ag, root_ag)
        if n:
            logger.info("Migrated %s action group file(s) -> %s", n, root_ag)

        _copy_file_once(
            os.path.join(exe_dir, "magos_ui_prefs.json"),
            ui_prefs_path(),
        )
        _copy_tree_files_once(
            os.path.join(exe_dir, "blockly_programs"),
            blockly_programs_dir(),
        )
        _copy_file_once(
            os.path.join(exe_dir, "runtime", "action_group_user_registry.json"),
            user_registry_path(),
        )
        _copy_file_once(
            os.path.join(exe_dir, "magos_runtime", "shortcut_actions.json"),
            os.path.join(shortcut_runtime_dir(), "shortcut_actions.json"),
        )
    except OSError as exc:
        logger.error("migrate_legacy_beside_exe failed: %s", exc)
