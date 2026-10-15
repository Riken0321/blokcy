"""B5 0x11 音色切换帧 hex 与固件参考一致。"""
import unittest


def build_voice_switch_frame(voice_id: str) -> bytes:
    id_bytes = voice_id.encode("utf-8")
    length = len(id_bytes)
    return bytes([0xAA, 0x55, 0xB5, 0x11, length]) + id_bytes + bytes([0x0D, 0x0A])


VOICE_FRAME_CASES = [
    (
        "7481299960424628278",
        "通用男声",
        "aa55b51113373438313239393936303432343632383237380d0a",
    ),
    (
        "7468512265134899251",
        "知性女声",
        "aa55b51113373436383531323236353133343839393235310d0a",
    ),
    (
        "7481299960428888103",
        "港剧男神",
        "aa55b51113373438313239393936303432383838383130330d0a",
    ),
    (
        "7481299960428904487",
        "广东女仔",
        "aa55b51113373438313239393936303432383930343438370d0a",
    ),
]


class VoiceIdFrameTests(unittest.TestCase):
    def test_all_preset_frames_match_firmware_hex(self):
        for voice_id, _label, expected_hex in VOICE_FRAME_CASES:
            with self.subTest(voice_id=voice_id):
                frame = build_voice_switch_frame(voice_id)
                self.assertEqual(frame.hex(), expected_hex)
                self.assertEqual(len(voice_id), 19)

    def test_frame_length_is_26_for_19_digit_id(self):
        frame = build_voice_switch_frame("7481299960424628278")
        self.assertEqual(len(frame), 26)
        self.assertEqual(frame[4], 0x13)


if __name__ == "__main__":
    unittest.main()
