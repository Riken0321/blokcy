import unittest
from unittest.mock import Mock, patch

from flask import Flask

from HttpServer.myFlask import FlaskApp


class CloudProxyTests(unittest.TestCase):
    def setUp(self):
        self.server = FlaskApp.__new__(FlaskApp)
        self.server.app = Flask("cloud-proxy-test")
        self.server.logger = Mock()
        self.server._register_routes()
        self.client = self.server.app.test_client()

    def upstream_response(self, status=200, body=b'{"status":"success"}'):
        response = Mock()
        response.status_code = status
        response.content = body
        response.headers = {"Content-Type": "application/json"}
        return response

    def test_blocky_list_requires_authorization_without_calling_upstream(self):
        with patch("HttpServer.myFlask.requests.request") as request_upstream:
            response = self.client.get("/api/cloud/blocky/list")
        self.assertEqual(response.status_code, 401)
        request_upstream.assert_not_called()

    def test_authorization_timeout_and_json_are_forwarded(self):
        with patch(
            "HttpServer.myFlask.requests.request",
            return_value=self.upstream_response(),
        ) as request_upstream:
            response = self.client.post(
                "/api/cloud/blocky/save",
                headers={"Authorization": "Bearer test-token"},
                json={"name": "demo", "python": "print(1)"},
            )
        self.assertEqual(response.status_code, 200)
        _, kwargs = request_upstream.call_args
        self.assertEqual(kwargs["headers"], {"Accept": "application/json", "Authorization": "Bearer test-token"})
        self.assertEqual(kwargs["json"], {"name": "demo", "python": "print(1)"})
        self.assertEqual(kwargs["timeout"], 30)

    def test_upstream_401_is_returned_unchanged(self):
        with patch(
            "HttpServer.myFlask.requests.request",
            return_value=self.upstream_response(401, b'{"detail":"bad token"}'),
        ):
            response = self.client.get(
                "/api/cloud/blocky/list",
                headers={"Authorization": "Bearer expired"},
            )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data, b'{"detail":"bad token"}')


if __name__ == "__main__":
    unittest.main()
