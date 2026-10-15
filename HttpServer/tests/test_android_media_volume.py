import unittest

from mylib.android_media_volume import AndroidMediaVolume, index_to_level, level_to_index


class MediaVolumeMappingTests(unittest.TestCase):
    def test_level_to_index_endpoints(self):
        self.assertEqual(level_to_index(0, 15), 0)
        self.assertEqual(level_to_index(10, 15), 15)

    def test_level_to_index_rounds_half_up(self):
        self.assertEqual(level_to_index(1, 15), 2)
        self.assertEqual(level_to_index(5, 15), 8)

    def test_level_to_index_clamps_both_inputs(self):
        self.assertEqual(level_to_index(-4, 15), 0)
        self.assertEqual(level_to_index(30, 15), 15)
        self.assertEqual(level_to_index(5, -1), 0)

    def test_index_to_level_endpoints(self):
        self.assertEqual(index_to_level(0, 15), 0)
        self.assertEqual(index_to_level(15, 15), 10)

    def test_index_to_level_rounds_half_up(self):
        self.assertEqual(index_to_level(1, 4), 3)
        self.assertEqual(index_to_level(3, 4), 8)

    def test_index_to_level_clamps_index(self):
        self.assertEqual(index_to_level(-3, 15), 0)
        self.assertEqual(index_to_level(99, 15), 10)

    def test_zero_max_index_is_safe(self):
        self.assertEqual(index_to_level(9, 0), 0)
        self.assertEqual(level_to_index(9, 0), 0)


class MediaVolumeValidationTests(unittest.TestCase):
    def test_post_rejects_non_integer_and_boolean(self):
        adapter = AndroidMediaVolume()
        for invalid in (None, "5", 5.0, True):
            with self.subTest(invalid=invalid):
                payload, status = adapter.set(invalid)
                self.assertEqual(status, 400)
                self.assertEqual(payload["code"], 400)

    def test_post_rejects_out_of_range_before_loading_bridge(self):
        adapter = AndroidMediaVolume()
        for invalid in (-1, 11):
            with self.subTest(invalid=invalid):
                payload, status = adapter.set(invalid)
                self.assertEqual(status, 400)
                self.assertIn("out of range", payload["msg"])


if __name__ == "__main__":
    unittest.main()
