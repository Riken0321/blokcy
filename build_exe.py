import PyInstaller.__main__
import os
import subprocess
import sys
import re
import importlib
import importlib.metadata
import importlib.util
from datetime import datetime

# Define paths
base_path = os.path.abspath(os.path.dirname(__file__))
repo_root = os.path.abspath(os.path.join(base_path, '..', '..'))
frontend_build_script = os.path.join(repo_root, 'build_frontend.py')
vendor_path = os.path.join(base_path, '_vendor')
# 统一输出到仓库根下 dist/（不再使用 MagoSever_V3/build、MagoSever_V3/dist）
dist_dir = os.path.join(repo_root, 'dist')
work_dir = os.path.join(dist_dir, 'pyi_work')


def dated_exe_basename(when=None):
    """MagosServer + 月.日，例如 5 月 19 日 -> MagosServer5.19"""
    dt = when or datetime.now()
    return f"MagosServer{dt.month}.{dt.day}"

EXPECTED_PACKAGE_VERSIONS = {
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


def validate_pyinstaller_warning_file(exe_name: str) -> None:
    warn_file_path = os.path.join(work_dir, exe_name, f"warn-{exe_name}.txt")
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

# 使用仓库内 MagosServer.spec（含 datas/hiddenimports/excludes），避免以 app.py 直跑时 PyInstaller 覆盖 spec。
spec_path = os.path.join(base_path, "MagosServer.spec")
if not os.path.isfile(spec_path):
    raise FileNotFoundError(f"PyInstaller spec not found: {spec_path}")

exe_name = dated_exe_basename()
# spec 内固定 name=MagosServer；PyInstaller 不允许对 .spec 再传 --name，打包后重命名。
pyi_exe_stem = "MagosServer"

args = [
    spec_path,
    "--clean",
    "--noconfirm",
    f"--distpath={dist_dir}",
    f"--workpath={work_dir}",
]

# Run
print("Starting frontend build+deploy before PyInstaller...")
if not os.path.exists(frontend_build_script):
    raise FileNotFoundError(f"Frontend build script not found: {frontend_build_script}")

subprocess.run(
    [sys.executable, frontend_build_script],
    cwd=repo_root,
    check=True,
)

print("Starting PyInstaller build...")
print(f"Output target: {exe_name}.exe")
print(f"Command args: {args}")
PyInstaller.__main__.run(args)
validate_pyinstaller_warning_file(pyi_exe_stem)
print("Dependency self-check passed.")

built_exe = os.path.join(dist_dir, f"{pyi_exe_stem}.exe")
exe_out = os.path.join(dist_dir, f"{exe_name}.exe")
if not os.path.isfile(built_exe):
    raise RuntimeError(f"PyInstaller output not found: {built_exe}")
if os.path.abspath(built_exe) != os.path.abspath(exe_out):
    if os.path.isfile(exe_out):
        os.remove(exe_out)
    os.replace(built_exe, exe_out)
    print(f"Renamed deliverable: {built_exe} -> {exe_out}")
print(f"Done. Output: {exe_out}")
