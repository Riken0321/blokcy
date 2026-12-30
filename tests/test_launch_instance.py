import os
import socket
import unittest
from unittest.mock import Mock, patch

import psutil

from HttpServer.handlers.lifecycle import ApplicationLifecycle
from HttpServer.myFlask import reserve_listener
from HttpServer.services import instance_handoff


class LaunchInstanceTests(unittest.TestCase):
    def test_legacy_listener_and_two_new_launches_keep_distinct_ports(self):
        host = "127.0.0.1"
        with socket.socket() as legacy:
            legacy.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            legacy.bind((host, 0))
            legacy.listen()
            original = legacy.getsockname()[1]
            with reserve_listener(host, original) as new:
                new.listen()
                second = new.getsockname()[1]
                with reserve_listener(host, second) as latest:
                    latest.listen()
                    self.assertEqual(len({original, second, latest.getsockname()[1]}), 3)
                    with socket.create_connection(latest.getsockname(), timeout=1) as client:
                        latest.settimeout(1)
                        with latest.accept()[0] as accepted:
                            self.assertEqual(accepted.getpeername(), client.getsockname())

    def test_wrong_launch_and_redirect_do_not_open_a_stale_page(self):
        instance = ApplicationLifecycle()
        instance._launch_id = "new"
        entry = "http://localhost:5500/magos-open"
        with patch("HttpServer.handlers.lifecycle.requests.Session") as session, \
                patch("HttpServer.handlers.lifecycle.webbrowser.open_new_tab") as open_tab:
            client = session.return_value.__enter__.return_value
            def responses():
                from requests import Response
                for code, launch in ((200, "previous"), (302, "new"), (200, "new")):
                    open_tab.assert_not_called()
                    response = Response()
                    response.status_code = code
                    response.headers["X-Magos-Launch"] = launch
                    yield response
            client.get.side_effect = responses()
            instance._open_browser_when_ready(entry)
            self.assertEqual(client.get.call_count, 3)
            open_tab.assert_called_once_with(entry)

    def test_browser_failure_preserves_old_process(self):
        instance = ApplicationLifecycle()
        instance._launch_id = "new"
        with patch("HttpServer.handlers.lifecycle.requests.Session") as session, \
                patch("HttpServer.handlers.lifecycle.webbrowser.open_new_tab", return_value=False), \
                patch("HttpServer.handlers.lifecycle.retire_older_instances") as retire:
            session.return_value.__enter__.return_value.get.return_value = Mock(
                status_code=200, headers={"X-Magos-Launch": "new"})
            instance._open_browser_when_ready("http://localhost:5500/magos-open")
            retire.assert_not_called()

    def test_ping_cannot_cancel_replacement_but_can_cancel_idle_shutdown(self):
        app = ApplicationLifecycle()
        app._init_client_lifecycle()
        with patch("HttpServer.handlers.lifecycle.threading.Thread"):
            self.assertTrue(app.request_shutdown())
            self.assertTrue(app.cancel_shutdown())
            self.assertTrue(app.request_shutdown(replacing=True))
            generation = app._shutdown_generation
            self.assertFalse(app.cancel_shutdown())
            self.assertFalse(app.request_shutdown(replacing=True))
            self.assertEqual(generation, app._shutdown_generation)

    def test_legacy_ping_timeout_rechecks_target_before_termination(self):
        match = ("http://127.0.0.1:5500", "old")
        for last in (match, None, (match[0], "different")):
            with self.subTest(last=last), \
                    patch.object(instance_handoff, "_matching_service", side_effect=[match, match, last]), \
                    patch.object(instance_handoff.requests, "Session") as session:
                worker, parent = Mock(), Mock()
                worker.wait.side_effect = [psutil.TimeoutExpired(7), 0]
                client = session.return_value.__enter__.return_value
                client.get.return_value.status_code = client.post.return_value.status_code = 200
                client.get.return_value.json.return_value = {"status": "idle"}
                client.post.return_value.json.return_value = {"status": "success"}
                instance_handoff._retire(worker, parent)
                self.assertEqual(worker.terminate.called, last == match)

    def test_different_data_directory_is_not_a_target(self):
        with patch.object(instance_handoff, "get_data_root", return_value=os.path.abspath("qa")):
            self.assertFalse(instance_handoff._same_profile({"MAGOS_DATA_DIR": "other"}))
            self.assertTrue(instance_handoff._same_profile({"MAGOS_DATA_DIR": "qa"}))
