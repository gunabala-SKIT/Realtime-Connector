"""The same person on two cameras (plan H2, §2.2): made-up walks from camera 1's way out to camera 2's
way in, through two hand-wash trackers sharing one Handoff."""
import unittest

from kitchen_ppe.backend.ppe.handoff import WAIT_S, Handoff
from kitchen_ppe.backend.ppe.wash import NOT_WASHED, WASHED, WashTracker
from kitchen_ppe.backend.zones.resolver import ZoneResolver
from kitchen_ppe.backend.zones.store import ZoneError, ZoneStore

from .test_reid import BLUE, BROWN, PURPLE, look_of

BASIN = (0.70, 0.25, 0.90, 0.90)     # camera 1: at the basin
OUT = (0.80, 0.30, 0.98, 0.95)       # camera 1: in the way out (to camera 2)
IN = (0.02, 0.30, 0.20, 0.95)        # camera 2: in the way in (from camera 1)
MID = (0.40, 0.30, 0.60, 0.95)       # camera 2: further in


def cameras(window_s=30.0):
    h = Handoff(window_s, {"c1": "Camera 1", "c2": "Camera 2"})
    t1, t2 = WashTracker(min_s=10), WashTracker(min_s=10)
    for t, cam in ((t1, "c1"), (t2, "c2")):
        t.cross, t.camera_id = h, cam
    return h, t1, t2


def see(t, tid, ts, box, colour, seed=0, washing=False, in_view=None, way_in=False, way_out=False):
    return t.update(tid, ts, hands_in_sink=2 if washing else 0, hands_seen=2, box=box,
                    in_view=in_view or {tid}, look=look_of(colour, seed), way_in=way_in, way_out=way_out)


def wash_and_leave(t1, tid, t0, colour, washing=True, seed=0):
    """On camera 1: 12 s at the basin (washing or not), 2 s in the way out, then gone."""
    for i in range(12):
        see(t1, tid, t0 + i, BASIN, colour, seed + i, washing=washing)
    for i in range(2):
        see(t1, tid, t0 + 12 + i, OUT, colour, seed + 20 + i, way_out=True)
    t1.prune(t0 + 15, in_view=set())                     # gone: on the way
    return t0 + 13                                       # last seen


def arrive(t2, tid, t0, colour, n=3, seed=50, in_view=None):
    """On camera 2: appears in the way in, then walks further in."""
    for i in range(n):
        see(t2, tid, t0 + i, IN if i < 2 else MID, colour, seed + i, in_view=in_view, way_in=i < 2)
    return t2.get(tid)


class Walks(unittest.TestCase):
    def test_washed_on_camera_1_keeps_label_and_tick_on_camera_2(self):
        h, t1, t2 = cameras()
        wash_and_leave(t1, 1, 0, PURPLE)
        self.assertEqual(t1.get(1).label, "P1")
        self.assertEqual([w["person"] for w in h.on_the_way(16)], ["P1"])
        r = arrive(t2, 7, 20, PURPLE)
        self.assertEqual((r.label, t2.state(r), r.handoff, r.came_from), ("P1", WASHED, "matched", "c1"))
        self.assertEqual(h.on_the_way(23), [])                # used up
        row = t2.snapshot()[0]
        self.assertEqual((row["came_from_name"], row["washed_where_name"]), ("Camera 1", "Camera 1"))
        self.assertTrue(any("came from Camera 1 as P1" in d for d in t2.take_decisions()))

    def test_not_washed_on_camera_1_arrives_not_washed(self):
        h, t1, t2 = cameras()
        wash_and_leave(t1, 1, 0, PURPLE, washing=False)
        r = arrive(t2, 7, 20, PURPLE)
        self.assertEqual((r.label, t2.state(r), r.handoff), ("P1", NOT_WASHED, "matched"))

    def test_arriving_after_the_walk_window_is_someone_new(self):
        h, t1, t2 = cameras(window_s=30)
        last = wash_and_leave(t1, 1, 0, PURPLE)
        r = arrive(t2, 7, last + 31, PURPLE, n=3)
        self.assertIsNone(r.label)                            # held a moment: nobody on the way yet
        r = arrive(t2, 7, last + 31, PURPLE, n=int(WAIT_S) + 2)
        self.assertEqual((r.label, r.handoff, t2.state(r)), ("P2", None, NOT_WASHED))

    def test_seen_on_camera_2_before_camera_1_lets_go(self):
        # The 12-15 walk: camera 2 saw him 5 s before camera 1 lost him at its door.
        h, t1, t2 = cameras()
        for i in range(12):
            see(t1, 1, i, BASIN, PURPLE, i, washing=True)
        for i in range(6):                                    # camera 1 still holds him at the door ...
            see(t1, 1, 12 + i, OUT, PURPLE, 20 + i, way_out=True)
            see(t2, 7, 12 + i, IN, PURPLE, 50 + i, way_in=i < 2)   # ... while camera 2 already sees him
            t1.prune(12 + i, in_view={1})
        self.assertIsNone(t2.get(7).label)                    # waiting for camera 1
        t1.prune(18, in_view=set())                           # lost a moment: not passed on yet
        self.assertEqual(h.on_the_way(18), [])
        t1.prune(19, in_view=set())                           # still gone: camera 1 lets go, on the way
        r = see(t2, 7, 19, MID, PURPLE, 60)
        self.assertEqual((r.label, t2.state(r), r.handoff), ("P1", WASHED, "matched"))

    def test_appearing_away_from_the_way_in_is_not_matched(self):
        h, t1, t2 = cameras()
        wash_and_leave(t1, 1, 0, PURPLE)
        for i in range(3):
            see(t2, 7, 20 + i, MID, PURPLE, 50 + i)          # not in the way in
        self.assertEqual((t2.get(7).label, t2.get(7).handoff), ("P2", None))
        self.assertEqual(len(h.on_the_way(23)), 1)           # still on the way

    def test_clearly_different_clothes_is_not_sure(self):
        h, t1, t2 = cameras()
        wash_and_leave(t1, 1, 0, PURPLE)
        r = arrive(t2, 7, 20, BROWN)
        self.assertIsNone(r.label)                           # a bad look or two is possible: keep looking
        r = arrive(t2, 7, 23, BROWN, n=int(WAIT_S), seed=70)
        self.assertEqual((r.label, r.handoff, t2.state(r)), ("P2", "unsure", NOT_WASHED))
        self.assertIn("not sure who came from Camera 1", r.handoff_note)

    def test_labels_are_shared_by_both_cameras(self):
        h, t1, t2 = cameras()
        for i in range(3):
            see(t2, 3, i, MID, BLUE, i)                      # someone already on camera 2
        wash_and_leave(t1, 1, 5, PURPLE)
        self.assertEqual((t2.get(3).label, t1.get(1).label), ("P1", "P2"))

    def test_back_on_camera_1_is_not_on_the_way(self):
        h, t1, t2 = cameras()
        wash_and_leave(t1, 1, 0, PURPLE)
        see(t1, 1, 17, OUT, PURPLE, 40)                      # turned round
        self.assertEqual(h.on_the_way(17), [])

    def test_decided_on_leaving_with_one_look(self):
        h, t1, t2 = cameras()
        wash_and_leave(t1, 1, 0, PURPLE)
        see(t2, 7, 20, IN, PURPLE, 50, way_in=True)
        t2.update(7, 22.5, 0, 0, box=IN, in_view={7}, look=None, way_in=True)   # no clean look
        self.assertIsNone(t2.get(7).label)                   # one look: not compared yet
        t2.prune(24, in_view=set())                          # walked straight out again
        self.assertEqual((t2.get(7).label, t2.state(t2.get(7))), ("P1", WASHED))


class Together(unittest.TestCase):
    def test_two_people_arriving_together_get_their_own_labels(self):
        h, t1, t2 = cameras()
        for i in range(12):
            see(t1, 1, i, BASIN, PURPLE, i, washing=True, in_view={1, 2})
            see(t1, 2, i, MID, BROWN, 30 + i, in_view={1, 2})            # P2 doesn't wash
        for i in range(2):
            see(t1, 1, 12 + i, OUT, PURPLE, 20 + i, in_view={1, 2}, way_out=True)
            see(t1, 2, 12 + i, OUT, BROWN, 50 + i, in_view={1, 2}, way_out=True)
        t1.prune(15, in_view=set())
        both = {8, 9}
        for i in range(3):                                   # brown first, then purple
            see(t2, 8, 20 + i, IN, BROWN, 60 + i, in_view=both, way_in=True)
            see(t2, 9, 20 + i, IN, PURPLE, 70 + i, in_view=both, way_in=True)
        a, b = t2.get(9), t2.get(8)
        self.assertEqual((a.label, t2.state(a)), ("P1", WASHED))
        self.assertEqual((b.label, t2.state(b)), ("P2", NOT_WASHED))

    def test_two_look_alikes_on_the_way_wait_then_not_sure(self):
        h, t1, t2 = cameras()
        for i in range(12):
            see(t1, 1, i, BASIN, PURPLE, i, washing=True, in_view={1, 2})
            see(t1, 2, i, MID, PURPLE, 30 + i, in_view={1, 2})
        for i in range(2):
            see(t1, 1, 12 + i, OUT, PURPLE, 20 + i, in_view={1, 2}, way_out=True)
            see(t1, 2, 12 + i, OUT, PURPLE, 50 + i, in_view={1, 2}, way_out=True)
        t1.prune(15, in_view=set())
        arrive(t2, 7, 20, PURPLE)
        self.assertIsNone(t2.get(7).label)                   # can't tell: waiting
        for i in range(3, int(WAIT_S) + 2):
            see(t2, 7, 20 + i, MID, PURPLE, 80 + i)
        r = t2.get(7)
        self.assertEqual((r.label, r.handoff, t2.state(r)), ("P3", "unsure", NOT_WASHED))


class RoundTrip(unittest.TestCase):
    def test_back_to_camera_1_joins_their_earlier_record(self):
        h, t1, t2 = cameras()
        wash_and_leave(t1, 1, 0, PURPLE)
        arrive(t2, 7, 20, PURPLE)
        see(t2, 7, 23, IN, PURPLE, 60, way_out=True)         # camera 2's way back is camera 1's way in
        t2.prune(25, in_view=set())
        for i in range(3):
            see(t1, 4, 30 + i, OUT, PURPLE, 90 + i, way_in=True)
        r = t1.get(4)
        self.assertEqual((r.label, t1.state(r), r.came_from), ("P1", WASHED, "c2"))
        self.assertIn(1, r.was)                              # joined with their first visit on camera 1
        self.assertEqual([x.label for x in t1._recs.values()], ["P1"])


class Zones(unittest.TestCase):
    def test_way_zones_are_areas_that_require_nothing(self):
        import tempfile
        from pathlib import Path
        store = ZoneStore(Path(tempfile.mkdtemp()) / "z.json")
        store.add_zone("c1", "Way to camera 2", [[0.8, 0.5], [1, 0.5], [1, 1]], kind="way_out")
        store.add_zone("c2", "Way from camera 1", [[0, 0.5], [0.2, 0.5], [0, 1]], kind="way_in")
        with self.assertRaises(ZoneError):
            store.add_zone("c1", "Bad", [[0, 0], [1, 0], [1, 1]], requires=["hairnet"], kind="way_out")
        with self.assertRaises(ZoneError):
            store.add_zone("c1", "Line", [[0, 0], [1, 1]], kind="way_in")
        res = ZoneResolver(store)
        self.assertEqual(len(res.ways("c1", "way_out")), 1)
        self.assertEqual(res.ways("c1", "way_in"), [])
        self.assertEqual(res.placement("c1", (850, 300, 950, 470), 1000, 500).zones, ())   # no PPE meaning


if __name__ == "__main__":
    unittest.main()


# ------------------------------------------------------------------ through the real monitor
from kitchen_ppe.backend.detection.detector import Person  # noqa: E402
from kitchen_ppe.backend.ppe.monitor import PPEMonitor  # noqa: E402
from kitchen_ppe.backend.ppe.regions import Pose  # noqa: E402

from .test_ppe_monitor import BOX, Base, FakePPE, FakePose, cfg, log  # noqa: E402
from .test_reid import frame_with_shirt, kps  # noqa: E402

FEET_AREA = [[0.3, 0.7], [0.7, 0.7], [0.7, 1.0], [0.3, 1.0]]   # around BOX's feet (0.5, 0.875)


class ThroughTheMonitor(Base):
    def test_way_out_on_camera_1_to_way_in_on_camera_2(self):
        h = Handoff(30, {"c1": "Camera 1", "c2": "Camera 2"})
        self.zones.add_zone("c1", "Way to camera 2", FEET_AREA, kind="way_out")
        self.zones.add_zone("c2", "Way from camera 1", FEET_AREA, kind="way_in")
        pose = FakePose([Pose(box=(330.0, 140.0, 470.0, 700.0), keypoints=kps())])
        mons = {}
        for cam in ("c1", "c2"):
            m = PPEMonitor(cfg(), ZoneResolver(self.zones), self.store, log, ppe=FakePPE(), pose=pose, handoff=h)
            m.start(run_thread=False)
            mons[cam] = m
        frame = frame_with_shirt(PURPLE)
        for i in range(4):
            mons["c1"].check("c1", frame, float(i), [Person(conf=0.9, box=BOX, track_id=1)])
        mons["c1"].check("c1", frame, 5.0, [])                       # gone, last seen in the way out
        self.assertEqual([w["person"] for w in h.on_the_way(5)], ["P1"])
        for i in range(3):
            mons["c2"].check("c2", frame, 10.0 + i, [Person(conf=0.9, box=BOX, track_id=4)])
        ws = mons["c2"].wash_status()
        self.assertTrue(ws["follow"])                                # listed, though camera 2 has no basin
        self.assertFalse(ws["basin"])
        row = ws["people"][0]
        self.assertEqual((row["person"], row["handoff"], row["came_from_name"]), ("P1", "matched", "Camera 1"))
        self.assertEqual(h.status(13)["matched"], 1)


class WayZonesDrawnAsLines(unittest.TestCase):
    """The way zones from the 12-15 walk, drawn with three clicks along a line."""
    BOTTOM = [[0.0, 0.99], [0.99, 0.99], [0.59, 0.98]]        # camera 1: along the bottom edge
    DIAGONAL = [[0.65, 0.98], [0.89, 0.32], [0.98, 0.02]]     # camera 2: across the right side

    def test_feet_cut_off_by_the_frame_edge_are_at_a_bottom_line(self):
        from kitchen_ppe.backend.zones.geometry import at_way, is_thin, point_in_polygon
        self.assertTrue(is_thin(self.BOTTOM))
        self.assertFalse(point_in_polygon(0.15, 1.0, self.BOTTOM))            # the old test missed it
        self.assertTrue(at_way(self.BOTTOM, (0.15, 1.0), (0.05, 0.5, 0.25, 1.0)))
        self.assertFalse(at_way(self.BOTTOM, (0.5, 0.7), (0.4, 0.2, 0.6, 0.7)))  # further up the room

    def test_a_box_crossing_a_drawn_line_is_at_it(self):
        from kitchen_ppe.backend.zones.geometry import at_way
        self.assertTrue(at_way(self.DIAGONAL, (0.9, 1.0), (0.78, 0.15, 1.0, 1.0)))   # walking in at the right
        self.assertFalse(at_way(self.DIAGONAL, (0.45, 1.0), (0.38, 0.2, 0.52, 1.0)))  # in the doorway

    def test_an_area_still_goes_by_the_feet(self):
        from kitchen_ppe.backend.zones.geometry import at_way, is_thin
        door = [[0.0, 0.5], [0.3, 0.5], [0.3, 1.0], [0.0, 1.0]]
        self.assertFalse(is_thin(door))
        self.assertTrue(at_way(door, (0.2, 0.9)))
        self.assertTrue(at_way(door, (0.33, 0.9)))                            # just beside it
        self.assertFalse(at_way(door, (0.5, 0.9), (0.25, 0.3, 0.75, 0.9)))    # box over it, feet well away


class TakenBack(unittest.TestCase):
    """21 Dec, 3-4 people: camera 1 lost P12 at its bottom-edge way out for a few seconds at a time;
    each time camera 2 could take a newcomer for P12. One person can't be on two cameras."""

    def test_a_match_is_taken_back_when_the_person_turns_up_again(self):
        h, t1, t2 = cameras()
        wash_and_leave(t1, 1, 0, PURPLE)                      # P1 washed, lost at the way out
        r = arrive(t2, 7, 15, PURPLE)
        self.assertEqual((r.label, t2.state(r)), ("P1", WASHED))
        see(t1, 1, 19, OUT, PURPLE, 70, way_out=True)          # P1 is still on camera 1 after all
        t2.prune(19, in_view={7})
        r = t2.get(7)
        self.assertNotEqual(r.label, "P1")
        self.assertEqual((r.handoff, t2.state(r)), ("unsure", NOT_WASHED))   # and no borrowed tick
        self.assertIn("still on Camera 1", r.handoff_note)
        self.assertEqual((h.matched, h.taken_back), (0, 1))
        self.assertEqual(t1.get(1).label, "P1")

    def test_a_match_stays_once_they_have_really_gone(self):
        h, t1, t2 = cameras()
        wash_and_leave(t1, 1, 0, PURPLE)
        arrive(t2, 7, 15, PURPLE)
        t2.prune(60, in_view={7})
        self.assertEqual((t2.get(7).label, h.taken_back), ("P1", 0))

    def test_a_different_shirt_is_no_longer_taken_for_the_only_one_on_the_way(self):
        h, t1, t2 = cameras()
        wash_and_leave(t1, 1, 0, PURPLE)
        r = arrive(t2, 7, 15, BLUE, n=int(WAIT_S) + 2)
        self.assertNotEqual(r.label, "P1")
