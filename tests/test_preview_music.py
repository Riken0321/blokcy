import io
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from flask import Flask

from HttpServer.myFlask import FlaskApp
from HttpServer.routers.programs import register_platform_upload
from HttpServer.handlers.network import CLOUD_PROXY_BASE_URL

AUDIO = b"\xff\xfb\x90\x00" + bytes(413)
API = "/api/preview_music"
LINK = "https://oss.example.org/data/test.mp3"


def response(status=200, **data):
    result = Mock(status_code=status)
    result.json.return_value = {"code": status, "data": data}
    return result


class PreviewMusicTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.start_patch(patch.dict(os.environ, MAGOS_DATA_DIR=temp.name))
        self.static = Path(temp.name) / "static"
        self.static.mkdir()
        self.server = FlaskApp.__new__(FlaskApp)
        self.server._music_static_dir = Mock(return_value=str(self.static))
        self.songs = []
        self.server._load_music_manifest = Mock(return_value={"music_by_slot": {"B": self.songs}})
        self.get = self.start_patch(patch("HttpServer.handlers.preview_music.requests.get"))
        self.post = self.start_patch(patch("HttpServer.handlers.preview_music.requests.post"))
        self.client = self.make_client()

    def start_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def make_client(self):
        app = Flask(__name__)
        self.server.app = app
        self.server._register_routes()
        return app.test_client()

    def save(self, name="夜曲", content=AUDIO):
        return self.client.post(API, data={"name": name, "file": (io.BytesIO(content), "song.MP3")})

    def upload(self, name="夜曲", token="abc"):
        return self.client.post(API + "/upload", json={"name": name},
                                headers={"Authorization": "Bearer " + token})

    def test_persistent_cache_overrides_remote_and_supports_range(self):
        self.songs.append({"name": "夜曲", "url": LINK})
        self.assertEqual(self.client.get(API + "?name=夜曲").json["url"], LINK)
        url = self.save(content=b"ID3" + bytes(7) + AUDIO).json["url"]
        client = self.make_client()
        self.assertEqual(client.get(API + "?name=夜曲.mp3").json["url"], url)
        with client.get(url, headers={"Range": "bytes=10-13"}) as result:
            self.assertEqual(result.status_code, 206)
            self.assertEqual(result.mimetype, "audio/mpeg")
            self.assertEqual(result.data, AUDIO[:4])
        self.assertEqual(self.save(content=b"ID3junk").status_code, 400)
        self.assertEqual(client.get(API + "?name=夜曲").json["url"], url)
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_manifest_local_numeric_and_unsafe_sources(self):
        (self.static / "123_song.mp3").write_bytes(AUDIO)
        (self.static.parent / "private.mp3").write_bytes(AUDIO)
        self.songs.extend([{"name": "song", "url": "./static/123_song.mp3"},
                           {"name": "device", "url": "1"},
                           {"name": "escape", "url": "./static/../private.mp3"}])
        with self.client.get(self.client.get(API + "?name=song").json["url"]) as result:
            self.assertEqual(result.data, AUDIO)
        for name in ("device", "escape", "../private", "file:///private.mp3", "missing"):
            self.assertEqual(self.client.get(API, query_string={"name": name}).json, {"url": None})
        self.assertEqual(self.client.get(API, query_string={"name": LINK}).json, {"url": LINK})
        saved = self.save(LINK).json
        self.assertEqual(self.client.get(API, query_string={"name": LINK}).json, saved)
        self.get.assert_not_called()

    def test_default_routes_keep_music_local(self):
        self.assertEqual(self.save().status_code, 200)
        self.assertIn(self.upload().status_code, (404, 405))
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_upload_deduplicates_per_user_and_content(self):
        # Only these isolated contract tests opt in to the dormant upload routes.
        register_platform_upload(self.server.app, self.server)
        self.save()
        self.save("alias")
        self.get.return_value = response(id=3)
        self.post.return_value = response(full_path=LINK, local_path="/uploads/test.mp3")
        self.assertEqual(self.upload().json, {"url": LINK})
        self.post.assert_called_once()
        args, kwargs = self.post.call_args
        self.assertEqual(args[0], CLOUD_PROXY_BASE_URL + "/api/common/upload")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer abc")
        self.assertEqual(kwargs["files"]["file"][2], "audio/mpeg")
        self.assertFalse(kwargs["allow_redirects"])
        self.client = self.make_client()
        register_platform_upload(self.server.app, self.server)
        self.assertEqual(self.upload("alias", "renewed").json, {"url": LINK})
        self.post.assert_called_once()
        self.get.return_value = response(id=4)
        self.upload()
        self.save(content=AUDIO * 2)
        self.upload()
        self.assertEqual(self.post.call_count, 3)
        self.get.return_value = response(401)
        self.assertEqual(self.upload().status_code, 401)
        self.assertEqual(self.post.call_count, 3)

    def test_requires_login_and_valid_remote_link(self):
        register_platform_upload(self.server.app, self.server)
        self.assertEqual(self.client.post(API + "/upload", json={"name": "test"}).status_code, 401)
        self.get.assert_not_called()
        self.get.return_value = response(id=1)
        self.assertEqual(self.upload().status_code, 404)
        self.save()
        self.post.return_value = response(401)
        self.assertEqual(self.upload().status_code, 401)
        self.post.return_value = response(url="/uploads/song.mp3")
        result = self.upload()
        self.assertEqual(result.status_code, 502)
        self.assertEqual(list(result.json), ["message"])
