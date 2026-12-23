"""Hand-wash timer (plan H1): the timer itself, wash-basin zones, the monitor feeding it, and the API."""
import json
import logging
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from kitchen_ppe.backend.api.routes import create_app
from kitchen_ppe.backend.cameras.runner import CameraRunner
from kitchen_ppe.backend.ppe.wash import NOT_WASHED, TOO_SHORT, WASHED, WASHING, WashTracker
from kitchen_ppe.backend.zones.resolver import ZoneResolver
from kitchen_ppe.backend.zones.store import ZoneError, ZoneStore

from .posekit import make_pose
from .test_api import cam_cfg
from kitchen_ppe.backend.ppe.compliance import Detection
from kitchen_ppe.backend.ppe.regions import body_parts

from .test_ppe_monitor import BOX, FLOOR, L, R, Base, FakePose, FakePPE

log = logging.getLogger("test")
log.addHandler(logging.NullHandler())
SINK = [[0.4, 0.5], [0.6, 0.5], [0.6, 0.62], [0.4, 0.62]]            # both hands of the test pose
SINK_LEFT_ONLY = [[0.52, 0.5], [0.7, 0.5], [0.7, 0.62], [0.52, 0.62]]  # only the left hand


def feed(t: WashTracker, times, inside=2, seen=2, tid=1):
    for ts in times:
        t.update(tid, ts, hands_in_sink=inside, hands_seen=seen)


class Timer(unittest.TestCase):
    def test_ticked_after_ten_seconds(self):
        t = WashTracker(min_s=10, gap_s=2.5)
        feed(t, range(10))                      # 0..9 s: 9 s of washing
        self.assertEqual(t.state(t.get(1)), WASHING)
        feed(t, [10])
        r = t.get(1)
        self.assertEqual(t.state(r), WASHED)
        self.assertEqual((r.washed_at, r.washed_s), (10, 10))

    def test_a_short_gap_does_not_reset(self):
        t = WashTracker(min_s=10, gap_s=2.5)
        feed(t, [0, 1, 2, 3, 5, 6, 7, 8, 9, 10])     # check at 4 s missed (hand reached for soap)
        self.assertEqual(t.state(t.get(1)), WASHED)

    def test_a_long_gap_starts_again_and_a_short_wash_is_too_short(self):
        t = WashTracker(min_s=10, gap_s=2.5)
        feed(t, range(0, 7))                     # 6 s
        feed(t, [20], inside=0)                  # walked off
        r = t.get(1)
        self.assertEqual((t.state(r), r.best_s), (TOO_SHORT, 6))
        feed(t, range(30, 36))                   # another 5 s: still the longest is 6 s, not 11
        feed(t, [50], inside=0)
        self.assertEqual((t.state(t.get(1)), t.get(1).best_s), (TOO_SHORT, 6))

    def test_hands_out_of_the_basin_do_not_count(self):
        t = WashTracker(min_s=10)
        feed(t, range(0, 20), inside=0)
        self.assertEqual(t.state(t.get(1)), NOT_WASHED)

    def test_default_rule_every_visible_hand_in_the_basin(self):
        t = WashTracker(min_s=10)
        feed(t, range(0, 20), inside=1, seen=2)      # one hand elsewhere (holding a phone)
        self.assertEqual(t.state(t.get(1)), NOT_WASHED)
        feed(t, range(0, 20), inside=1, seen=1, tid=2)   # side view: the far hand is hidden
        self.assertEqual(t.state(t.get(2)), WASHED)
        feed(t, range(0, 20), inside=0, seen=0, tid=3)   # no hand visible at all
        self.assertEqual(t.state(t.get(3)), NOT_WASHED)

    def test_strict_and_loose_rules(self):
        both = WashTracker(min_s=10, hands="2")
        feed(both, range(0, 20), inside=1, seen=1)
        self.assertEqual(both.state(both.get(1)), NOT_WASHED)
        one = WashTracker(min_s=10, hands="1")
        feed(one, range(0, 20), inside=1, seen=2)
        self.assertEqual(one.state(one.get(1)), WASHED)
        self.assertEqual(WashTracker(hands="three").hands, "visible")   # unknown -> the default

    def test_wash_length_keeps_growing_but_a_later_wash_does_not_change_it(self):
        t = WashTracker(min_s=10)
        feed(t, range(0, 16))
        self.assertEqual(t.get(1).washed_s, 15)
        feed(t, range(40, 60))
        r = t.get(1)
        self.assertEqual((r.washed_at, r.washed_s), (10, 15))

    def test_people_are_separate_and_old_records_go(self):
        t = WashTracker(min_s=10, keep_s=100)
        feed(t, range(0, 11), tid=1)
        feed(t, range(0, 11), inside=0, tid=2)
        snap = {s["track_id"]: s for s in t.snapshot(in_view={2})}
        self.assertEqual((snap[1]["state"], snap[1]["in_view"]), (WASHED, False))
        self.assertEqual((snap[2]["state"], snap[2]["in_view"]), (NOT_WASHED, True))
        t.prune(200)
        self.assertEqual(t.snapshot(), [])


MID = (0.6, 0.3, 0.8, 0.9)      # a person standing at the basin (0-1 fractions of the frame)


def feed_at(t: WashTracker, times, tid, box=MID, inside=2, seen=2, in_view=None):
    for ts in times:
        t.update(tid, ts, hands_in_sink=inside, hands_seen=seen, box=box,
                 in_view={tid} if in_view is None else in_view)


class CarryOver(unittest.TestCase):
    def test_a_new_number_in_the_same_spot_carries_on_the_wash(self):
        t = WashTracker(min_s=10, gap_s=2.5, handover_s=3)
        feed_at(t, range(0, 6), tid=1)                 # 5 s, then the tracker loses #1
        feed_at(t, [7, 8, 9], tid=2, box=(0.62, 0.32, 0.82, 0.9))
        self.assertIsNone(t.get(1))
        r = t.get(2)
        self.assertEqual((t.state(r), r.session_s, r.was, r.first_seen), (WASHING, 9, [1], 0))
        feed_at(t, [10], tid=2)
        self.assertEqual(t.state(t.get(2)), WASHED)
        self.assertEqual([(s["track_id"], s["was"]) for s in t.snapshot()], [(2, [1])])

    def test_a_tick_carries_over_too(self):
        t = WashTracker(min_s=10, handover_s=3)
        feed_at(t, range(0, 12), tid=1)
        feed_at(t, range(13, 20), tid=5, inside=0)      # new number away from the basin, same spot
        self.assertEqual((t.state(t.get(5)), t.get(5).washed_at), (WASHED, 10))

    def test_not_from_someone_still_in_view(self):
        t = WashTracker(min_s=10, handover_s=3)
        feed_at(t, range(0, 6), tid=1)
        feed_at(t, [7], tid=2, in_view={1, 2})          # #1 is still there, just not updated yet
        self.assertEqual((t.get(2).was, t.get(1).best_s), ([], 5))

    def test_not_from_far_away_or_too_long_ago(self):
        t = WashTracker(min_s=10, handover_s=3)
        feed_at(t, range(0, 6), tid=1)
        feed_at(t, [7], tid=2, box=(0.0 + 0.1, 0.3, 0.3, 0.9), inside=0)   # the other side of the room
        feed_at(t, [9.5], tid=3, inside=0)              # same spot, but 4.5 s after #1 was last seen
        self.assertEqual((t.get(2).was, t.get(3).was, t.get(1).best_s), ([], [], 5))

    def test_not_from_someone_who_walked_out_at_the_edge(self):
        t = WashTracker(min_s=10, handover_s=3)
        edge = (0.0, 0.2, 0.15, 1.0)
        feed_at(t, range(0, 12), tid=1)
        feed_at(t, [13], tid=1, box=edge, inside=0)     # walked out through the door on the left
        feed_at(t, [14], tid=2, box=edge, inside=0)     # someone else walks in there
        self.assertEqual((t.state(t.get(2)), t.get(2).was), (NOT_WASHED, []))

    def test_nothing_to_carry_over_without_wash_time(self):
        t = WashTracker(min_s=10, handover_s=3)
        feed_at(t, range(0, 6), tid=1, inside=0)
        feed_at(t, [7], tid=2, inside=0)
        self.assertEqual((t.get(2).was, t.get(1) is not None), ([], True))

    def test_off_when_handover_is_zero(self):
        t = WashTracker(min_s=10, handover_s=0)
        feed_at(t, range(0, 6), tid=1)
        feed_at(t, [7], tid=2)
        self.assertEqual(t.get(2).was, [])


class BriefTracks(unittest.TestCase):
    def test_a_number_seen_only_for_a_moment_is_not_listed(self):
        t = WashTracker(min_s=10, brief_s=2)
        feed_at(t, [0, 1], tid=1, inside=0)             # walked past: seen 1 s
        feed_at(t, [0, 1, 2, 3], tid=2, inside=0)        # stayed 3 s
        feed_at(t, [0, 1], tid=3)                        # 1 s, but washing
        self.assertEqual(sorted(s["track_id"] for s in t.snapshot()), [2, 3])
        self.assertIsNotNone(t.get(1))                   # still kept, just not listed

    def test_off_when_brief_is_zero(self):
        t = WashTracker(min_s=10, brief_s=0)
        feed_at(t, [0], tid=1, inside=0)
        self.assertEqual([s["track_id"] for s in t.snapshot()], [1])


class SinkZones(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "zones.json"
        self.store = ZoneStore(self.path)

    def test_sink_zone_saved_and_kept_out_of_placements(self):
        self.store.add_zone("c1", "Floor", FLOOR, requires=["hairnet"])
        self.store.add_zone("c1", "Basin", SINK, kind="sink")
        r = ZoneResolver(ZoneStore(self.path))   # reload from the file
        pl = r.placement("c1", BOX, 800, 800, hand_points=[(450, 450)])
        self.assertEqual(pl.zones, ("Floor",))
        self.assertEqual(r.sinks("c1"), [SINK])
        self.assertIn(("Basin", SINK, []), r.zones_for_drawing("c1"))          # the name already says it
        self.store.add_zone("c1", "Tap", SINK, kind="sink")
        self.assertIn(("Tap", SINK, ["wash basin"]), ZoneResolver(self.store).zones_for_drawing("c1"))

    def test_bad_kinds_refused(self):
        with self.assertRaises(ZoneError):
            self.store.add_zone("c1", "Basin", SINK, kind="pool")
        with self.assertRaises(ZoneError):
            self.store.add_zone("c1", "Basin", SINK, requires=["gloves"], kind="sink")
        z = self.store.add_zone("c1", "Table", SINK, requires=["gloves"])
        with self.assertRaises(ZoneError):
            self.store.update_zone(z.id, kind="sink")      # still requires gloves
        self.assertEqual(self.store.update_zone(z.id, requires=[], kind="sink").kind, "sink")

    def test_old_zone_files_load_as_ppe_zones(self):
        self.path.write_text(json.dumps({"zones": [{"id": 1, "camera_id": "c1", "name": "Old", "points": FLOOR,
                                                    "requires": ["hairnet"], "created_at": 1.0}], "next_id": 2}))
        self.assertEqual(ZoneStore(self.path).list_zones()[0].kind, "ppe")


class MonitorFeedsTheTimer(Base):
    def both_hands(self):
        return FakePose([make_pose(BOX, left_hand=L, right_hand=R)])

    def test_person_washing_at_the_basin_is_ticked(self):
        self.zones.add_zone("c1", "Basin", SINK, kind="sink")
        m = self.monitor(ppe=FakePPE(), pose=self.both_hands())
        self.run_checks(m, 11, people=[self.person(zones=())])   # not in any PPE zone: still timed
        w = m.status()["wash"]
        self.assertTrue(w["enabled"])
        self.assertEqual([(p["track_id"], p["state"], p["in_view"], p["hands_in_sink"]) for p in w["people"]],
                         [(1, WASHED, True, 2)])
        self.assertEqual(m.violations_logged, 0)   # H1 only ticks; the alert comes in H3

    def test_one_hand_in_the_basin_and_one_outside_is_not_a_wash(self):
        self.zones.add_zone("c1", "Basin", SINK_LEFT_ONLY, kind="sink")
        m = self.monitor(ppe=FakePPE(), pose=self.both_hands())
        self.run_checks(m, 15, people=[self.person(zones=())])
        p = m.wash_status()["people"][0]
        self.assertEqual((p["state"], p["hands_in_sink"], p["hands_seen"]), (NOT_WASHED, 1, 2))

    def test_hidden_hands_are_not_a_wash(self):
        self.zones.add_zone("c1", "Basin", SINK, kind="sink")
        m = self.monitor(ppe=FakePPE(), pose=FakePose([make_pose(BOX)]))
        self.run_checks(m, 15, people=[self.person(zones=())])
        p = m.wash_status()["people"][0]
        self.assertEqual((p["state"], p["hands_seen"]), (NOT_WASHED, 0))

    def test_only_the_near_hand_visible_is_a_wash(self):
        self.zones.add_zone("c1", "Basin", SINK, kind="sink")
        m = self.monitor(ppe=FakePPE(), pose=FakePose([make_pose(BOX, left_hand=L)]))
        self.run_checks(m, 11, people=[self.person(zones=())])
        p = m.wash_status()["people"][0]
        self.assertEqual((p["state"], p["hands_in_sink"], p["hands_seen"]), (WASHED, 1, 1))

    def test_gloves_not_checked_at_the_basin_and_their_count_starts_again(self):
        self.zones.add_zone("c1", "Kitchen", [[0, 0], [1, 0], [1, 1], [0, 1]], requires=["gloves"])
        self.zones.add_zone("c1", "Basin", SINK, kind="sink")
        washing = make_pose(BOX, left_hand=L, right_hand=R)
        away = make_pose(BOX, left_hand=((420.0, 330.0), (440.0, 560.0)), right_hand=((380.0, 330.0), (360.0, 560.0)))
        ppe, pose = FakePPE(), FakePose([washing])
        m = self.monitor(ppe=ppe, pose=pose)

        def phase(p, n, t0):
            pose.poses = [p]
            ppe.dets = [Detection("no_glove", 0.8, h.box) for h in body_parts(p).hands]
            return self.run_checks(m, n, t0=t0, people=[self.person(zones=("Kitchen",))])

        self.assertEqual(phase(washing, 5, 0), [])                       # bare hands in the basin: fine
        self.assertNotIn("gloves", m.status()["live"]["people"][0]["requires"])
        self.assertEqual(phase(away, 2, 10), [])                         # 2 of 3 failed checks
        self.assertEqual(phase(washing, 1, 20), [])                      # back at the basin: count reset
        self.assertEqual(phase(away, 2, 30), [])                         # 2 of 3 again, not 3
        self.assertEqual([list(v.items) for v in phase(away, 1, 40)], [["gloves"]])

    def test_a_new_number_at_the_basin_keeps_the_wash(self):
        self.zones.add_zone("c1", "Basin", SINK, kind="sink")
        m = self.monitor(ppe=FakePPE(), pose=self.both_hands())
        self.run_checks(m, 6, people=[self.person(tid=1, zones=())])          # 0..5 s as #1
        self.run_checks(m, 6, t0=6.0, people=[self.person(tid=2, zones=())])  # tracker renumbers: #2
        people = m.wash_status()["people"]
        self.assertEqual([(p["track_id"], p["state"], p["was"]) for p in people], [(2, WASHED, [1])])

    def test_off_without_a_basin_zone_or_without_pose(self):
        m = self.monitor(ppe=FakePPE(), pose=self.both_hands())
        self.run_checks(m, 3)
        self.assertIn("no wash basin zone", m.wash_status()["reason"])
        self.zones.add_zone("c1", "Basin", SINK, kind="sink")
        self.assertTrue(m.wash_status()["enabled"])          # picked up without a restart
        nopose = self.monitor(ppe=FakePPE())
        nopose.check("c1", self.frame, 0.0, [self.person()])
        self.assertIn("pose model", nopose.wash_status()["reason"])


class Api(unittest.TestCase):
    def test_sink_zone_and_wash_route(self):
        from .make_test_clip import make_clip
        from .test_ppe_monitor import cfg as ppe_cfg
        from kitchen_ppe.backend.detection.detector import PersonTracker
        from kitchen_ppe.backend.ppe.monitor import PPEMonitor
        from .test_multicam import DetectionConfig
        tmp = Path(tempfile.mkdtemp())
        make_clip(str(tmp / "clip.mp4"), fps=10, duration_s=1.0)
        zones = ZoneStore(tmp / "z.json")
        mon = PPEMonitor(ppe_cfg(), ZoneResolver(zones), None, log)
        det = DetectionConfig(enabled=False, model="yolo11n.pt", device="", conf=0.4, iou=0.5, imgsz=320, half=False,
                              detect_interval_s=0.3, tracker="botsort.yaml", stream_max_width=960, jpeg_quality=80)
        app = create_app(CameraRunner(cam_cfg(str(tmp / "clip.mp4")), log), tracker=PersonTracker(det, log),
                         zone_store=zones, monitor=mon, start_camera=False)
        with TestClient(app) as client:
            r = client.post("/api/zones", json={"camera_id": "c1", "name": "Basin", "points": SINK, "kind": "sink"})
            self.assertEqual((r.status_code, r.json()["kind"], r.json()["requires"]), (200, "sink", []))
            bad = client.post("/api/zones", json={"camera_id": "c1", "name": "B2", "points": SINK, "kind": "sink",
                                                  "requires": ["gloves"]})
            self.assertEqual(bad.status_code, 400)
            w = client.get("/api/wash").json()
            self.assertEqual((w["enabled"], w["min_s"]), (False, 10.0))   # the PPE model file doesn't exist here
            self.assertEqual(client.get("/api/wash?camera=nope").status_code, 404)


if __name__ == "__main__":
    unittest.main()
