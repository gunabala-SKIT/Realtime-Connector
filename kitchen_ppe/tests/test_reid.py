"""Recognising people who come back (plan §2.1c): the shirt signature, the matching rule in the wash
timer, keeping the tick across visits, and the monitor feeding it from pose."""
import logging
import unittest

import cv2
import numpy as np

from kitchen_ppe.backend.detection.detector import Person
from kitchen_ppe.backend.ppe.appearance import distance, shirt_signature
from kitchen_ppe.backend.ppe.regions import Pose
from kitchen_ppe.backend.ppe.wash import MUST_WASH, NOT_WASHED, WASHED, WashTracker

from .test_ppe_monitor import Base, FakePPE, FakePose
from .test_wash import SINK
from .test_entry import ENTRY, at

log = logging.getLogger("test")
log.addHandler(logging.NullHandler())

PURPLE, BROWN, BLUE = (150, 80, 140), (60, 90, 140), (200, 120, 40)   # BGR shirt colours


def kps(x=400.0, top=200.0, width=120.0, hips=True):
    """17 COCO keypoints: shoulders at `top`, hips 200 px lower (or hidden)."""
    k = [(x, top - 60, 0.9)] * 5 + [(x + width / 2, top, 0.9), (x - width / 2, top, 0.9)] + [(x, top + 100, 0.2)] * 4
    k += [(x + width / 2 - 10, top + 200, 0.9 if hips else 0.1), (x - width / 2 + 10, top + 200, 0.9 if hips else 0.1)]
    return k + [(x, top + 350, 0.2)] * 4


def frame_with_shirt(color, x=400, top=200, noise=0):
    img = np.full((800, 800, 3), (200, 200, 190), np.uint8)              # pale wall
    cv2.rectangle(img, (x - 70, top - 10), (x + 70, top + 230), color, -1)  # the shirt
    if noise:
        rng = np.random.default_rng(noise)
        img = np.clip(img.astype(int) + rng.integers(-12, 13, img.shape), 0, 255).astype(np.uint8)
    return img


def look_of(color, noise=0):
    hsv = cv2.cvtColor(frame_with_shirt(color, noise=noise), cv2.COLOR_BGR2HSV)
    return shirt_signature(hsv, kps())


class Signature(unittest.TestCase):
    def test_same_shirt_close_different_shirt_far(self):
        a1, a2, b = look_of(PURPLE, 1), look_of(PURPLE, 2), look_of(BROWN, 3)
        self.assertLess(distance(a1, a2), 0.3)
        self.assertGreater(distance(a1, b), 0.8)
        self.assertAlmostEqual(float(a1.sum()), 1.0, places=4)

    def test_no_look_when_hidden_or_too_small_or_overlapped(self):
        hsv = cv2.cvtColor(frame_with_shirt(PURPLE), cv2.COLOR_BGR2HSV)
        k = kps()
        k[5] = (k[5][0], k[5][1], 0.1)                                        # a shoulder not found
        self.assertIsNone(shirt_signature(hsv, k))
        self.assertIsNone(shirt_signature(hsv, kps(width=10)))                # too far away
        box = (330, 140, 470, 700)
        self.assertIsNone(shirt_signature(hsv, kps(), box, [(350, 140, 500, 700)]))   # someone in front
        self.assertIsNotNone(shirt_signature(hsv, kps(), box, [(600, 140, 750, 700)]))
        self.assertIsNotNone(shirt_signature(hsv, kps(hips=False)))           # close up: hips hidden


def visit(t: WashTracker, tid, t0, n, color, washing=False, seed=0):
    for i in range(n):
        t.update(tid, t0 + i, hands_in_sink=2 if washing else 0, hands_seen=2, in_view={tid},
                 look=look_of(color, seed + i + 1))


class ComingBack(unittest.TestCase):
    def test_washed_person_who_comes_back_keeps_label_and_tick(self):
        t = WashTracker(min_s=10, entry_s=60, valid_s=3600)
        visit(t, 3, 0, 12, PURPLE, washing=True)                 # P1 washes 11 s, then leaves
        self.assertEqual((t.get(3).label, t.state(t.get(3))), ("P1", WASHED))
        self.assertEqual(t.enter(9, 100, "Entrance"), "new")      # back under a new number
        visit(t, 9, 101, 3, PURPLE, seed=50)
        r = t.get(9)
        self.assertIsNone(t.get(3))
        self.assertEqual((r.label, r.was, t.state(r), r.washed_at, r.returned_at), ("P1", [3], WASHED, 10, 103))
        self.assertEqual(t.due(200, {9}), [])                    # no hand-wash alert
        people = t.snapshot(in_view={9})
        self.assertEqual([(p["person"], p["track_id"], p["state"]) for p in people], [("P1", 9, WASHED)])

    def test_someone_else_is_a_new_person_and_must_wash(self):
        t = WashTracker(min_s=10, entry_s=60)
        visit(t, 3, 0, 12, PURPLE, washing=True)
        t.enter(9, 100, "Entrance")
        visit(t, 9, 101, 3, BROWN, seed=50)
        r = t.get(9)
        self.assertEqual((r.label, r.was, t.state(r)), ("P2", [], MUST_WASH))
        self.assertEqual(t.get(3).label, "P1")
        self.assertEqual([d["person"] for d in t.due(161, {9})], ["P2"])

    def test_two_people_alike_who_left_means_no_guess(self):
        t = WashTracker(min_s=10)
        visit(t, 1, 0, 5, PURPLE, washing=False, seed=10)
        visit(t, 2, 0, 12, PURPLE, washing=True, seed=20)        # same colours: same uniform
        visit(t, 7, 50, 3, PURPLE, seed=30)
        self.assertIsNone(t.get(7).label)                         # not sure: waiting for more looks
        visit(t, 7, 53, 18, PURPLE, seed=40)                      # still alike 20 s after appearing
        r = t.get(7)
        self.assertEqual((r.label, r.was, t.state(r)), ("P3", [], NOT_WASHED))

    def test_not_matched_to_someone_still_in_view_or_too_long_ago(self):
        t = WashTracker(min_s=10, reid_window_s=600)
        visit(t, 1, 0, 12, PURPLE, washing=True)
        for i in range(3):                                         # #1 still there while #5 appears
            t.update(1, 20 + i, 0, 2, in_view={1, 5}, look=look_of(PURPLE, 60 + i))
            t.update(5, 20 + i, 0, 2, in_view={1, 5}, look=look_of(PURPLE, 70 + i))
        self.assertEqual(t.get(5).was, [])
        visit(t, 8, 1000, 3, PURPLE, seed=80)                      # #1 last seen 978 s before
        self.assertEqual(t.get(8).was, [])

    def test_a_tick_that_ran_out_must_be_earned_again(self):
        t = WashTracker(min_s=10, entry_s=60, valid_s=600)
        visit(t, 3, 0, 12, PURPLE, washing=True)
        t.enter(9, 1000, "Entrance")                               # 16 min later: tick is 10 min
        visit(t, 9, 1001, 3, PURPLE, seed=50)
        r = t.get(9)
        self.assertEqual((r.label, t.state(r), r.prev_washed_at), ("P1", MUST_WASH, 10))

    def test_no_label_for_a_moment_and_none_given_twice(self):
        t = WashTracker(min_s=10, brief_s=2)
        visit(t, 1, 0, 1, PURPLE)
        self.assertIsNone(t.get(1).label)                         # not compared yet: no label
        visit(t, 2, 0, 12, BROWN, washing=True)
        visit(t, 4, 50, 3, BROWN, seed=40)                        # back: still P1, no new label used
        visit(t, 6, 90, 3, BLUE, seed=90)
        self.assertEqual((t.get(4).label, t.get(6).label), ("P1", "P2"))

    def test_off_when_reid_is_off(self):
        t = WashTracker(min_s=10, reid=False)
        visit(t, 3, 0, 12, PURPLE, washing=True)
        visit(t, 9, 100, 3, PURPLE, seed=50)
        self.assertEqual((t.get(9).was, t.get(9).label, t.get(3).label), ([], "P2", "P1"))


class MonitorRecognises(Base):
    def test_washed_comes_back_over_the_entry_line_no_violation(self):
        self.zones.add_zone("c1", "Basin", SINK, kind="sink")
        self.zones.add_zone("c1", "Entrance", ENTRY, kind="entry")
        frame = frame_with_shirt(PURPLE)
        pose = FakePose([Pose(box=(330.0, 140.0, 470.0, 700.0), keypoints=kps())])
        m = self.monitor(ppe=FakePPE(), pose=pose, entry_wash_s=60)
        # First visit: wash with both hands in the basin (the wash timer's own pose), as P1.
        from .posekit import make_pose
        from .test_ppe_monitor import BOX, L, R
        washing_pose = make_pose(BOX, left_hand=L, right_hand=R)
        washing_pose = Pose(box=washing_pose.box, keypoints=list(washing_pose.keypoints[:5]) + kps(x=400)[5:7]
                            + list(washing_pose.keypoints[7:11]) + kps(x=400)[11:13] + list(washing_pose.keypoints[13:]))
        pose.poses = [washing_pose]
        for ts in range(0, 13):
            m.check("c1", frame, float(ts), [Person(conf=0.9, box=BOX, track_id=3, zones=())])
        first = m.wash_status()["people"][0]
        self.assertEqual((first["person"], first["state"]), ("P1", WASHED))
        # Gone, then back in over the line under a new number.
        pose.poses = [Pose(box=(330.0, 140.0, 470.0, 700.0), keypoints=kps())]
        for i, x in enumerate((0.1, 0.2, 0.4, 0.5)):
            m.observe("c1", frame, 100 + i * 0.3, [at(x, tid=11)])
        for ts in (102, 103, 104, 105):
            m.check("c1", frame, float(ts), [Person(conf=0.9, box=(330.0, 140.0, 470.0, 700.0), track_id=11, zones=())])
        back = m.wash_status()["people"][0]
        self.assertEqual((back["person"], back["track_id"], back["state"], back["was"]), ("P1", 11, WASHED, [3]))
        self.assertEqual(m.check("c1", frame, 170.0, [Person(conf=0.9, box=(330.0, 140.0, 470.0, 700.0), track_id=11, zones=())]), [])


if __name__ == "__main__":
    unittest.main()
