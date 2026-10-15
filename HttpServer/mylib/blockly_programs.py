"""Persistent local storage for Blockly Python exports."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path


def programs_dir(root: str | os.PathLike[str] | None = None) -> Path:
    """Return the user-writable Blockly export directory.

    Source runs keep files under HttpServer/blockly_programs.  Frozen builds
    keep them beside the executable so PyInstaller's temporary extraction
    directory is never used as user storage.
    """
    if root is not None:
        return Path(root)
    if getattr(sys, "frozen", False):
        executable_dir = Path(sys.executable).resolve().parent
        return executable_dir / "blockly_programs"
    return Path(__file__).resolve().parents[1] / "blockly_programs"


def sanitize_filename(filename: object) -> str:
    """Validate a plain `.py` filename and reject traversal or device paths."""
    if not isinstance(filename, str):
        raise ValueError("Filename must be a string")
    clean = filename.strip()
    if not clean or clean != Path(clean).name:
        raise ValueError("Invalid Blockly program filename")
    if any(char in clean for char in ("/", "\\", "\x00", ":", "<", ">", '"', "|", "?", "*")):
        raise ValueError("Invalid Blockly program filename")
    if not clean.lower().endswith(".py") or clean[:-3].rstrip(". ") == "":
        raise ValueError("Blockly program filename must end with .py")
    return clean


def _program_path(filename: object, root: str | os.PathLike[str] | None = None) -> Path:
    return programs_dir(root) / sanitize_filename(filename)


def list_programs(root: str | os.PathLike[str] | None = None) -> list[dict[str, int | str]]:
    directory = programs_dir(root)
    if not directory.is_dir():
        return []
    items = []
    for path in directory.iterdir():
        if not path.is_file() or path.suffix.lower() != ".py":
            continue
        stat = path.stat()
        items.append({"name": path.name, "mtime": int(stat.st_mtime), "size": stat.st_size})
    return sorted(items, key=lambda item: (item["mtime"], item["name"]), reverse=True)


def save_program(
    filename: object,
    content: object,
    *,
    overwrite: bool = False,
    root: str | os.PathLike[str] | None = None,
) -> dict[str, int | str]:
    if not isinstance(content, str):
        raise ValueError("Blockly program content must be text")
    path = _program_path(filename, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not overwrite:
        raise FileExistsError(path.name)
    descriptor, temporary_name = tempfile.mkstemp(prefix=".blockly-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
        os.replace(temporary_name, path)
    except Exception:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise
    stat = path.stat()
    return {"name": path.name, "mtime": int(stat.st_mtime), "size": stat.st_size}


def get_program(filename: object, root: str | os.PathLike[str] | None = None) -> str:
    path = _program_path(filename, root)
    return path.read_text(encoding="utf-8")


def delete_program(filename: object, root: str | os.PathLike[str] | None = None) -> None:
    _program_path(filename, root).unlink()
