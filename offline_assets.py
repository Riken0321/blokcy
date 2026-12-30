"""Offline asset paths are relative to PyInstaller's extraction directory."""

from pathlib import Path
from zipfile import ZIP_LZMA, ZipFile


ARCHIVE_NAME = "offline-assets.zip"


def is_offline_asset(name: str) -> bool:
    folder, _, filename = name.rpartition("/")
    if not filename or filename in {".", ".."} or "\\" in filename or ":" in filename:
        return False
    if folder == "web/models/emoji":
        return filename.endswith(".gif") or filename == "omggif-license.txt"
    return folder == "web/models" or (
        folder == "HttpServer/static/rehab" and filename.endswith((".wasm", ".task"))
    )


def restore_offline_assets(root: Path) -> None:
    with ZipFile(root / ARCHIVE_NAME) as archive:
        for member in archive.infolist():
            if not is_offline_asset(member.filename) or member.compress_type != ZIP_LZMA:
                raise ValueError(f"Unexpected offline asset: {member.filename}")
        archive.extractall(root)
