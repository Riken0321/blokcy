import threading
import time
import unittest

from HttpServer.mylib.InputKeys import KeyPressTracker, normalize_input_key

# Blockly examples:
# program_start -> repeat_forever -> if magos_key_pressed("a"):
#     change_emoji(0); magos_time(0.05)
# program_start -> magos_wait_key("a") -> change_emoji(0)


class InputKeysTests(unittest.TestCase):
    def make_tracker(self, stop_checker=None):
        tracker = KeyPressTracker(stop_checker=stop_checker)
        tracker._available = True
        tracker._running = True
        return tracker

    def test_normalizes_supported_keys(self):
        self.assertEqual(normalize_input_key("A"), "a")
        self.assertEqual(normalize_input_key("Spacebar"), "space")
        self.assertEqual(normalize_input_key("f5"), "")

    def test_pressed_false_without_edge(self):
        self.assertFalse(self.make_tracker().pressed("a"))

    def test_pressed_true_then_clears_edge(self):
        tracker = self.make_tracker()
        tracker.feed_key_press("a")
        self.assertTrue(tracker.pressed("a"))
        self.assertFalse(tracker.pressed("a"))

    def test_consumption_callback_reports_real_pressed_consumer_and_source(self):
        consumed = []
        tracker = KeyPressTracker(
            consume_callback=lambda key, source, consumer: consumed.append(
                (key, source, consumer)
            )
        )
        tracker._available = True
        tracker._running = True
        tracker.feed_key_press("A", source="dom")
        self.assertTrue(tracker.pressed("a"))
        self.assertEqual(consumed, [("a", "dom", "pressed")])
        self.assertFalse(tracker.pressed("a"))
        self.assertEqual(consumed, [("a", "dom", "pressed")])

    def test_wait_consumption_callback_reports_pynput_source(self):
        consumed = []
        tracker = KeyPressTracker(
            consume_callback=lambda key, source, consumer: consumed.append(
                (key, source, consumer)
            )
        )
        tracker._available = True
        tracker._running = True
        tracker._record_press("a", "pynput")
        self.assertTrue(tracker.wait("a", timeout=0.1))
        self.assertEqual(consumed, [("a", "pynput", "wait")])

    def test_key_repeat_while_held_is_not_new_edge(self):
        tracker = self.make_tracker()
        tracker.feed_key_press("a")
        tracker.feed_key_press("a")
        self.assertTrue(tracker.pressed("a"))
        self.assertFalse(tracker.pressed("a"))
        tracker.feed_key_release("a")
        tracker.feed_key_press("a")
        self.assertTrue(tracker.pressed("a"))

    def test_wait_succeeds_on_edge(self):
        tracker = self.make_tracker()
        threading.Timer(0.03, lambda: tracker.feed_key_press("a")).start()
        self.assertTrue(tracker.wait("a", timeout=0.5))

    def test_wait_times_out(self):
        tracker = self.make_tracker()
        started = time.monotonic()
        self.assertFalse(tracker.wait("a", timeout=0.04))
        self.assertGreaterEqual(time.monotonic() - started, 0.03)

    def test_wait_stops_when_task_stops(self):
        running = [True]
        tracker = self.make_tracker(lambda: running[0])
        threading.Timer(0.03, lambda: running.__setitem__(0, False)).start()
        self.assertFalse(tracker.wait("a", timeout=0.5))

    def test_unavailable_tracker_degrades(self):
        tracker = KeyPressTracker()
        tracker._available = False
        self.assertFalse(tracker.pressed("a"))
        self.assertFalse(tracker.wait("a", timeout=0.01))

    def test_unsupported_key_is_ignored(self):
        tracker = self.make_tracker()
        tracker.feed_key_press("f5")
        self.assertFalse(tracker.pressed("f5"))

    def test_clear_key_removes_pending_and_held_edge(self):
        tracker = self.make_tracker()
        tracker.feed_key_press("a")
        tracker.clear_key("a")
        self.assertFalse(tracker.pressed("a"))
        tracker.feed_key_press("a")
        self.assertTrue(tracker.pressed("a"))

    def test_concurrent_waiters_receive_their_own_edges(self):
        tracker = self.make_tracker()
        results = []
        threads = [threading.Thread(target=lambda: results.append(tracker.wait("a", 0.5))) for _ in range(2)]
        for thread in threads:
            thread.start()
        time.sleep(0.03)
        tracker.feed_key_press("a")
        tracker.feed_key_release("a")
        time.sleep(0.03)
        tracker.feed_key_press("a")
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(results), [True, True])


if __name__ == "__main__":
    unittest.main()
