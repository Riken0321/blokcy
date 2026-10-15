import json
import re
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from HttpServer.mylib import ui_prefs


PROJECT_ROOT = Path(__file__).resolve().parents[3]
FRONTEND_SRC = PROJECT_ROOT / "MagosFrontend" / "Magos_Webpack_V3" / "src"


class UiPrefsLaunchTests(unittest.TestCase):
    def test_missing_prefs_default_false(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            self.assertFalse(ui_prefs.load_prefs(temp_dir)["first_experience_on_launch"])

    def test_true_round_trip(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            self.assertTrue(ui_prefs.save_prefs(True, temp_dir))
            self.assertTrue(ui_prefs.load_prefs(temp_dir)["first_experience_on_launch"])

    def test_prefs_path_is_not_data_json(self):
        path = ui_prefs.prefs_path(PROJECT_ROOT)
        self.assertEqual(path.name, "magos_ui_prefs.json")
        self.assertNotEqual(path.name, "data.json")
        self.assertIn("magos_runtime", str(path))

    def test_build_open_url_uses_clean_start_path(self):
        url = ui_prefs.build_open_url("http://localhost:5500/?x=1", "launch-123")
        parts = urlsplit(url)
        self.assertEqual(parts.path, ui_prefs.LAUNCH_OPEN_PATH)
        self.assertEqual(parts.query, "")
        self.assertNotIn("magos_launch", url)

    def test_evaluate_launch_show_consumes_pending(self):
        show, pending = ui_prefs.evaluate_launch_show(True, True, True)
        self.assertTrue(show)
        self.assertFalse(pending)
        show_off, pending_off = ui_prefs.evaluate_launch_show(False, True, True)
        self.assertFalse(show_off)
        self.assertFalse(pending_off)

    def test_bad_json_defaults_false_without_raising(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = ui_prefs.prefs_path(temp_dir)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{not-json", encoding="utf-8")
            self.assertFalse(ui_prefs.load_prefs(temp_dir)["first_experience_on_launch"])

    def test_help_checkbox_is_adjacent_to_restart_button(self):
        html = (FRONTEND_SRC / "index.html").read_text(encoding="utf-8")
        restart = html.index("BtnRestartFirstExperience")
        checkbox = html.index("ChkFirstExperienceOnLaunch")
        self.assertGreater(checkbox, restart)
        self.assertLess(checkbox - restart, 400)

    def test_help_panel_has_three_control_rows(self):
        html = (FRONTEND_SRC / "index.html").read_text(encoding="utf-8")
        help_start = html.index('<div id="ContainerHelp">')
        help_end = html.index("</div>", help_start)
        help_html = html[help_start:help_end]
        self.assertNotIn("ParagraphHelp", help_html)
        positions = [help_html.index(token) for token in (
            "BtnGetHelp", "BtnRestartFirstExperience", "ChkFirstExperienceOnLaunch"
        )]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('id="ChkFirstExperienceOnLaunch" type="checkbox"', help_html)
        self.assertIn('id="ChkFirstExperienceOnLaunchText"', help_html)

    def test_help_language_contract_does_not_replace_checkbox_label(self):
        source = (FRONTEND_SRC / "index.js").read_text(encoding="utf-8")
        self.assertNotRegex(
            source,
            r"setInnerTextIf\(\s*ChkFirstExperienceOnLaunchLabel",
        )
        self.assertIn('ChkFirstExperienceOnLaunchText', source)
        for language in ("hans", "hant", "en"):
            language_block = source[source.index(f"{language}: {{"):]
            self.assertIn("BtnRestartFirstExperience", language_block)

    def test_help_panel_css_keeps_switch_visible(self):
        css = (FRONTEND_SRC / "index.css").read_text(encoding="utf-8")
        self.assertIn("help-switch", css)
        self.assertIn("#ChkFirstExperienceOnLaunch", css)
        self.assertRegex(css, r"#PanelHelp\s*\{[\s\S]*?outline:")
        container_match = re.search(
            r"#ContainerHelp\s*\{(?P<body>[^}]*)\}", css
        )
        self.assertIsNotNone(container_match)
        container_css = container_match.group("body")
        self.assertNotRegex(container_css, r"(?<!min-)height:\s*30px")
        self.assertNotIn("overflow: hidden", container_css)

    def test_launch_frontend_contracts(self):
        html = (FRONTEND_SRC / "index.html").read_text(encoding="utf-8")
        index_js = (FRONTEND_SRC / "index.js").read_text(encoding="utf-8")
        first_experience = (FRONTEND_SRC / "first-experience.js").read_text(encoding="utf-8")
        self.assertIn("ChkFirstExperienceOnLaunch", html)
        self.assertIn("ChkFirstExperienceOnLaunch", index_js)
        for required in (
            "should_show_guide",
            "consume_launch",
            "/api/ui_prefs",
            "if (!isDone()) show()",
        ):
            self.assertIn(required, first_experience)


if __name__ == "__main__":
    unittest.main()
