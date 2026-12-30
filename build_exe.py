import PyInstaller.__main__
import os
import subprocess
import sys
import re
import importlib
import importlib.metadata
import importlib.util
import json
import hashlib
import shutil
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime, timezone, timedelta


@contextmanager
def build_stage(path):
    path.mkdir()
    try:
        yield path
    finally:
        shutil.rmtree(path)

# Define paths
base_path = os.path.abspath(os.path.dirname(__file__))
repo_root = os.path.abspath(os.path.join(base_path, '..', '..'))
vendor_path = os.path.join(base_path, '_vendor')
# 统一输出到仓库根下 dist/（不再使用 MagoSever_V3/build、MagoSever_V3/dist）
dist_dir = os.path.join(repo_root, 'dist')
work_dir = os.path.join(dist_dir, 'pyi_work')


def dated_exe_basename(when=None):
    """MagosServer + 月.日，例如 5 月 19 日 -> MagosServer5.19"""
    dt = when or datetime.now()
    return f"MagosServer{dt.month}.{dt.day}"

EXPECTED_PACKAGE_VERSIONS = {
    "cryptography": "51.0.1",
    "psutil": "7.2.2",
    "bleak": "2.1.1",
    "pynput": "1.7.7",
    "opencc-python-reimplemented": "0.1.7",
    "winrt-runtime": "3.2.1",
    "winrt-Windows.Devices.Bluetooth": "3.2.1",
    "winrt-Windows.Devices.Bluetooth.Advertisement": "3.2.1",
    "winrt-Windows.Devices.Enumeration": "3.2.1",
    "winrt-Windows.Devices.Radios": "3.2.1",
    "winrt-Windows.Foundation": "3.2.1",
    "winrt-Windows.Storage.Streams": "3.2.1",
}

REQUIRED_IMPORT_MODULES = [
    "pynput",
    "bleak",
    "opencc",
    "winrt.windows.devices.bluetooth",
    "winrt.windows.devices.bluetooth.advertisement",
    "winrt.windows.devices.enumeration",
    "winrt.windows.devices.radios",
    "winrt.windows.foundation",
    "winrt.windows.storage.streams",
]

CRITICAL_FROZEN_MODULES = {
    "cryptography",
    "psutil",
    "bleak",
    "bleak.backends.winrt.scanner",
    "opencc",
    "winrt.windows.devices.bluetooth",
    "winrt.windows.devices.bluetooth.advertisement",
    "winrt.windows.devices.enumeration",
    "winrt.windows.devices.radios",
    "winrt.windows.foundation",
    "winrt.windows.storage.streams",
}


def ensure_module_available(module_name: str) -> None:
    spec = importlib.util.find_spec(module_name)
    if spec is None:
        raise RuntimeError(
            f"Required module not found for packaging: {module_name}. "
            f"Install it to the active environment or {vendor_path}."
        )


def ensure_package_version(package_name: str, expected_version: str) -> None:
    try:
        current = importlib.metadata.version(package_name)
    except importlib.metadata.PackageNotFoundError as exc:
        raise RuntimeError(
            f"Required package is missing: {package_name}=={expected_version}"
        ) from exc
    if str(current).strip() != str(expected_version).strip():
        raise RuntimeError(
            f"Version mismatch for {package_name}: expected {expected_version}, got {current}"
        )


def ensure_clean_packaging_env() -> None:
    """拒绝 conda base / 带开发套件的环境，避免把无关 site-packages 打进 exe。"""
    prefix = os.path.abspath(sys.prefix)
    base_prefix = os.path.abspath(getattr(sys, "base_prefix", sys.prefix))
    in_venv = (prefix != base_prefix) or bool(os.environ.get("VIRTUAL_ENV"))
    prefix_l = prefix.lower()
    looks_conda = (
        any(m in prefix_l for m in ("anaconda", "miniconda", "miniforge", "mambaforge"))
        or os.path.isdir(os.path.join(sys.prefix, "conda-meta"))
    )
    if looks_conda and not in_venv:
        raise RuntimeError(
            "Refuse packaging with conda/anaconda base Python — it freezes the whole "
            "dev environment into MagosServer.exe. Use a clean venv, e.g.:\n"
            f"  {os.path.join(base_path, 'temp_venv', 'Scripts', 'python.exe')} build_exe.py\n"
            f"Current interpreter: {sys.executable}"
        )

    bloat_modules = (
        "IPython",
        "ipykernel",
        "jupyter",
        "notebook",
        "sphinx",
        "black",
        "pytest",
        "zmq",
        "numpy",
        "pandas",
        "matplotlib",
    )
    found = [name for name in bloat_modules if importlib.util.find_spec(name) is not None]
    if found:
        raise RuntimeError(
            "Packaging environment contains non-runtime packages that would bloat the exe: "
            + ", ".join(found)
            + ". Use a clean venv from requirements.txt, e.g.:\n"
            f"  {os.path.join(base_path, 'temp_venv', 'Scripts', 'python.exe')} build_exe.py\n"
            f"Current interpreter: {sys.executable}"
        )


def run_dependency_checks() -> None:
    ensure_clean_packaging_env()
    for module_name in REQUIRED_IMPORT_MODULES:
        ensure_module_available(module_name)
    for package_name, expected_version in EXPECTED_PACKAGE_VERSIONS.items():
        ensure_package_version(package_name, expected_version)


def validate_pyinstaller_warning_file(exe_name: str, build_work_dir: str = work_dir) -> None:
    warn_file_path = os.path.join(build_work_dir, exe_name, f"warn-{exe_name}.txt")
    if not os.path.exists(warn_file_path):
        raise RuntimeError(f"PyInstaller warning file not found: {warn_file_path}")

    with open(warn_file_path, "r", encoding="utf-8", errors="ignore") as f:
        content = f.read()

    missing_modules = set()
    for match in re.finditer(r"missing module named (.+?) - imported by", content):
        raw_name = match.group(1).strip()
        normalized = raw_name.strip("'\"").strip()
        if normalized:
            missing_modules.add(normalized)

    unresolved = sorted(CRITICAL_FROZEN_MODULES.intersection(missing_modules))
    if unresolved:
        raise RuntimeError(
            "Critical BLE modules are missing in frozen analysis: "
            + ", ".join(unresolved)
        )


if os.path.isdir(vendor_path) and vendor_path not in sys.path:
    sys.path.insert(0, vendor_path)
    os.environ["PYTHONPATH"] = (
        vendor_path + os.pathsep + os.environ.get("PYTHONPATH", "")
    ).strip(os.pathsep)

run_dependency_checks()

os.makedirs(dist_dir, exist_ok=True)

# 正式 exe 图标唯一来源（与 MagosServer.spec 一致）
icon_path = os.path.join(repo_root, "reference", "magosmaster-app-icon.ico")
if not os.path.isfile(icon_path):
    raise FileNotFoundError(
        f"App icon not found: {icon_path}. "
        "Place the official MAGOSMASTER icon at reference/magosmaster-app-icon.ico"
    )

# 使用仓库内 MagosServer.spec（含 datas/hiddenimports/excludes），避免以 app.py 直跑时 PyInstaller 覆盖 spec。
spec_path = os.path.join(base_path, "MagosServer.spec")
if not os.path.isfile(spec_path):
    raise FileNotFoundError(f"PyInstaller spec not found: {spec_path}")

root = Path(repo_root)
version = (root / "VERSION").read_text(encoding="utf-8").strip()
if not re.fullmatch(r"\d+\.\d+\.\d+", version):
    raise RuntimeError("VERSION must be a numeric version such as 1.0.0")
changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
pending = re.search(r"(?ms)^## 未发布\s*\n(.*?)(?=^## |\Z)", changelog)
release = re.search(rf"(?ms)^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## |\Z)", changelog)
if not pending or pending.group(1).strip():
    raise RuntimeError("CHANGELOG.md 未发布 must be present and empty before packaging; move its changes into the version section")
if not release or not re.search(r"(?m)^-\s+\S", release.group(1)):
    raise RuntimeError(f"CHANGELOG.md needs nonempty notes for version {version}")
now = datetime.now(timezone(timedelta(hours=8)))
build_id = now.strftime("%Y%m%d-%H%M%S-%f")
info = {"version": version, "kind": "archived", "build_id": build_id,
        "built_at": now.isoformat(timespec="seconds"), "notes": release.group(1).strip()}
exe_out = root / "dist" / f"MagosBlocky-v{version}-{build_id}.exe"
if exe_out.exists():
    raise FileExistsError(exe_out)

frontend = root / "MagosFrontend" / "Magos_Webpack_V3"
sys.path.insert(0, str(root))
import build_frontend
build_frontend._assert_frontend_build_gate(frontend)

with build_stage(root / "dist" / f"magos-build-{build_id}") as stage:
    web = stage / "web"
    subprocess.run(
        [shutil.which("npm") or "npm", "run", "build", "--", "--output-path", str(web)],
        cwd=frontend, check=True,
    )
    build_frontend._scan_dist_js_for_debug_residue(web)
    action_html = (web / "action.html").read_text(encoding="utf-8")
    for marker in ("ActionWorkbench", "BtnActionWorkbenchBack"):
        if marker not in action_html:
            raise RuntimeError(f"Action workbench build missing {marker}")
    (web / "data.json").unlink(missing_ok=True)
    os.environ["MAGOS_WEB_DIR"] = str(web)
    info_path = stage / "build_info.json"
    info_path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    os.environ["MAGOS_BUILD_INFO_FILE"] = str(info_path)
    build_work_dir = str(stage / "work")
    args = [spec_path, "--noconfirm", f"--distpath={stage / 'output'}", f"--workpath={build_work_dir}"]
    print(f"Building {exe_out.name} ({build_id})")
    PyInstaller.__main__.run(args)
    validate_pyinstaller_warning_file("MagosServer", build_work_dir)
    built_exe = stage / "output" / "MagosServer.exe"
    if not built_exe.is_file():
        raise RuntimeError(f"PyInstaller output not found: {built_exe}")
    digest = hashlib.sha256(built_exe.read_bytes()).hexdigest()
    os.rename(built_exe, exe_out)
    try:
        with (root / "BUILD_HISTORY.md").open("a", encoding="utf-8") as history:
            history.write(f"\n- {info['built_at']} | v{version} | {build_id} | {exe_out.name} | SHA256 `{digest}`\n")
    except Exception:
        exe_out.unlink()
        raise
print(f"Done. Output: {exe_out}")
