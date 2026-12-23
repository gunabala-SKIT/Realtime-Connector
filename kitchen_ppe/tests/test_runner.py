"""Reading frames never waits for detection (plan §2.1i, the laggy phone camera, 2026-12-15)."""
import threading
import time
import unittest

import numpy as np

from kitchen_ppe.backend.cameras.runner import CameraRunner


class FastStream:
    """A camera giving a new frame every 5 ms (200 fps), counting reads."""
    def __init__(self):
        self.cap, self.reads, self.should_reconnect = object(), 0, False
        self.frame = np.zeros((48, 64, 3), np.uint8)

    def open(self): return True
    def connect(self): return True
    def stop(self): pass
    def release(self): self.cap = None

    def read_frame(self):
        time.sleep(0.005)
        self.reads += 1
        return True, self.frame


class Cfg:
    camera_id, camera_name, stream_max_width, jpeg_quality, reconnect_wait_seconds = "c1", "Cam", 0, 80, 1.0


class ReadingNeverWaits(unittest.TestCase):
    def run_for(self, hook, seconds=1.0):
        r = CameraRunner(Cfg(), logger=type("L", (), {"info": print, "warning": print,
                                                       "exception": print})())
        r.stream = FastStream()
        r.frame_hooks.append(hook)
        r.start()
        time.sleep(seconds)
        r.stop()
        return r

    def test_a_slow_hook_does_not_slow_reading(self):
        calls = []
        def slow(cam, frame, ts):
            calls.append(ts)
            time.sleep(0.1)                                  # detection taking 100 ms
        r = self.run_for(slow)
        self.assertGreater(r.stream.reads, 120)              # ~200 a second; was ~10 with the hook inline
        self.assertTrue(4 <= len(calls) <= 12, len(calls))   # the hook still runs, on the newest frame
        self.assertEqual(calls, sorted(calls))               # in order
        self.assertIsNotNone(r.latest_jpeg())                # the live view is made too

    def test_a_failing_hook_does_not_stop_the_camera(self):
        def bad(cam, frame, ts):
            raise RuntimeError("boom")
        r = self.run_for(bad, 0.3)
        self.assertGreater(r.stream.reads, 30)

    def test_stop_ends_every_thread(self):
        r = self.run_for(lambda *a: None, 0.2)
        self.assertFalse(r._thread.is_alive())
        self.assertFalse(any(w.is_alive() for w in r._workers))


if __name__ == "__main__":
    unittest.main()
