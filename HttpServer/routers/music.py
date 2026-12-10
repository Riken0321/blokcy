"""Audio playback, music catalog and transfer routes."""

def register(app, server):
    app.add_url_rule("/VoicePlay", view_func=server.VoicePlay, methods=["POST"])
    app.add_url_rule("/api/upload_music", view_func=server.upload_music, methods=["POST"])
    app.add_url_rule("/api/play_music", view_func=server.play_music_by_name, methods=["POST"])
    app.add_url_rule("/api/pause_music", view_func=server.pause_music, methods=["POST"])
    app.add_url_rule("/api/music_data", view_func=server.get_music_data, methods=["GET"])
    app.add_url_rule("/api/music/sync_now", view_func=server.music_sync_now, methods=["POST"])
    app.add_url_rule("/api/robot/speech_rate", view_func=server.set_speech_rate, methods=["POST"])
    app.add_url_rule(
        "/api/host/media_volume",
        view_func=server.host_media_volume,
        methods=["GET", "POST"],
    )
    app.add_url_rule("/api/robot/voice_id", view_func=server.set_voice_id, methods=["POST"])
    app.add_url_rule(
        "/api/music_upload/stream",
        view_func=server.music_upload_stream,
        methods=["GET"],
    )
    app.add_url_rule(
        "/api/music_upload/status/<transfer_id>",
        view_func=server.music_upload_status,
        methods=["GET"],
    )
    app.add_url_rule("/api/delete_music", view_func=server.delete_music, methods=["POST"])
