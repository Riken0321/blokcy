# -*- coding: utf-8 -*-
"""Acceptance tests for leave-only shutdown (A plan)."""
import sys
import time
import uuid

import requests

BASE = "http://127.0.0.1:5500"


def ping(session_id, epoch=1):
    return requests.post(
        f"{BASE}/api/app/client/ping",
        json={"session_id": session_id, "epoch": epoch},
        timeout=5,
    )


def leave(session_id, epoch=1):
    return requests.post(
        f"{BASE}/api/app/client/leave",
        params={"session_id": session_id, "epoch": epoch},
        timeout=5,
    )


def alive():
    try:
        return requests.get(f"{BASE}/api/status", timeout=3).status_code == 200
    except Exception:
        return False


def main():
    if not alive():
        print("FAIL: server not running on 5500")
        return 1

    results = []

    sid = str(uuid.uuid4())
    ping(sid, 1)
    print("E1: waiting 40s without ping...")
    time.sleep(40)
    ok = alive()
    results.append(("E1 idle no shutdown", ok))
    print("E1", "PASS" if ok else "FAIL")

    sid_refresh = str(uuid.uuid4())
    ping(sid_refresh, 1)
    leave(sid_refresh, 1)
    time.sleep(0.5)
    ping(sid_refresh, 2)
    print("E3: waiting 6s after refresh simulation...")
    time.sleep(6)
    ok = alive()
    results.append(("E3 refresh cancel shutdown", ok))
    print("E3", "PASS" if ok else "FAIL")

    sid_old, sid_new = str(uuid.uuid4()), str(uuid.uuid4())
    ping(sid_old, 1)
    leave(sid_old, 1)
    ping(sid_new, 1)
    for path in ("/to_shudu", "/to_data"):
        r = requests.get(f"{BASE}{path}", timeout=5)
        if r.status_code != 200:
            results.append((f"E6 GET {path}", False))
            print(f"E6 {path} FAIL status={r.status_code}")
            break
    else:
        ok = alive()
        results.append(("E6 subpage navigation alive", ok))
        print("E6", "PASS" if ok else "FAIL")
    leave(sid_new, 1)

    sid_a, sid_b = str(uuid.uuid4()), str(uuid.uuid4())
    ping(sid_a, 1)
    ping(sid_b, 1)
    leave(sid_refresh, 2)
    leave(sid_a, 1)
    time.sleep(2)
    ok = alive()
    results.append(("E4 first tab close", ok))
    print("E4a", "PASS" if ok else "FAIL")

    leave(sid_b, 1)
    print("E2/E4b: waiting 7s for shutdown after last leave...")
    time.sleep(7)
    dead = not alive()
    results.append(("E2/E4b last leave shutdown", dead))
    print("E2/E4b", "PASS" if dead else "FAIL")

    print("---")
    failed = []
    for name, passed in results:
        status = "PASS" if passed else "FAIL"
        print(f"  {name}: {status}")
        if not passed:
            failed.append(name)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
