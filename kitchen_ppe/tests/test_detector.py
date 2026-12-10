import logging
import tempfile
import unittest
from pathlib import Path

import numpy as np

from kitchen_ppe.backend.detection.config import DetectionConfig
from kitchen_ppe.backend.detection.detector import Person, PersonTracker
from kitchen_ppe.backend.zones.resolver import ZoneResolver
from kitchen_ppe.backend.zones.store import ZoneStore

log = logging.getLogger("test")
log.addHandler(logging.NullHandler())
REPO = Path(__file__).resolve().parents[2]


def cfg(**kw) -> DetectionConfig:
    base = dict(enabled=True, model=str(REPO / "yolo11n.pt"), device="", conf=0.4, iou=0.5, imgsz=320, half=False,
                detect_interval_s=0.0, tracker="botsort.yaml", stream_max_width=960, jpeg_quality=80)
    base.update(kw)
    return DetectionConfig(**base)


class Placement(unittest.TestCase):
    def setUp(self):
        self.store = ZoneStore(Path(tempfile.mkdtemp()) / "zones.json")
        self.tracker = PersonTracker(cfg(), log, zones=ZoneResolver(self.store))

    def test_place_attaches_zones_and_requirements(self):
        self.store.add_zone("c1", "Kitchen", [[0, 0], [1, 0], [1, 1], [0, 1]], requires=["hairnet"])
        people = [Person(conf=0.9, box=(10, 10, 50, 90), track_id=1)]
        out = self.tracker.place("c1", people, 100, 100)
        self.assertEqual((out[0].zones, out[0].requires, out[0].track_id), (("Kitchen",), ("hairnet",), 1))

    def test_place_without_zones_is_identity(self):
        t = PersonTracker(cfg(), log)
        people = [Person(conf=0.9, box=(1, 2, 3, 4))]
        self.assertEqual(t.place("c1", people, 10, 10), people)

    def test_annotate_returns_jpeg(self):
        self.store.add_zone("c1", "Prep", [[0.1, 0.1], [0.5, 0.1], [0.5, 0.5]], requires=["gloves"])
        frame = np.zeros((120, 160, 3), np.uint8)
        jpg = self.tracker._annotate(frame, [Person(conf=0.9, box=(10, 10, 60, 100), track_id=3, requires=("gloves",))], "c1")
        self.assertTrue(jpg.startswith(b"\xff\xd8"))

    def test_status_before_start(self):
        st = self.tracker.status()
        self.assertFalse(st["enabled"])
        self.assertEqual(st["people"], [])


class Disabled(unittest.TestCase):
    def test_disabled_by_config(self):
        t = PersonTracker(cfg(enabled=False), log)
        t.start()
        self.assertFalse(t.enabled)
        self.assertIn("KPPE_DETECT_ENABLED", t.disabled_reason)


@unittest.skipUnless((REPO / "yolo11n.pt").is_file(), "yolo11n.pt not present")
class RealModel(unittest.TestCase):
    """Loads the real COCO model once: start-up, person-only filtering, and the observe() hook."""

    @classmethod
    def setUpClass(cls):
        cls.tracker = PersonTracker(cfg(device="cpu"), log)
        cls.tracker.start()

    def test_started(self):
        self.assertTrue(self.tracker.enabled, self.tracker.disabled_reason)
        self.assertEqual(self.tracker._person_id, 0)

    def test_blank_frame_has_nobody_and_hook_publishes(self):
        frame = np.full((240, 320, 3), 90, np.uint8)
        self.tracker.observe("c1", frame, 1.0)
        st = self.tracker.status()
        self.assertEqual(st["people"], [])
        self.assertEqual(st["frame"], {"width": 320, "height": 240})
        self.assertTrue(self.tracker.latest_jpeg().startswith(b"\xff\xd8"))


if __name__ == "__main__":
    unittest.main()
