import os
import sys

from HttpServer.myFlask import FlaskApp

PORT = int(os.environ.get("MAGOS_PORT", "5500"))


def _run_browser_mode():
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
    _run_browser_mode()
