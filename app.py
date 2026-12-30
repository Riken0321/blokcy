import os
import sys

if getattr(sys, "frozen", False):
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

PORT = int(os.environ.get("MAGOS_PORT", "5000"))


def _run_browser_mode():
    if getattr(sys, "frozen", False):
        from pathlib import Path
        from offline_assets import restore_offline_assets
        restore_offline_assets(Path(sys._MEIPASS))

    from HttpServer.myFlask import FlaskApp
    # MAGOS_HOST 优先；默认可被局域网访问（0.0.0.0）。仅本机时可设 MAGOS_HOST=127.0.0.1
    host = os.environ.get("MAGOS_HOST", "0.0.0.0")
    open_browser = not os.environ.get("NO_BROWSER")
    FlaskApp(
        _host=host,
        _port=PORT,
        _debug=False,
        _threaded=True,
        serve=True,
        open_browser=open_browser,
    )


if __name__ == "__main__":
    try:
        _run_browser_mode()
    except Exception:
        if getattr(sys, "frozen", False):
            import traceback
            log_dir = os.path.join(os.path.expanduser("~"), "magosServerLog")
            os.makedirs(log_dir, exist_ok=True)
            with open(os.path.join(log_dir, "startup-error.log"), "a", encoding="utf-8") as log_file:
                traceback.print_exc(file=log_file)
        raise
