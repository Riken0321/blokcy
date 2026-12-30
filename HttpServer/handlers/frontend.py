"""Browser pages, bundled assets, runtime data and launch preferences."""

import json
import os
import re
import sys

from flask import jsonify, redirect, render_template, request, send_file, send_from_directory

from HttpServer.mylib import ui_prefs


class FrontendHandlers:
    """Browser pages, bundled assets, runtime data and launch preferences."""

    CAMERA_SCORES_FILE = "cameraScores.json"
    CAMERA_SCORES_DETAIL_FILE = "cameraScoresDetail.json"
    SUDOKU_SCORES_FILE = "sudokuScores.json"
    UPLOAD_FOLDER = "uploads"
    sudoku_excel_file_path = "sudokuData.xlsx"

    def serve_manual(self):
        pdf_path = os.path.join(self.app.root_path, 'static', 'docs', 'INSTRUCTION Manual.pdf')
        if not os.path.exists(pdf_path):
            self.logger.error(f"Manual file not found at: {pdf_path}")
            return jsonify({"error": "Manual not found"}), 404
        return send_file(pdf_path, mimetype='application/pdf', as_attachment=False)

    def _bundled_web_dirs(self):
        """Prefer MagoSever_V3/web (../web from HttpServer); MEIPASS/web when frozen."""
        dirs = []
        mei = getattr(sys, "_MEIPASS", None) if getattr(sys, "frozen", False) else None
        if mei:
            dirs.append(os.path.join(mei, "web"))
        dirs.append(os.path.abspath(os.path.join(self.current_dir, "..", "web")))
        return dirs

    def _frontend_candidate_dirs(self):
        """Page shell (/ , /action, bundle, models) only from web/ — never static or MagosFrontend."""
        return self._bundled_web_dirs()

    def _frontend_dist_dir(self):
        """Only MagoSever_V3/web (or MEIPASS/web when frozen). No static/MagosFrontend fallback."""
        for path in self._frontend_candidate_dirs():
            if os.path.isfile(os.path.join(path, "index.html")) or os.path.isfile(
                os.path.join(path, "action.html")
            ):
                return path
        # Prefer first web candidate even if incomplete (callers handle missing files / 503).
        candidates = self._frontend_candidate_dirs()
        if candidates:
            return candidates[0]
        return os.path.abspath(os.path.join(self.current_dir, "..", "web"))

    def _blockly_index_html_path(self):
        for dist in self._frontend_candidate_dirs():
            frontend_index = os.path.join(dist, "index.html")
            if os.path.isfile(frontend_index):
                return frontend_index
        return None

    def _action_workbench_html_path(self):
        for dist in self._frontend_candidate_dirs():
            dist_action = os.path.join(dist, "action.html")
            if os.path.isfile(dist_action):
                return dist_action
        return None

    def serve_frontend_bundle(self):
        return send_file(os.path.join(self._frontend_dist_dir(), "bundle.js"))

    def serve_frontend_model(self, filename):
        return send_from_directory(
            os.path.join(self._frontend_dist_dir(), "models"), filename
        )

    def serve_frontend_asset(self, filename):
        return send_from_directory(self._frontend_dist_dir(), filename)

    def serve_favicon(self):
        """Browser tab / shortcut icon: solid-white MAGOSMASTER app icon."""
        static_dir = os.path.join(self.current_dir, "static")
        for name in ("favicon.ico", os.path.join("images", "AppIcon.ico")):
            path = os.path.join(static_dir, name)
            if os.path.isfile(path):
                return send_file(path, mimetype="image/x-icon")
        return ("", 404)

    def serve_canonical_data_json(self):
        """Merge runtime manifest (music + user actions) with static seed (action_map + fallback actions) for GET /static/data.json."""
        try:
            merged = {}
            manifest_path = self._music_data_json_path()
            if os.path.isfile(manifest_path):
                try:
                    with open(manifest_path, "r", encoding="utf-8") as f:
                        base = json.load(f)
                    if isinstance(base, dict):
                        merged.update(base)
                except Exception as e:
                    print(f"[Data] manifest read failed: {e}")

            seed_path = os.path.join(self.current_dir, "static", "data.json")
            if os.path.isfile(seed_path):
                try:
                    with open(seed_path, "r", encoding="utf-8") as f:
                        seed = json.load(f)
                    if isinstance(seed, dict):
                        seed_map = seed.get("action_map")
                        if isinstance(seed_map, dict):
                            existing_map = (
                                merged.get("action_map")
                                if isinstance(merged.get("action_map"), dict)
                                else {}
                            )
                            merged_map = dict(seed_map)
                            merged_map.update(existing_map)
                            merged["action_map"] = merged_map
                        seed_actions = seed.get("actions")
                        if (
                            not isinstance(merged.get("actions"), list)
                            or not merged.get("actions")
                        ) and isinstance(seed_actions, list):
                            merged["actions"] = seed_actions
                except Exception as e:
                    print(f"[Data] static seed read failed: {e}")

            if not merged:
                merged = {"music": [], "actions": []}

            resp = jsonify(merged)
            resp.headers["Cache-Control"] = "no-store"
            return resp
        except Exception as e:
            print(f"[Data] serve_canonical_data_json failed: {e}")
            return jsonify({"error": str(e)}), 500

    def index(self):
        frontend_index = self._blockly_index_html_path()
        if frontend_index:
            resp = send_file(frontend_index)
            resp.headers["Cache-Control"] = "no-store"
            return resp
        return render_template("index.html")

    def open_from_process(self):
        """Process-start entry: force a real navigation, then land on a clean `/`."""
        return redirect("/")

    def ui_prefs_api(self):
        """Read or persist launch-only UI preferences without touching data.json."""
        prefs = ui_prefs.load_prefs()
        if request.method == "PUT":
            payload = request.get_json(silent=True) or {}
            enabled = payload.get("first_experience_on_launch") is True
            if not ui_prefs.save_prefs(enabled):
                prefs = dict(ui_prefs.DEFAULT_PREFS)
                prefs["persisted"] = False
            else:
                prefs = ui_prefs.load_prefs()
                prefs["persisted"] = True
        consume = request.method == "GET" and request.args.get("consume_launch") == "1"
        should_show, self._launch_guide_pending = ui_prefs.evaluate_launch_show(
            prefs.get("first_experience_on_launch"),
            self._launch_guide_pending,
            consume,
        )
        prefs["should_show_guide"] = should_show
        return jsonify(prefs)

    def action_index(self):
        frontend_action = self._action_workbench_html_path()
        if frontend_action:
            return send_file(frontend_action)
        return jsonify({"status": "error", "message": "Action workbench is not built"}), 503

    def build_info(self):
        info = {"version": "1.0.0", "kind": "development", "build_id": None, "built_at": None, "notes": "开发环境，版本信息以源码为准。"}
        if getattr(sys, "frozen", False):
            info.update({"version": None, "kind": "unarchived", "notes": "直接打包的未归档测试包。"})
            try:
                with open(os.path.join(sys._MEIPASS, "build_info.json"), encoding="utf-8") as file:
                    candidate = json.load(file)
                if candidate.get("kind") == "archived" and candidate.get("version") and candidate.get("build_id"):
                    info = candidate
            except (OSError, ValueError, AttributeError):
                pass
        else:
            try:
                root = os.path.abspath(os.path.join(self.current_dir, "..", "..", ".."))
                with open(os.path.join(root, "VERSION"), encoding="utf-8") as file:
                    info["version"] = file.read().strip()
                with open(os.path.join(root, "CHANGELOG.md"), encoding="utf-8") as file:
                    content = file.read()
                match = re.search(rf"(?ms)^## \[{re.escape(info['version'])}\][^\n]*\n(.*?)(?=^## |\Z)", content)
                if match:
                    info["notes"] = match.group(1).strip()
            except OSError:
                info["version"] = None
        response = jsonify(info)
        response.headers["X-Magos-Launch"] = self._launch_id
        response.headers["Cache-Control"] = "no-store"
        return response

    def sudu(self):
        return render_template("shudu.html")

    def habcam(self):
        return render_template("RehabCam.html", mobile_camera=self._is_tunnel_request())

    def data(self):
        return render_template("DataManager.html")

    # Inactive camera and Sudoku endpoints and spreadsheet draft.
    # def upload_file(self):
    #     if 'image' not in request.files:
    #         return jsonify({'error': 'No file part'}), 400

    #     file = request.files['image']
    #     if file.filename == '':
    #         return jsonify({'error': 'No selected file'}), 400

    #     filename = f"{datetime.now().strftime('%Y%m%d%H%M%S')}-{file.filename}"
    #     file.save(os.path.join(self.UPLOAD_FOLDER, filename))

    # def submit_movement(self):
    #     try:
    #         data = request.json

    #         with open(self.CAMERA_SCORES_FILE, 'r+') as f:
    #             scores = json.load(f)
    #             scores.append({'data': data})
    #             f.seek(0)
    #             json.dump(scores, f, indent=2)

    #         return jsonify({
    #             'success': True,
    #         })
    #     except Exception as error:
    #         return jsonify({
    #             'success': False,
    #         }), 500

    # def submit_movement_detail(self):
    #     try:
    #         data = request.json

    #         with open(self.CAMERA_SCORES_DETAIL_FILE, 'r+') as f:
    #             scores = json.load(f)
    #             scores.append({'data': data})
    #             f.seek(0)
    #             json.dump(scores, f, indent=2)

    #         return jsonify({
    #             'success': True,
    #         })
    #     except Exception as error:
    #         return jsonify({
    #             'success': False,
    #         }), 500

    # def request_camera(self):
    #     try:
    #         with open(self.CAMERA_SCORES_FILE, 'r') as f:
    #             return jsonify(json.load(f))
    #     except Exception as error:

    # def request_game(self):
    #     try:
    #         with open(self.SUDOKU_SCORES_FILE, 'r') as f:
    #             return jsonify(json.load(f))
    #     except Exception as error:

    # def submit_game(self):
    #     try:
    #         data = request.json
    #         name = data.get('name')
    #         time = data.get('time')
    #         difficulty = data.get('difficulty')
    #         errors = data.get('errors')
    #         hints = data.get('hints')

    #         difficultyR = 5 - difficulty
    #         date_str = datetime.now().strftime('%Y-%m-%d')

    #         print(f'Received data: {name}, {time}, {difficultyR}, {errors}, {hints}')

    #         with open(self.SUDOKU_SCORES_FILE, 'r+') as f:
    #             scores = json.load(f)
    #             scores.append({
    #                 'name': name,
    #                 'time': time,
    #                 'difficulty': difficulty,
    #                 'errors': errors,
    #                 'hints': hints,
    #                 'dateStr': date_str
    #             })
    #             f.seek(0)
    #             json.dump(scores, f, indent=2)

    #         self.save_to_excel(name, time, difficultyR, errors, date_str, hints)

    #         return jsonify({
    #             'success': True,
    #             'message': 'Data received and saved successfully'
    #         })
    #     except Exception as error:
    #         print('Error processing request:', error)
    #         return jsonify({
    #             'success': False,
    #             'message': 'Internal server error',
    #             'error': str(error)

    # def save_to_excel(self,name, time, difficulty, errors, date, hints):
    #     new_data = {
    #         'Name': [name],
    #         'Time': [time],
    #         'Difficulty': [difficulty],
    #         'Errors': [errors],
    #         'Hints': [hints],
    #         'Date': [date]
    #     }

    #     df_new = pd.DataFrame(new_data)

    #     if os.path.exists(self.sudoku_excel_file_path):
    #         df_existing = pd.read_excel(self.sudoku_excel_file_path)
    #         df_combined = pd.concat([df_existing, df_new], ignore_index=True)
    #     else:
    #         df_combined = df_new

    #     df_combined.to_excel(self.sudoku_excel_file_path, index=False)
