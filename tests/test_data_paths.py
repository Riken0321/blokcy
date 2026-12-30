"""Unit tests for HttpServer.mylib.data_paths (frozen LocalAppData root)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from HttpServer.mylib import data_paths


class DataPathsRootTests(unittest.TestCase):
    def test_magos_data_dir_override_wins(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = os.path.join(temp_dir, "custom_root")
            with mock.patch.dict(os.environ, {"MAGOS_DATA_DIR": target}, clear=False):
                self.assertEqual(
                    os.path.normcase(data_paths.get_data_root()),
                    os.path.normcase(os.path.abspath(target)),
                )

    def test_default_root_is_localappdata_magos(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            fake_local = os.path.join(temp_dir, "LocalAppData")
            env = {
                "LOCALAPPDATA": fake_local,
                "MAGOS_DATA_DIR": "",
            }
            with mock.patch.dict(os.environ, env, clear=False):
                # Empty override must not win; clear key entirely for this case.
                os.environ.pop("MAGOS_DATA_DIR", None)
                root = data_paths.get_data_root()
            self.assertEqual(
                os.path.normcase(root),
                os.path.normcase(os.path.join(fake_local, "Magos")),
            )

    def test_ensure_data_root_creates_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = os.path.join(temp_dir, "new_root")
            with mock.patch.dict(os.environ, {"MAGOS_DATA_DIR": target}, clear=False):
                got = data_paths.ensure_data_root()
                self.assertTrue(os.path.isdir(got))
                self.assertEqual(
                    os.path.normcase(got),
                    os.path.normcase(os.path.abspath(target)),
                )

    def test_subpaths_live_under_root(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"MAGOS_DATA_DIR": temp_dir}, clear=False):
                self.assertEqual(
                    data_paths.data_json_path(),
                    os.path.join(temp_dir, "data.json"),
                )
                self.assertEqual(
                    data_paths.actions_group_dir(),
                    os.path.join(temp_dir, "actions_group"),
                )
                self.assertEqual(
                    data_paths.user_registry_path(),
                    os.path.join(
                        temp_dir, "runtime", "action_group_user_registry.json"
                    ),
                )
                self.assertEqual(
                    data_paths.ui_prefs_path(),
                    os.path.join(temp_dir, "magos_ui_prefs.json"),
                )
                self.assertEqual(
                    data_paths.blockly_programs_dir(),
                    os.path.join(temp_dir, "blockly_programs"),
                )
                self.assertEqual(
                    data_paths.ota_cloud_dir(),
                    os.path.join(temp_dir, "云端OTA"),
                )
                self.assertEqual(
                    data_paths.shortcut_runtime_dir(),
                    os.path.join(temp_dir, "magos_runtime"),
                )


class DataPathsMigrateTests(unittest.TestCase):
    def test_migrate_copies_when_root_empty(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            exe_dir = os.path.join(temp_dir, "exe")
            root = os.path.join(temp_dir, "root")
            os.makedirs(exe_dir)
            os.makedirs(os.path.join(exe_dir, "actions_group"))
            Path(exe_dir, "data.json").write_text('{"music":[]}', encoding="utf-8")
            Path(exe_dir, "actions_group", "walk.json").write_text("{}", encoding="utf-8")

            with mock.patch.dict(os.environ, {"MAGOS_DATA_DIR": root}, clear=False):
                with mock.patch.object(sys, "frozen", True, create=True):
                    with mock.patch.object(sys, "executable", os.path.join(exe_dir, "MagosServer.exe")):
                        data_paths.migrate_legacy_beside_exe()

            self.assertTrue(os.path.isfile(os.path.join(root, "data.json")))
            self.assertTrue(
                os.path.isfile(os.path.join(root, "actions_group", "walk.json"))
            )
            # exe side left in place
            self.assertTrue(os.path.isfile(os.path.join(exe_dir, "data.json")))

    def test_migrate_skips_when_root_already_has_data(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            exe_dir = os.path.join(temp_dir, "exe")
            root = os.path.join(temp_dir, "root")
            os.makedirs(exe_dir)
            os.makedirs(os.path.join(exe_dir, "actions_group"))
            os.makedirs(root)
            Path(exe_dir, "data.json").write_text('{"from":"exe"}', encoding="utf-8")
            Path(exe_dir, "actions_group", "walk.json").write_text("{}", encoding="utf-8")
            Path(root, "data.json").write_text('{"from":"root"}', encoding="utf-8")

            with mock.patch.dict(os.environ, {"MAGOS_DATA_DIR": root}, clear=False):
                with mock.patch.object(sys, "frozen", True, create=True):
                    with mock.patch.object(sys, "executable", os.path.join(exe_dir, "MagosServer.exe")):
                        data_paths.migrate_legacy_beside_exe()

            self.assertEqual(
                Path(root, "data.json").read_text(encoding="utf-8"),
                '{"from":"root"}',
            )
            self.assertFalse(os.path.isdir(os.path.join(root, "actions_group")))

    def test_migrate_noop_when_not_frozen(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            exe_dir = os.path.join(temp_dir, "exe")
            root = os.path.join(temp_dir, "root")
            os.makedirs(exe_dir)
            Path(exe_dir, "data.json").write_text("{}", encoding="utf-8")
            with mock.patch.dict(os.environ, {"MAGOS_DATA_DIR": root}, clear=False):
                with mock.patch.object(sys, "frozen", False, create=True):
                    data_paths.migrate_legacy_beside_exe()
            self.assertFalse(os.path.exists(os.path.join(root, "data.json")))


class DataPathsReadonlyRootTests(unittest.TestCase):
    def test_ensure_fails_on_readonly_parent(self):
        """Reverse: root under a non-writable parent must raise, not invent another root."""
        with tempfile.TemporaryDirectory() as temp_dir:
            locked_parent = os.path.join(temp_dir, "locked")
            os.makedirs(locked_parent)
            # On Windows, making the directory read-only and denying create is
            # best-effort; use a file path as "parent" so makedirs fails.
            blocker = os.path.join(temp_dir, "not_a_dir")
            Path(blocker).write_text("x", encoding="utf-8")
            bad_root = os.path.join(blocker, "Magos")
            with mock.patch.dict(os.environ, {"MAGOS_DATA_DIR": bad_root}, clear=False):
                with self.assertRaises(OSError):
                    data_paths.ensure_data_root()
            # Must not have written a sibling Magos beside the blocker via fallback
            self.assertFalse(os.path.isdir(os.path.join(temp_dir, "Magos")))


if __name__ == "__main__":
    unittest.main()
