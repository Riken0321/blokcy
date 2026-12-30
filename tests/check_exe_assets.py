"""Usage: python tests/check_exe_assets.py path/to/MagosBlocky.exe"""

import re
import struct
import sys
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_LZMA, ZipFile

from PyInstaller.archive.readers import CArchiveReader


class UniqueArchiveReader(CArchiveReader):
    @classmethod
    def _parse_toc(cls, data):
        # CArchiveReader stores entries in a dict, hiding repeated names.
        entries, options = super()._parse_toc(data)
        offset = 0
        for _ in range(len(entries) + len(options)):
            offset += struct.unpack_from(cls._TOC_ENTRY_FORMAT, data, offset)[0]
        if offset != len(data):
            raise ValueError("Duplicate CArchive entry")
        return entries, options


def check_exe(path: Path):
    archive = UniqueArchiveReader(str(path))
    entries = {name.replace("\\", "/"): name for name in archive.toc}
    if len({name.casefold() for name in entries}) != len(archive.toc):
        raise ValueError("Duplicate Windows asset path")

    scripts = set()
    for page in ("web/index.html", "web/action.html"):
        html = archive.extract(entries[page]).decode("utf-8")
        matches = re.findall(r'''src=["']/?(bundle\.[\w-]+\.js)["']''', html)
        if not matches:
            raise ValueError(f"{page} has no Webpack entry")
        scripts.update("web/" + name for name in matches)

    bundles = {name for name in entries if re.search(r"(^|/)bundle\.[^/]+\.js$", name, re.I)}
    if bundles != scripts:
        raise ValueError(f"Missing or stale bundles: {sorted(bundles ^ scripts)}")

    backend = Path(__file__).resolve().parents[1]
    source = backend.parents[1] / "MagosFrontend/Magos_Webpack_V3/src/assets/models"
    models = {"web/models/" + file.name: file for file in source.iterdir() if file.is_file()}
    expressions = {
        f"{prefix}{stage}.gif"
        for prefix in ("gx", "fn", "bx", "jk", "ng", "ysk", "zsk")
        for stage in (1, 2, 3)
    } | {"dzy.gif", "kzy.gif"}
    faces = {
        "web/models/emoji/" + name: source / "emoji" / name
        for name in expressions | {"omggif-license.txt"}
    }
    rehab = {
        file.relative_to(backend).as_posix(): file
        for file in (backend / "HttpServer/static/rehab").iterdir() if file.is_file()
    }
    compressed = {name: file for name, file in rehab.items() if file.suffix in {".task", ".wasm"}}
    if not models or not compressed:
        raise ValueError("Missing model or rehab sources")
    expected = {**models, **faces, **compressed}
    loose = rehab.keys() - compressed.keys()
    forbidden = {file.name.casefold() for file in expected.values()}
    for name in entries:
        if name.casefold().endswith((".mp3", "/offline-assets.zip")) or Path(name).name.casefold() in forbidden:
            raise ValueError(f"Unexpected unpacked asset: {name}")
    packaged = {
        name for name in entries
        if name.casefold().startswith(("web/models/", "httpserver/static/models/", "httpserver/static/rehab/"))
    }
    if packaged != loose:
        raise ValueError(f"Missing or extra unpacked assets: {sorted(packaged ^ loose)}")
    for name in loose:
        if archive.extract(entries[name]) != rehab[name].read_bytes():
            raise ValueError(f"Rehab content mismatch: {name}")

    with ZipFile(BytesIO(archive.extract("offline-assets.zip"))) as assets:
        names = assets.namelist()
        if len(names) != len({name.casefold() for name in names}):
            raise ValueError("Duplicate offline asset")
        if set(names) != expected.keys():
            raise ValueError(f"Missing or extra offline assets: {sorted(set(names) ^ expected.keys())}")
        for member in assets.infolist():
            if member.compress_type != ZIP_LZMA or member.filename.lower().endswith(".mp3"):
                raise ValueError(f"Unexpected offline asset: {member.filename}")
            if assets.read(member) != expected[member.filename].read_bytes():
                raise ValueError(f"Offline content mismatch: {member.filename}")
    print(f"models={len(models)} expressions={len(expressions)} rehab_lzma={len(compressed)} rehab_loose={len(loose)} "
          f"scripts={len(bundles)} referenced={len(scripts)}")


if __name__ == "__main__":
    check_exe(Path(sys.argv[1]))
