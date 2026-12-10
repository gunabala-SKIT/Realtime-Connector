import logging
import os
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from kitchen_ppe.backend.api.routes import create_app, mjpeg_chunks
from kitchen_ppe.backend.cameras.config import CameraConfig
from kitchen_ppe.backend.cameras.runner import CameraRunner
from kitchen_ppe.backend.database.db import Database
from kitchen_ppe.backend.detection.config import DetectionConfig
from kitchen_ppe.backend.detection.detector import PersonTracker
from kitchen_ppe.backend.ppe.monitor import PPEMonitor

from .test_ppe_monitor import cfg as ppe_cfg
from kitchen_ppe.backend.violations.store import ViolationStore
from kitchen_ppe.backend.zones.resolver import ZoneResolver
from kitchen_ppe.backend.zones.store import ZoneStore

from .make_test_clip import make_clip

log = logging.getLogger("test")
log.addHandler(logging.NullHandler())
SQUARE = [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]]


def cam_cfg(source: str) -> CameraConfig:
    return CameraConfig(camera_id="c1", camera_name="Test Kitchen", source=source, camera_user="", camera_password="",
                        rtsp_transport="tcp", open_timeout_ms=2000, read_retry_limit=3, reconnect_wait_seconds=0.05,
                        reconnect_max_attempts=2, startup_max_attempts=2, capture_buffer=None, ffmpeg_loglevel=None,
                        stream_max_width=200, jpeg_quality=80)


def wait_until(fn, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if fn():
            return True
        time.sleep(0.05)
    return fn()


class Api(unittest.TestCase):
    """The full app against a real (synthetic) video file. Person tracking is switched off by config
    so this needs no model; the model path is covered in test_detector.py."""

    @classmethod
    def setUpClass(cls):
        tmp = Path(tempfile.mkdtemp())
        clip = str(tmp / "clip.mp4")
        make_clip(clip, fps=10, duration_s=3.0)
        cls.runner = CameraRunner(cam_cfg(clip), log)
        cls.zones = ZoneStore(tmp / "zones.json")
        cls.db = Database(tmp / "k.db")
        cls.violations = ViolationStore(cls.db, tmp / "snaps")
        det = DetectionConfig(enabled=False, model="yolo11n.pt", device="", conf=0.4, iou=0.5, imgsz=320, half=False,
                              detect_interval_s=0.3, tracker="botsort.yaml", stream_max_width=960, jpeg_quality=80)
        cls.tracker = PersonTracker(det, log, zones=ZoneResolver(cls.zones))
        cls.monitor = PPEMonitor(ppe_cfg(), ZoneResolver(cls.zones), cls.violations, log)
        cls.client = TestClient(create_app(cls.runner, tracker=cls.tracker, zone_store=cls.zones,
                                           violation_store=cls.violations, monitor=cls.monitor))
        cls.client.__enter__()
        wait_until(lambda: cls.runner.latest_jpeg() is not None)

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)
        cls.db.close()

    def test_pages_render(self):
        for url, text in (("/", "Hairnet and glove checks"), ("/dashboard", "People in view"), ("/zones", "Required in this zone")):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
            self.assertIn(text, r.text, url)
            self.assertIn("Test Kitchen", r.text)

    def test_camera_frame(self):
        self.assertTrue(wait_until(lambda: self.client.get("/api/status").json()["frames_received"] > 0))
        r = self.client.get("/live/frame.jpg")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b"\xff\xd8"))

    def test_people_when_tracking_off(self):
        st = self.client.get("/api/people").json()
        self.assertFalse(st["enabled"])
        self.assertEqual(self.client.get("/live/annotated.mjpg").status_code, 503)

    def test_ppe_status_says_why_it_is_off(self):
        st = self.client.get("/api/ppe/status").json()
        self.assertFalse(st["enabled"])
        self.assertIn("person tracking is off", st["disabled_reason"])
        self.assertIn("person tracking is off", self.client.get("/").text)

    def test_zone_crud(self):
        r = self.client.post("/api/zones", json={"camera_id": "c1", "name": "Prep A", "points": SQUARE, "requires": ["gloves", "hairnet"]})
        self.assertEqual(r.status_code, 200, r.text)
        z = r.json()
        self.assertEqual(z["requires"], ["hairnet", "gloves"])
        self.assertEqual(self.client.post("/api/zones", json={"camera_id": "c1", "name": "Bad", "points": SQUARE,
                                                              "requires": ["helmet"]}).status_code, 400)
        r = self.client.patch(f"/api/zones/{z['id']}", json={"requires": ["gloves"]})
        self.assertEqual(r.json()["requires"], ["gloves"])
        self.assertIn("Prep A", [x["name"] for x in self.client.get("/api/zones?camera_id=c1").json()])
        self.assertEqual(self.client.delete(f"/api/zones/{z['id']}").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/zones/{z['id']}").status_code, 400)

    def test_violations_flow(self):
        v = self.violations.record(camera_id="c1", track_id=7, zone="Prep", items=["hairnet"], snapshot_jpeg=b"\xff\xd8x")
        body = self.client.get("/api/violations?window=today").json()
        self.assertIn(v.id, [x["id"] for x in body["violations"]])
        self.assertEqual(self.client.get(f"/api/violations/{v.id}/snapshot").content, b"\xff\xd8x")
        r = self.client.post(f"/api/violations/{v.id}", json={"status": "false_alarm"})
        self.assertEqual(r.json()["status"], "false_alarm")
        self.assertEqual(self.client.post(f"/api/violations/{v.id}", json={"status": "gone"}).status_code, 400)
        self.assertEqual(self.client.post("/api/violations/99999", json={"status": "ack"}).status_code, 404)
        self.assertEqual(self.client.get("/api/violations?status=bogus").status_code, 400)
        s = self.client.get("/api/violations/summary").json()
        self.assertGreaterEqual(s["by_status"]["false_alarm"], 1)
        no_snap = self.violations.record(camera_id="c1", track_id=8, zone=None, items=["gloves"])
        self.assertEqual(self.client.get(f"/api/violations/{no_snap.id}/snapshot").status_code, 404)


class Mjpeg(unittest.TestCase):
    def test_chunk_and_idle_stop(self):
        class Src:
            def latest_jpeg(self):
                return b"\xff\xd8abc"
        gen = mjpeg_chunks(Src(), idle_timeout=0.1, poll_interval=0.01)
        self.assertIn(b"\xff\xd8abc", next(gen))
        self.assertEqual(list(gen), [])  # same frame object again -> idles out


if __name__ == "__main__":
    unittest.main()
