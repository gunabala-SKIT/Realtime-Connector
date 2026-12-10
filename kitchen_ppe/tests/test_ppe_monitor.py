"""The whole check path - pose match, wrist-in-zone, decision, confirmation, stored violation with
snapshot - driven synchronously with fake models: no GPU, weights or ultralytics needed."""
import logging
import tempfile
import time
import unittest
from pathlib import Path

import cv2
import numpy as np

from kitchen_ppe.backend.database.db import Database
from kitchen_ppe.backend.detection.detector import Person
from kitchen_ppe.backend.ppe.compliance import Detection
from kitchen_ppe.backend.ppe.config import PPEConfig
from kitchen_ppe.backend.ppe.monitor import PPEMonitor
from kitchen_ppe.backend.ppe.regions import body_parts
from kitchen_ppe.backend.violations.store import ViolationStore
from kitchen_ppe.backend.zones.resolver import ZoneResolver
from kitchen_ppe.backend.zones.store import ZoneStore

from .posekit import make_pose

log = logging.getLogger("test")
log.addHandler(logging.NullHandler())
W = H = 800
BOX = (300.0, 100.0, 500.0, 700.0)        # feet at (0.5, 0.875)
L = ((420.0, 330.0), (440.0, 420.0))     # left hand ends near (447, 451) -> (0.56, 0.56)
R = ((380.0, 330.0), (360.0, 420.0))     # right hand near (353, 451) -> (0.44, 0.56)
FLOOR = [[0, 0.8], [1, 0.8], [1, 1], [0, 1]]
TABLE_RIGHT_OF_PERSON = [[0.52, 0.5], [0.9, 0.5], [0.9, 0.65], [0.52, 0.65]]   # only the left hand is over it
TABLE_AT_CHEST_LEVEL_AWAY_FROM_HANDS = [[0.3, 0.3], [0.7, 0.3], [0.7, 0.4], [0.3, 0.4]]


class FakePPE:
    def __init__(self, names=("hairnet", "no_hairnet", "glove", "no_glove")):
        self.names = list(names)
        self.dets: list[Detection] = []
        self.calls = 0

    def detect(self, frame):
        self.calls += 1
        return list(self.dets)


class FakePose:
    def __init__(self, poses=()):
        self.poses = list(poses)

    def estimate(self, frame):
        return list(self.poses)


def cfg(**kw) -> PPEConfig:
    base = dict(enabled=True, model="does/not/exist.pt", pose_model="does/not/exist-pose.pt", device="cpu", conf=0.35,
                pose_conf=0.4, kp_conf=0.5, imgsz=64, check_interval_s=1.0, confirm_checks=3, cooldown_s=300.0,
                min_person_px=80, hairnet_absence_counts=True)
    base.update(kw)
    return PPEConfig(**base)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.zones = ZoneStore(tmp / "zones.json")
        self.db = Database(tmp / "k.db")
        self.store = ViolationStore(self.db, tmp / "snaps")
        self.frame = np.full((H, W, 3), 120, np.uint8)

    def tearDown(self):
        self.db.close()

    def monitor(self, ppe=None, pose=None, **kw) -> PPEMonitor:
        m = PPEMonitor(cfg(**kw), ZoneResolver(self.zones), self.store, log, ppe=ppe, pose=pose)
        m.start(run_thread=False)
        return m

    def person(self, tid=1, zones=("x",)):
        return Person(conf=0.9, box=BOX, track_id=tid, zones=zones)

    def run_checks(self, m, n, t0=0.0, people=None):
        out = []
        for i in range(n):
            out += m.check("c1", self.frame, t0 + i, people if people is not None else [self.person()])
        return out


class Startup(Base):
    def test_no_model_file_keeps_it_off_and_says_why(self):
        m = self.monitor()
        self.assertFalse(m.enabled)
        self.assertIn("P1", m.disabled_reason)
        self.assertIn("exist.pt", m.status()["disabled_reason"])

    def test_model_without_kitchen_classes_is_refused(self):
        m = self.monitor(ppe=FakePPE(names=("helmet", "vest")))
        self.assertFalse(m.enabled)
        self.assertIn("helmet", m.disabled_reason)

    def test_disabled_by_config(self):
        m = self.monitor(ppe=FakePPE(), enabled=False)
        self.assertFalse(m.enabled)
        self.assertIn("KPPE_PPE_ENABLED", m.disabled_reason)

    def test_without_pose_model_runs_with_a_note(self):
        m = self.monitor(ppe=FakePPE())
        self.assertTrue(m.enabled)
        self.assertFalse(m.status()["pose"])
        self.assertIn("exist-pose.pt", m.pose_note)

    def test_detectable_items_follow_the_model(self):
        m = self.monitor(ppe=FakePPE(names=("Hairnet", "No-Hairnet")), pose=FakePose())
        self.assertEqual(m.status()["detectable_items"], ["hairnet"])


class Hairnet(Base):
    def test_missing_hairnet_confirmed_after_three_checks_with_snapshot(self):
        self.zones.add_zone("c1", "Kitchen floor", FLOOR, requires=["hairnet"])
        m = self.monitor(ppe=FakePPE(), pose=FakePose([make_pose(BOX)]))
        recorded = self.run_checks(m, 2)
        self.assertEqual(recorded, [])
        self.assertEqual(m.status()["live"]["people"][0]["streak"], {"hairnet": 2})
        recorded = self.run_checks(m, 1, t0=2)
        self.assertEqual(len(recorded), 1)
        v = recorded[0]
        self.assertEqual((v.track_id, v.items, v.zone, v.status), (1, ("hairnet",), "Kitchen floor", "open"))
        snap = self.store.snapshot_path(v.id)
        img = cv2.imdecode(np.frombuffer(snap.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(img.shape[:2], (H, W))
        # cooldown: no second violation for the same person straight away
        self.assertEqual(self.run_checks(m, 3, t0=3), [])
        self.assertEqual(m.status()["violations_logged"], 1)

    def test_wearing_a_hairnet_never_alerts(self):
        self.zones.add_zone("c1", "Kitchen floor", FLOOR, requires=["hairnet"])
        pose = make_pose(BOX)
        hb = body_parts(pose).head
        ppe = FakePPE()
        ppe.dets = [Detection("hairnet", 0.8, hb)]
        m = self.monitor(ppe=ppe, pose=FakePose([pose]))
        self.assertEqual(self.run_checks(m, 6), [])
        self.assertEqual(m.status()["live"]["people"][0]["status"], {"hairnet": "worn"})

    def test_absence_can_be_switched_off(self):
        self.zones.add_zone("c1", "Kitchen floor", FLOOR, requires=["hairnet"])
        m = self.monitor(ppe=FakePPE(), pose=FakePose([make_pose(BOX)]), hairnet_absence_counts=False)
        self.assertEqual(self.run_checks(m, 5), [])

    def test_no_pose_needs_explicit_evidence(self):
        self.zones.add_zone("c1", "Kitchen floor", FLOOR, requires=["hairnet"])
        ppe = FakePPE()
        m = self.monitor(ppe=ppe)                     # no pose model
        self.assertEqual(self.run_checks(m, 4), [])   # nothing seen -> unknown, no alert
        ppe.dets = [Detection("no_hairnet", 0.8, (360, 90, 440, 150))]
        self.assertEqual(len(self.run_checks(m, 3, t0=10)), 1)


class GlovesAtTheTable(Base):
    def test_bare_hand_over_the_table_is_a_gloves_violation(self):
        self.zones.add_zone("c1", "Salad prep", TABLE_RIGHT_OF_PERSON, requires=["gloves"])
        pose = make_pose(BOX, left_hand=L, right_hand=R)
        left = body_parts(pose).hands[0]
        ppe = FakePPE()
        ppe.dets = [Detection("no_glove", 0.7, left.box)]
        m = self.monitor(ppe=ppe, pose=FakePose([pose]))
        recorded = self.run_checks(m, 3)
        self.assertEqual([(v.items, v.zone) for v in recorded], [(("gloves",), "Salad prep")])
        live = m.status()["live"]["people"][0]
        self.assertEqual(live["hands"], [{"side": "left", "status": "missing"}, {"side": "right", "status": "unknown"}])
        self.assertEqual(len(live["hand_boxes"]), 2)

    def test_gloves_only_required_when_a_wrist_is_over_the_table(self):
        # the table overlaps the body's hand band but neither real hand is over it
        self.zones.add_zone("c1", "Pass", TABLE_AT_CHEST_LEVEL_AWAY_FROM_HANDS, requires=["gloves"])
        ppe = FakePPE()
        ppe.dets = [Detection("no_glove", 0.9, (430, 430, 470, 470))]
        m = self.monitor(ppe=ppe, pose=FakePose([make_pose(BOX, left_hand=L, right_hand=R)]))
        self.assertEqual(self.run_checks(m, 4), [])
        self.assertEqual(m.status()["live"]["people"][0]["requires"], [])

    def test_hidden_hands_are_not_a_violation(self):
        self.zones.add_zone("c1", "Salad prep", TABLE_RIGHT_OF_PERSON, requires=["gloves"])
        ppe = FakePPE()
        ppe.dets = [Detection("no_glove", 0.9, (430, 430, 470, 470))]
        m = self.monitor(ppe=ppe, pose=FakePose([make_pose(BOX)]))   # pose sees no wrists
        self.assertEqual(self.run_checks(m, 4), [])

    def test_item_the_model_cannot_see_is_unknown(self):
        self.zones.add_zone("c1", "Salad prep", TABLE_RIGHT_OF_PERSON, requires=["gloves", "hairnet"])
        m = self.monitor(ppe=FakePPE(names=("hairnet", "no_hairnet")), pose=FakePose([make_pose(BOX, left_hand=L)]))
        self.run_checks(m, 1)
        self.assertEqual(m.status()["live"]["people"][0]["status"]["gloves"], "unknown")


class BothItemsTogether(Base):
    def test_one_violation_lists_both_items_and_zones(self):
        self.zones.add_zone("c1", "Kitchen floor", FLOOR, requires=["hairnet"])
        self.zones.add_zone("c1", "Salad prep", TABLE_RIGHT_OF_PERSON, requires=["gloves"])
        pose = make_pose(BOX, left_hand=L)
        ppe = FakePPE()
        ppe.dets = [Detection("no_glove", 0.8, body_parts(pose).hands[0].box)]
        m = self.monitor(ppe=ppe, pose=FakePose([pose]))
        recorded = self.run_checks(m, 3)
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0].items, ("hairnet", "gloves"))
        self.assertEqual(recorded[0].zone, "Kitchen floor, Salad prep")


class Scheduling(Base):
    def test_untracked_or_zoneless_people_are_skipped(self):
        ppe = FakePPE()
        m = self.monitor(ppe=ppe, pose=FakePose())
        m.check("c1", self.frame, 0.0, [Person(conf=0.9, box=BOX, track_id=None, zones=("a",)), self.person(zones=())])
        self.assertEqual(ppe.calls, 1)   # warm-up only: no models run when nobody needs checking
        self.assertEqual(m.status()["live"]["people"], [])
        self.assertEqual(m.status()["checks_run"], 1)

    def test_observe_runs_checks_on_the_worker_thread_at_the_interval(self):
        self.zones.add_zone("c1", "Kitchen floor", FLOOR, requires=["hairnet"])
        m = PPEMonitor(cfg(check_interval_s=1.0), ZoneResolver(self.zones), self.store, log,
                       ppe=FakePPE(), pose=FakePose([make_pose(BOX)]))
        m.start()
        try:
            for ts in (0.0, 0.3, 0.6):                 # only the first is due
                m.observe("c1", self.frame, ts, [self.person()])
                time.sleep(0.15)
            deadline = time.monotonic() + 3
            while m.status()["checks_run"] < 1 and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(m.status()["checks_run"], 1)
            for ts in (1.0, 2.0):
                m.observe("c1", self.frame, ts, [self.person()])
                time.sleep(0.2)
            deadline = time.monotonic() + 3
            while m.status()["violations_logged"] < 1 and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(m.status()["checks_run"], 3)
            self.assertEqual(m.status()["violations_logged"], 1)
        finally:
            m.stop()


if __name__ == "__main__":
    unittest.main()
