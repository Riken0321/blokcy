from unittest.mock import Mock

import pytest
import requests
from flask import Flask

from HttpServer.handlers import network
from HttpServer.myFlask import FlaskApp
from HttpServer.routers.programs import register_platform_upload

IMPORT = "/api/cloud/ebook/import-json"
LIST = "/api/cloud/book-lists"
HEADERS = {"Authorization": "Bearer mock"}
BODY = '{"tt_holy_story":[{"name":"书"}]}'.encode()


@pytest.fixture()
def registered_server(monkeypatch):
    server = FlaskApp.__new__(FlaskApp)
    server.app = Flask(__name__)
    server.logger = Mock()
    server._register_routes()
    upstream = Mock(return_value=Mock(status_code=200, headers={}, content=b'{"code":200,"data":[]}'))
    monkeypatch.setattr(network.requests, "request", upstream)
    return server, upstream


def test_local_export_does_not_expose_platform_upload(registered_server):
    server, upstream = registered_server
    routes = {rule.rule for rule in server.app.url_map.iter_rules()}
    assert not routes.intersection({LIST, IMPORT, "/api/preview_music/upload"})
    assert {"/api/blockly_program/story_export", "/api/preview_music",
            "/api/preview_music/audio", "/api/cloud/auth/login", "/api/cloud/blocky/save"} <= routes
    upstream.assert_not_called()


@pytest.fixture()
def proxy(registered_server):
    # Exercise the dormant import contract only on this isolated Flask instance.
    server, upstream = registered_server
    register_platform_upload(server.app, server)
    return server.app.test_client(), upstream


@pytest.mark.parametrize("query", ["", "?book_list_id=27"])
def test_import_forwards_exact_body_and_optional_list(proxy, query):
    client, upstream = proxy
    assert client.get(LIST, headers=HEADERS).json["data"] == []
    assert upstream.call_args.args == ("GET", network.CLOUD_PROXY_BASE_URL + "/api/book-lists")
    assert client.post(IMPORT + query, headers=HEADERS, data=BODY, content_type="application/json").status_code == 200
    assert upstream.call_args.args == ("POST", network.CLOUD_PROXY_BASE_URL + "/api/ebook/import-json")
    kwargs = upstream.call_args.kwargs
    assert kwargs["headers"]["Authorization"] == "Bearer mock"
    assert kwargs["data"] == BODY and "json" not in kwargs
    assert dict(kwargs["params"]) == ({"book_list_id": "27"} if query else {})


def test_invalid_import_never_reaches_cloud(proxy):
    client, upstream = proxy
    assert client.get(LIST).status_code == 401
    assert client.post(IMPORT, json={}).status_code == 401
    for query in ["book_list_id=", "book_list_id=0", "book_list_id=2&book_list_id=3", "id=4"]:
        assert client.post(IMPORT + "?" + query, headers=HEADERS, json={}).status_code == 400
    assert client.post(IMPORT, headers=HEADERS, json="encoded").status_code == 400
    upstream.assert_not_called()


def test_deleted_list_and_timeout_do_not_retry(proxy):
    client, upstream = proxy
    upstream.return_value.status_code = 400
    upstream.return_value.content = '{"msg":"书单不存在"}'.encode()
    result = client.post(IMPORT + "?book_list_id=5", headers=HEADERS, json={})
    assert result.status_code == 400 and result.json["msg"] == "书单不存在"
    upstream.assert_called_once()
    upstream.side_effect = requests.Timeout
    assert client.post(IMPORT, headers=HEADERS, json={}).status_code == 502
    assert upstream.call_count == 2


def test_cloud_login_uses_same_server(registered_server):
    server, upstream = registered_server
    client = server.app.test_client()
    assert client.post("/api/cloud/auth/login", json={"mobile": "mock", "password": "mock"}).status_code == 200
    assert upstream.call_args.args == ("POST", network.CLOUD_PROXY_BASE_URL + "/api/auth/login")
