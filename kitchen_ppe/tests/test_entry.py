"""Entry line (plan §2.1b): the crossing geometry, entry-line zones, the wash deadline in the timer,
the monitor raising a hand_wash violation, and the API."""
import logging
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from kitchen_ppe.backend.api.routes import create_app
from kitchen_ppe.backend.cameras.runner import CameraRunner
from kitchen_ppe.backend.detection.detector import Person
from kitchen_ppe.backend.ppe.entry import EntryWatcher, passes_through, signed_distance
from kitchen_ppe.backend.ppe.wash import MUST_WASH, NO_WASH, NOT_WASHED, WASHED, WashTracker
from kitchen_ppe.backend.zones.resolver import ZoneResolver
from kitchen_ppe.backend.zones.store import ZoneError, ZoneStore

from .posekit import make_pose
from .test_api import cam_cfg
from .test_ppe_monitor import BOX, L, R, Base, FakePPE, FakePose
from .test_wash import SINK

log = logging.getLogger("test")
log.addHandler(logging.NullHandler())
# A doorway on the left: the line runs up the picture at x = 0.3, so the way in (right of
# first -> second point) is to the right.
ENTRY = [[0.3, 1.0], [0.3, 0.5]]
LINE = [("Entrance", ENTRY)]


def walk(w: EntryWatcher, xs, tid=1, t0=0.0, y=0.875):
    events = []
    for i, x in enumerate(xs):
        events += w.update(LINE, [(tid, (x, y))], t0 + i * 0.3)
    return events


class Geometry(unittest.TestCase):
    def test_way_in_is_right_of_first_to_second(self):
        a, b = ENTRY
        self.assertGreater(signed_distance(a, b, (0.5, 0.8)), 0)     # right of the doorway: inside
        self.assertLess(signed_distance(a, b, (0.1, 0.8)), 0)
        self.assertTrue(passes_through(a, b, (0.1, 0.8), (0.5, 0.8)))
        self.assertFalse(passes_through(a, b, (0.1, 0.3), (0.5, 0.3)))   # above the line's end


class Watcher(unittest.TestCase):
    def test_walking_in_and_out(self):
        w = EntryWatcher()
        self.assertEqual(walk(w, [0.1, 0.2, 0.35, 0.5]), [(1, "in", "Entrance")])
        self.assertEqual(walk(w, [0.4, 0.2], t0=5), [(1, "out", "Entrance")])

    def test_standing_on_the_line_does_not_flicker(self):
        w = EntryWatcher()
        self.assertEqual(walk(w, [0.1, 0.295, 0.305, 0.295, 0.305, 0.299]), [])

    def test_first_seen_inside_is_not_an_entry(self):
        self.assertEqual(walk(EntryWatcher(), [0.5, 0.6, 0.7]), [])

    def test_walking_round_the_end_of_the_line_is_not_an_entry(self):
        self.assertEqual(walk(EntryWatcher(), [0.1, 0.5], y=0.3), [])

    def test_people_are_separate(self):
        w = EntryWatcher()
        w.update(LINE, [(1, (0.1, 0.9)), (2, (0.6, 0.9))], 0)
        self.assertEqual(w.update(LINE, [(1, (0.5, 0.9)), (2, (0.6, 0.9))], 0.3), [(1, "in", "Entrance")])


class EntryZones(unittest.TestCase):
    def setUp(self):
        self.store = ZoneStore(Path(tempfile.mkdtemp()) / "z.json")

    def test_saved_as_a_two_point_line_and_kept_out_of_placements(self):
        z = self.store.add_zone("c1", "Door", ENTRY, kind="entry")
        self.assertEqual((z.kind, z.points), ("entry", ENTRY))
        r = ZoneResolver(self.store)
        self.assertEqual(r.entry_lines("c1"), [("Door", ENTRY)])
        self.assertEqual(list(r.placement("c1", BOX, 800, 800).zones), [])
        self.store.add_zone("c1", "Back way", [[0.9, 0.5], [0.9, 1.0]], kind="entry")
        self.assertEqual({n: w for n, _, w in r.zones_for_drawing("c1")}, {"Door": [], "Back way": ["entry line"]})

    def test_wrong_shapes_refused(self):
        for pts, kind in ((ENTRY + [[0.5, 0.5]], "entry"), ([[0.3, 0.5], [0.3, 0.5]], "entry"), (ENTRY, "sink"), (ENTRY, "ppe")):
            with self.assertRaises(ZoneError):
                self.store.add_zone("c1", f"Z {kind} {len(pts)}", pts, kind=kind)
        with self.assertRaises(ZoneError):
            self.store.add_zone("c1", "Door", ENTRY, requires=["hairnet"], kind="entry")
        z = self.store.add_zone("c1", "Door", ENTRY, kind="entry")
        with self.assertRaises(ZoneError):
            self.store.update_zone(z.id, kind="sink")                 # a line can't become an area
        self.assertEqual(self.store.update_zone(z.id, points=[ENTRY[1], ENTRY[0]]).points, [ENTRY[1], ENTRY[0]])


def washes(t: WashTracker, tid, times):
    for ts in times:
        t.update(tid, ts, hands_in_sink=2, hands_seen=2, in_view={tid})


def stands(t: WashTracker, tid, times):
    for ts in times:
        t.update(tid, ts, hands_in_sink=0, hands_seen=2, in_view={tid})


class Deadline(unittest.TestCase):
    def test_wash_after_coming_in_ticks_and_nothing_is_due(self):
        t = WashTracker(min_s=10, entry_s=60)
        self.assertTrue(t.enter(1, 0, "Entrance"))
        stands(t, 1, [1, 5])
        self.assertEqual(t.state(t.get(1)), MUST_WASH)
        washes(t, 1, range(10, 21))
        self.assertEqual(t.state(t.get(1)), WASHED)
        self.assertEqual(t.due(100, {1}), [])

    def test_no_wash_in_time_is_due_once(self):
        t = WashTracker(min_s=10, entry_s=60)
        t.enter(1, 0, "Entrance", frame="frame", box=(1, 2, 3, 4))
        washes(t, 1, range(10, 16))                     # 5 s: too short
        stands(t, 1, [30])
        self.assertEqual(t.due(59, {1}), [])
        due = t.due(61, {1})
        self.assertEqual([(d["track_id"], d["line"], d["best_s"], d["frame"], d["box"]) for d in due],
                         [(1, "Entrance", 5, "frame", (1, 2, 3, 4))])
        self.assertEqual(t.due(70, {1}), [])            # once per visit
        self.assertEqual(t.state(t.get(1), 70), NO_WASH)
        washes(t, 1, range(80, 91))                     # washing late still ticks them
        self.assertEqual(t.state(t.get(1)), WASHED)

    def test_a_tick_still_valid_counts_when_coming_back_in(self):
        t = WashTracker(min_s=10, entry_s=60, valid_s=3600)
        washes(t, 1, range(0, 11))
        self.assertEqual(t.enter(1, 100, "Entrance"), "washed")
        self.assertEqual((t.state(t.get(1), 101), t.due(200, {1})), (WASHED, []))

    def test_an_old_tick_does_not_count_for_a_new_visit(self):
        t = WashTracker(min_s=10, entry_s=60, valid_s=3600)
        washes(t, 1, range(0, 11))
        self.assertEqual(t.enter(1, 4000, "Entrance"), "new")         # 66 min later
        r = t.get(1)
        self.assertEqual((t.state(r, 4001), r.prev_washed_at), (MUST_WASH, 10))

    def test_valid_s_zero_means_wash_on_every_entry(self):
        t = WashTracker(min_s=10, entry_s=60, valid_s=0)
        washes(t, 1, range(0, 11))
        self.assertEqual(t.enter(1, 100, "Entrance"), "new")
        self.assertEqual(t.state(t.get(1), 101), MUST_WASH)

    def test_walking_back_out_means_no_alert_and_quick_return_is_the_same_visit(self):
        t = WashTracker(min_s=10, entry_s=60)
        t.enter(1, 0, "Entrance")
        t.exit(1, 20)
        self.assertEqual((t.due(100, {1}), t.state(t.get(1), 100)), ([], NOT_WASHED))
        t2 = WashTracker(min_s=10, entry_s=60)
        t2.enter(2, 0, "Entrance")
        washes(t2, 2, range(5, 16))
        t2.exit(2, 30)
        self.assertEqual(t2.enter(2, 35, "Entrance"), "same")   # back in 5 s later: same visit
        self.assertEqual(t2.state(t2.get(2)), WASHED)

    def test_renumbered_and_washed_under_the_new_number_is_not_an_alert(self):
        t = WashTracker(min_s=10, entry_s=60)
        t.enter(1, 0, "Entrance")
        stands(t, 1, [1])
        washes(t, 7, range(20, 31))                     # #7 first seen after #1 came in
        self.assertEqual(t.due(61, {7}), [])
        r = t.get(1)
        self.assertEqual((t.state(r), r.washed_by), (WASHED, 7))

    def test_a_pending_entry_carries_over_to_a_new_number(self):
        t = WashTracker(min_s=10, entry_s=60, handover_s=3)
        t.enter(1, 0, "Entrance")
        t.update(1, 1, 0, 2, box=(0.5, 0.3, 0.7, 0.9), in_view={1})
        t.update(2, 2.5, 0, 2, box=(0.5, 0.3, 0.7, 0.9), in_view={2})
        r = t.get(2)
        self.assertEqual((t.state(r), r.was, r.entered_at), (MUST_WASH, [1], 0))

    def test_off_when_entry_s_is_zero(self):
        t = WashTracker(min_s=10, entry_s=0)
        t.enter(1, 0, "Entrance")
        self.assertEqual(t.due(1000, {1}), [])


def at(x, tid=1):
    """A person whose feet are at x (0-1) on the 800 x 800 test frame, 0.875 down."""
    return Person(conf=0.9, box=(x * 800 - 100, 100.0, x * 800 + 100, 700.0), track_id=tid, zones=())


class MonitorAlerts(Base):
    def setUp(self):
        super().setUp()
        self.zones.add_zone("c1", "Basin", SINK, kind="sink")
        self.zones.add_zone("c1", "Entrance", ENTRY, kind="entry")

    def come_in(self, m):
        for i, x in enumerate((0.1, 0.2, 0.4, 0.5)):
            m.observe("c1", self.frame, i * 0.3, [at(x)])

    def test_no_wash_in_time_logs_a_hand_wash_violation_with_a_photo(self):
        m = self.monitor(ppe=FakePPE(), pose=FakePose([]), entry_wash_s=60)
        self.come_in(m)
        self.assertEqual(m.wash_status()["entry"]["entries_seen"], 1)
        self.assertEqual(m.check("c1", self.frame, 30.0, [at(0.5)]), [])
        self.assertEqual(m.wash_status()["people"][0]["state"], MUST_WASH)
        v = m.check("c1", self.frame, 61.0, [at(0.5)])
        self.assertEqual([(list(x.items), x.zone, x.track_id) for x in v], [(["hand_wash"], "Entrance", 1)])
        self.assertIsNotNone(self.store.snapshot_path(v[0].id))
        self.assertEqual(m.check("c1", self.frame, 70.0, [at(0.5)]), [])     # once
        self.assertEqual(self.store.summary()["by_item"]["hand_wash"], 1)
        self.assertEqual([x.id for x in self.store.list(item="hand_wash")], [v[0].id])

    def test_alerted_even_after_leaving_the_picture(self):
        m = self.monitor(ppe=FakePPE(), pose=FakePose([]), entry_wash_s=60)
        self.come_in(m)
        self.assertEqual(len(m.check("c1", self.frame, 61.0, [])), 1)

    def test_washing_after_coming_in_means_no_violation(self):
        m = self.monitor(ppe=FakePPE(), pose=FakePose([make_pose(BOX, left_hand=L, right_hand=R)]), entry_wash_s=60)
        self.come_in(m)
        for ts in range(10, 22):
            m.check("c1", self.frame, float(ts), [Person(conf=0.9, box=BOX, track_id=1, zones=())])
        self.assertEqual(m.check("c1", self.frame, 61.0, [Person(conf=0.9, box=BOX, track_id=1, zones=())]), [])
        self.assertEqual(m.wash_status()["people"][0]["state"], WASHED)

    def test_off_without_a_basin(self):
        self.zones.delete_zone(self.zones.list_zones("c1")[0].id)
        m = self.monitor(ppe=FakePPE(), pose=FakePose([]))
        self.come_in(m)
        self.assertIn("wash basin", m.entry_reason("c1"))
        self.assertEqual(m.check("c1", self.frame, 100.0, [at(0.5)]), [])


class Api(unittest.TestCase):
    def test_entry_zone_and_status(self):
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
            r = client.post("/api/zones", json={"camera_id": "c1", "name": "Entrance", "points": ENTRY, "kind": "entry"})
            self.assertEqual((r.status_code, r.json()["kind"], r.json()["points"]), (200, "entry", ENTRY))
            bad = client.post("/api/zones", json={"camera_id": "c1", "name": "E2", "points": ENTRY + [[0.5, 0.5]], "kind": "entry"})
            self.assertEqual(bad.status_code, 400)
            self.assertIn("exactly 2 points", bad.json()["detail"])


if __name__ == "__main__":
    unittest.main()
