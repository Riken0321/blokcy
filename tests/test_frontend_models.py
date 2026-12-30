import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from flask import Flask

from HttpServer.myFlask import FlaskApp


class FrontendModelTests(unittest.TestCase):
    def test_both_model_urls_serve_only_web_models(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            web = root / "web"
            (web / "models").mkdir(parents=True)
            (web / "index.html").write_bytes(b"page")
            (web / "models" / "body.obj").write_bytes(b"o body\n")

            server = FlaskApp.__new__(FlaskApp)
            server.current_dir = str(root / "HttpServer")
            server.app = Flask(__name__, root_path=server.current_dir)
            server._register_routes()
            client = server.app.test_client()

            for prefix in ("/models", "/static/models"):
                with self.subTest(prefix=prefix):
                    with client.get(f"{prefix}/body.obj") as response:
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.data, b"o body\n")
                    with client.get(f"{prefix}/../index.html") as response:
                        self.assertEqual(response.status_code, 404)
