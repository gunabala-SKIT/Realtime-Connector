"""Several cameras in one app: camera settings (CAMn_ prefix) and the API with two cameras."""
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from kitchen_ppe.backend.api.routes import create_app
from kitchen_ppe.backend.cameras.config import CameraConfig, load_cameras
from kitchen_ppe.backend.cameras.runner import CameraRunner
from kitchen_ppe.backend.config import ensure_env_loaded
from kitchen_ppe.backend.database.db import Database
from kitchen_ppe.backend.detection.config import DetectionConfig
from kitchen_ppe.backend.detection.detector import PersonTracker
from kitchen_ppe.backend.ppe.monitor import PPEMonitor
from kitchen_ppe.backend.units import CameraUnit
from kitchen_ppe.backend.violations.store import ViolationStore
from kitchen_ppe.backend.zones.resolver import ZoneResolver
from kitchen_ppe.backend.zones.store import ZoneStore

from .make_test_clip import make_clip
from .test_api import cam_cfg, wait_until
from .test_ppe_monitor import cfg as ppe_cfg

log = logging.getLogger("test")
log.addHandler(logging.NullHandler())
SQUARE = [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]]


def env(**values: str):
    """os.environ with only these camera keys (no KPPE_/CAMn_ camera keys from a local .env)."""
    ensure_env_loaded()   # read the .env now, so it can't add keys inside the patch
    base = {k: v for k, v in os.environ.items() if not (k.startswith("KPPE_CAMERA") or k.startswith("CAM")
                                                        or k.startswith("KPPE_OPEN_TIMEOUT") or k.startswith("KPPE_RTSP"))}
    return mock.patch.dict(os.environ, {**base, **values}, clear=True)


class CameraSettings(unittest.TestCase):
    def test_one_camera_when_no_cam2_source(self):
        with env(KPPE_CAMERA_SOURCE="rtsp://10.0.0.1/a"):
            cams = load_cameras()
        self.assertEqual([c.camera_id for c in cams], ["camera-1"])

    def test_cam2_has_its_own_identity_and_inherits_connection_settings(self):
        with env(KPPE_CAMERA_SOURCE="rtsp://10.0.0.1/a", KPPE_CAMERA_USER="u1", KPPE_CAMERA_PASSWORD="p1",
                 KPPE_CAMERA_NAME="Basin", KPPE_OPEN_TIMEOUT_MS="1234", KPPE_RTSP_TRANSPORT="udp",
                 CAM2_KPPE_CAMERA_SOURCE="rtsp://10.0.0.2/b"):
            c1, c2 = load_cameras()
        self.assertEqual((c2.camera_id, c2.camera_name), ("camera-2", "Camera 2"))
        self.assertEqual(c2.source, "rtsp://10.0.0.2/b")
        self.assertEqual((c2.camera_user, c2.camera_password), ("", ""))   # never camera 1's credentials
        self.assertEqual(c2.opencv_source(), "rtsp://10.0.0.2/b")
        self.assertEqual((c2.open_timeout_ms, c2.rtsp_transport), (1234, "udp"))
        self.assertEqual((c1.camera_name, c1.camera_user), ("Basin", "u1"))

    def test_cam2_own_value_wins(self):
        with env(KPPE_CAMERA_SOURCE="0", KPPE_OPEN_TIMEOUT_MS="1234", CAM2_KPPE_CAMERA_SOURCE="1",
                 CAM2_KPPE_OPEN_TIMEOUT_MS="999", CAM2_KPPE_CAMERA_ID="sink-side", CAM2_KPPE_CAMERA_NAME="Sink"):
            _, c2 = load_cameras()
        self.assertEqual((c2.camera_id, c2.camera_name, c2.open_timeout_ms), ("sink-side", "Sink", 999))

    def test_camera_1_unchanged_by_prefix_logic(self):
        with env(KPPE_CAMERA_SOURCE="0", KPPE_OPEN_TIMEOUT_MS="1234"):
            c1 = CameraConfig.load()
        self.assertEqual((c1.camera_id, c1.camera_name, c1.open_timeout_ms), ("camera-1", "Camera 1", 1234))

    def test_duplicate_ids_refused(self):
        with env(KPPE_CAMERA_SOURCE="0", CAM2_KPPE_CAMERA_SOURCE="1", CAM2_KPPE_CAMERA_ID="camera-1"):
            with self.assertRaises(ValueError):
                load_cameras()

    def test_cam3_without_cam2(self):
        with env(KPPE_CAMERA_SOURCE="0", CAM3_KPPE_CAMERA_SOURCE="2"):
            ids = [c.camera_id for c in load_cameras()]
        self.assertEqual(ids, ["camera-1", "camera-3"])


def named_cfg(source: str, camera_id: str, name: str):
    c = cam_cfg(source)
    c.camera_id, c.camera_name = camera_id, name
    return c


class TwoCameraApi(unittest.TestCase):
    """The full app with two synthetic video cameras. Person tracking is off by config (no model)."""

    @classmethod
    def setUpClass(cls):
        tmp = Path(tempfile.mkdtemp())
        for n in (1, 2):
            make_clip(str(tmp / f"clip{n}.mp4"), fps=10, duration_s=3.0)
        cls.zones = ZoneStore(tmp / "zones.json")
        cls.db = Database(tmp / "k.db")
        cls.violations = ViolationStore(cls.db, tmp / "snaps")
        det = DetectionConfig(enabled=False, model="yolo11n.pt", device="", conf=0.4, iou=0.5, imgsz=320, half=False,
                              detect_interval_s=0.3, tracker="botsort.yaml", stream_max_width=960, jpeg_quality=80)
        resolver = ZoneResolver(cls.zones)
        cls.units = [CameraUnit(CameraRunner(named_cfg(str(tmp / f"clip{n}.mp4"), f"c{n}", name), log),
                                PersonTracker(det, log, zones=resolver), PPEMonitor(ppe_cfg(), resolver, cls.violations, log))
                     for n, name in ((1, "Basin camera"), (2, "Line camera"))]
        cls.client = TestClient(create_app(zone_store=cls.zones, violation_store=cls.violations, units=cls.units))
        cls.client.__enter__()
        wait_until(lambda: all(u.runner.latest_jpeg() is not None for u in cls.units))

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)
        cls.db.close()

    def test_lists_both_cameras(self):
        cams = self.client.get("/api/cameras").json()
        self.assertEqual([(c["id"], c["name"]) for c in cams], [("c1", "Basin camera"), ("c2", "Line camera")])
        self.assertTrue(all(c["tracking"] is False and c["ppe"] is False for c in cams))

    def test_each_camera_has_its_own_status_and_frames(self):
        self.assertEqual(self.client.get("/api/status").json()["camera_id"], "c1")   # default: the first camera
        self.assertEqual(self.client.get("/api/status?camera=c2").json()["camera_id"], "c2")
        self.assertTrue(wait_until(lambda: self.client.get("/api/status?camera=c2").json()["frames_received"] > 0))
        r = self.client.get("/live/frame.jpg?camera=c2")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b"\xff\xd8"))
        self.assertEqual(self.client.get("/api/people?camera=c2").json()["enabled"], False)
        self.assertIn("person tracking is off", self.client.get("/api/ppe/status?camera=c2").json()["disabled_reason"])

    def test_unknown_camera_is_404(self):
        for url in ("/api/status?camera=nope", "/live/frame.jpg?camera=nope", "/api/people?camera=nope",
                    "/api/ppe/status?camera=nope"):
            self.assertEqual(self.client.get(url).status_code, 404, url)
        self.assertEqual(self.client.post("/api/reconnect?camera=nope").status_code, 404)

    def test_zones_belong_to_their_camera(self):
        z = self.client.post("/api/zones", json={"camera_id": "c2", "name": "Line", "points": SQUARE,
                                                 "requires": ["hairnet"]}).json()
        try:
            self.assertEqual([x["name"] for x in self.client.get("/api/zones?camera_id=c2").json()], ["Line"])
            self.assertNotIn("Line", [x["name"] for x in self.client.get("/api/zones?camera_id=c1").json()])
        finally:
            self.client.delete(f"/api/zones/{z['id']}")


if __name__ == "__main__":
    unittest.main()
