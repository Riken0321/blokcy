#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build Magos Webpack frontend and sync dist/ into MagoSever_V3/web/.

Usage (cwd any; paths resolved from this file):
  python publish_web.py           # npm run build + sync + gate
  python publish_web.py --sync    # sync existing dist + gate (no npm)
  python publish_web.py --gate    # gate only against web/
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
# Frontend source lives under repo-root local/ (not pushed); sync still targets web/.
WEBPACK = ROOT.parent.parent / "local" / "MagosFrontend" / "Magos_Webpack_V3"
DIST = WEBPACK / "dist"
REQUIRED_MARKERS = ("ActionWorkbench", "BtnActionWorkbenchBack")


def gate(web_dir: Path = WEB) -> None:
    index = web_dir / "index.html"
    action = web_dir / "action.html"
    if not index.is_file():
        raise SystemExit(f"GATE FAIL: missing {index}")
    if not action.is_file():
        raise SystemExit(f"GATE FAIL: missing {action}")
    text = action.read_text(encoding="utf-8", errors="replace")
    missing = [m for m in REQUIRED_MARKERS if m not in text]
    if missing:
        raise SystemExit(
            f"GATE FAIL: {action} missing marker(s): {', '.join(missing)}"
        )
    print("GATE OK: web/index.html present; action.html has ActionWorkbench + BtnActionWorkbenchBack")


def sync_dist_to_web() -> None:
    if not DIST.is_dir():
        raise SystemExit(f"sync fail: dist missing: {DIST}")
    if WEB.exists():
        shutil.rmtree(WEB)
    shutil.copytree(DIST, WEB)
    print(f"synced {DIST} -> {WEB}")


def build_frontend() -> None:
    if not (WEBPACK / "package.json").is_file():
        raise SystemExit(f"build fail: package.json missing under {WEBPACK}")
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    if not npm:
        raise SystemExit("build fail: npm not found on PATH")
    cmd = [npm, "run", "build"]
    print(f"running: {' '.join(cmd)} (cwd={WEBPACK})")
    # Windows: npm is often a .cmd; shell=True avoids WinError 193 on some setups
    use_shell = os.name == "nt"
    completed = subprocess.run(
        cmd if not use_shell else subprocess.list2cmdline(cmd),
        cwd=str(WEBPACK),
        shell=use_shell,
    )
    if completed.returncode != 0:
        raise SystemExit(f"npm run build failed with exit {completed.returncode}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sync",
        action="store_true",
        help="skip npm build; copy existing dist/ to web/",
    )
    parser.add_argument(
        "--gate",
        action="store_true",
        help="only run acceptance gate on web/",
    )
    args = parser.parse_args(argv)
    if args.gate:
        gate()
        return
    if not args.sync:
        build_frontend()
    sync_dist_to_web()
    gate()


if __name__ == "__main__":
    main()
