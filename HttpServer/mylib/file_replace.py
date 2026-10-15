"""Windows-friendly atomic JSON replacement with bounded retry handling."""

import glob
import json
import os
import time
import uuid


def _remove_temp_files(file_path, own_temp=None):
    pattern = f"{file_path}.tmp.*"
    for candidate in glob.glob(pattern):
        if own_temp is not None and os.path.abspath(candidate) == os.path.abspath(own_temp):
            pass
        try:
            os.remove(candidate)
        except FileNotFoundError:
            continue
        except OSError:
            continue


def write_json_atomic(file_path, payload, attempts=10, retry_delay=0.05):
    """Write JSON beside its target, close it, then retry replacement on Windows locks."""
    directory = os.path.dirname(os.path.abspath(file_path))
    os.makedirs(directory, exist_ok=True)
    temp_path = f"{file_path}.tmp.{uuid.uuid4().hex}"
    try:
        with open(temp_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        last_error = None
        for attempt in range(max(1, int(attempts))):
            try:
                os.replace(temp_path, file_path)
                return
            except OSError as error:
                last_error = error
                if attempt + 1 < max(1, int(attempts)):
                    time.sleep(max(0.0, float(retry_delay)))
        raise last_error
    except Exception:
        _remove_temp_files(file_path, temp_path)
        raise
