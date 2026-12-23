"""The fixes from the 12 Dec screen recording (plan §2.1d): entry by appearance where the doorway is
hidden, washing that adds up across short breaks, keeping the last attempt when someone comes back,
a label for everyone, PPE results kept per person, and steady badges."""
import logging
import unittest

from kitchen_ppe.backend.detection.detector import Person
from kitchen_ppe.backend.ppe.wash import (MUST_WASH, NOT_WASHED, STARTUP_GRACE_S, TOO_SHORT, WASHED,
                                          WASHING, WashTracker)

from .test_entry import ENTRY, at
from .test_ppe_monitor import FLOOR, Base, FakePPE, FakePose
from .test_reid import BROWN, PURPLE, visit
from .test_wash import SINK, feed

log = logging.getLogger("test")
log.addHandler(logging.NullHandler())


class AddingUp(unittest.TestCase):
    def test_a_short_break_pauses_the_wash_and_it_adds_up(self):
        t = WashTracker(min_s=10, gap_s=2.5, join_s=8)
        feed(t, range(0, 7))                      # 6 s
        self.assertEqual(t.state(t.get(1), now=10), WASHING)   # paused: not yet "too short"
        feed(t, range(12, 17))                    # back after 6 s: 6 + 4 = 10 s
        r = t.get(1)
        self.assertEqual((t.state(r), r.washed_at, r.washed_s), (WASHED, 16, 10))

    def test_a_long_break_still_starts_again(self):
        t = WashTracker(min_s=10, gap_s=2.5, join_s=8)
        feed(t, range(0, 7))
        feed(t, range(20, 26))                    # 14 s later: a new wash of 5 s
        feed(t, [40], inside=0)
        r = t.get(1)
        self.assertEqual((t.state(r), r.best_s), (TOO_SHORT, 6))


class EntryByAppearing(unittest.TestCase):
    def tracker(self, **kw):
        t = WashTracker(min_s=10, entry_s=60, **kw)
        t.appear_entries, t.appear_name = True, "Entrance"
        return t

    def test_a_new_person_after_the_start_came_in(self):
        t = self.tracker(reid=False)
        t.prune(0.0)                               # checks start
        feed(t, [1, 2, 3], inside=0, tid=1)        # already inside at the start
        feed(t, [30, 31, 32], inside=0, tid=2)     # appeared later
        self.assertEqual(t.state(t.get(1)), NOT_WASHED)
        r = t.get(2)
        self.assertEqual((t.state(r), r.entered_at, r.entry_line), (MUST_WASH, 30, "Entrance"))
        self.assertEqual([d["track_id"] for d in t.due(91, {2})], [2])

    def test_grace_only_at_the_start(self):
        t = self.tracker(reid=False)
        t.prune(0.0)
        feed(t, [STARTUP_GRACE_S - 1], inside=0, tid=1)
        feed(t, [STARTUP_GRACE_S + 1], inside=0, tid=2)
        self.assertIsNone(t.get(1).entered_at)
        self.assertIsNotNone(t.get(2).entered_at)

    def test_someone_coming_back_washed_is_not_asked_again(self):
        t = self.tracker()
        t.prune(0.0)
        visit(t, 3, 20, 12, PURPLE, washing=True)            # came in, washed 11 s, left
        self.assertEqual(t.state(t.get(3)), WASHED)
        visit(t, 9, 100, 3, PURPLE, seed=50)                  # back under a new number
        r = t.get(9)
        self.assertEqual((r.label, t.state(r)), ("P1", WASHED))
        self.assertEqual(t.due(300, {9}), [])
        visit(t, 12, 110, 3, BROWN, seed=80)                  # someone else
        self.assertEqual((t.get(12).label, t.state(t.get(12))), ("P2", MUST_WASH))

    def test_off_means_no_entry(self):
        t = WashTracker(min_s=10, reid=False)
        t.prune(0.0)
        feed(t, [30], inside=0, tid=2)
        self.assertIsNone(t.get(2).entered_at)


class History(unittest.TestCase):
    def test_coming_back_keeps_the_last_attempt(self):
        t = WashTracker(min_s=10)
        visit(t, 3, 0, 7, PURPLE, washing=True)               # 6 s, too short
        visit(t, 9, 100, 3, PURPLE, seed=50)
        p = t.snapshot(in_view={9})[0]
        self.assertEqual((p["person"], p["state"], p["prev_best_s"]), ("P1", NOT_WASHED, 6))

    def test_everyone_gets_a_label_when_they_leave(self):
        t = WashTracker(min_s=10, brief_s=2)
        feed(t, range(0, 5), inside=0, tid=4)                 # never seen clearly: no look
        self.assertIsNone(t.get(4).label)
        t.prune(6.0, in_view=set())
        self.assertEqual(t.get(4).label, "P1")
        feed(t, [6], inside=0, tid=5)                         # a brief glimpse stays unlabelled
        t.prune(8.0, in_view=set())
        self.assertIsNone(t.get(5).label)

    def test_ppe_and_violations_are_kept_and_carried_back(self):
        t = WashTracker(min_s=10)
        visit(t, 3, 0, 4, PURPLE)
        t.note_ppe(3, {"hairnet": "missing", "gloves": "unknown"}, 3.0)
        t.note_violation(3, 152, ["hairnet"], 3.0)
        visit(t, 9, 100, 3, PURPLE, seed=50)
        t.note_ppe(9, {"hairnet": "worn"}, 102.0)
        p = t.snapshot(in_view={9})[0]
        self.assertEqual(p["ppe"], {"hairnet": "worn", "gloves": "unknown"})
        self.assertEqual([v["id"] for v in p["violations"]], [152])


class Monitor(Base):
    def test_steady_result_needs_two_of_three(self):
        m = self.monitor(ppe=FakePPE(), pose=FakePose([]))
        seq = ["worn", "missing", "worn", "missing", "missing"]
        shown = [m._steady(1, {"hairnet": s}, float(i))["hairnet"] for i, s in enumerate(seq)]
        self.assertEqual(shown, ["worn", "worn", "worn", "missing", "missing"])

    def test_live_status_is_steady_and_noted_for_the_person(self):
        self.zones.add_zone("c1", "Kitchen floor", FLOOR, requires=["hairnet"])
        self.zones.add_zone("c1", "Basin", SINK, kind="sink")
        m = self.monitor(ppe=FakePPE(), pose=FakePose([]))
        self.run_checks(m, 4)                                  # long enough not to be a brief glimpse
        d = m.status()["live"]["people"][0]
        self.assertIn("status_now", d)
        self.assertEqual(m.wash_status()["people"][0]["ppe"], d["status"])
        self.assertEqual(set(d["status"]), {"hairnet"})

    def test_appearing_counts_as_coming_in_and_alerts(self):
        self.zones.add_zone("c1", "Basin", SINK, kind="sink")
        self.zones.add_zone("c1", "Entrance", ENTRY, kind="entry")
        m = self.monitor(ppe=FakePPE(), pose=FakePose([]), entry_wash_s=60)
        m.check("c1", self.frame, 0.0, [])                     # nobody at the start
        out = []
        for ts in range(20, 82):                               # appears inside, never crosses the line
            out += m.check("c1", self.frame, float(ts), [at(0.5)])
        self.assertEqual([list(v.items) for v in out], [["hand_wash"]])
        self.assertIsNotNone(self.store.snapshot_path(out[0].id))
        p = m.wash_status()["people"][0]
        self.assertEqual((p["entered_at"], p["entry_line"]), (20.0, "Entrance"))
        self.assertEqual([v["id"] for v in p["violations"]], [out[0].id])

    def test_line_mode_keeps_the_old_rule(self):
        self.zones.add_zone("c1", "Basin", SINK, kind="sink")
        self.zones.add_zone("c1", "Entrance", ENTRY, kind="entry")
        m = self.monitor(ppe=FakePPE(), pose=FakePose([]), entry_wash_s=60, entry_mode="line")
        m.check("c1", self.frame, 0.0, [])
        out = []
        for ts in range(20, 82):
            out += m.check("c1", self.frame, float(ts), [at(0.5)])
        self.assertEqual(out, [])


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- 14 Dec test recording (plan §2.1e)
from kitchen_ppe.backend.ppe.compliance import ViolationTracker  # noqa: E402

from .posekit import make_pose  # noqa: E402
from .test_ppe_monitor import BOX, L, R  # noqa: E402
from .test_reid import look_of  # noqa: E402
from .test_wash import feed_at  # noqa: E402

EDGE_BOX = (0.0, 0.2, 0.15, 1.0)     # in the doorway at the picture's left edge


def appearing(**kw) -> WashTracker:
    t = WashTracker(min_s=10, entry_s=60, **kw)
    t.appear_entries, t.appear_name = True, "Entrance"
    t.prune(0.0)
    return t


class GoingOutWins(unittest.TestCase):
    def test_out_before_the_first_check_is_never_an_entry(self):
        t = appearing(reid=False)
        t.exit(5, 30.0)
        feed(t, [31, 32], inside=0, tid=5)
        self.assertIsNone(t.get(5).entered_at)

    def test_out_while_still_being_compared_is_never_an_entry(self):
        t = appearing()                                   # no clean looks: decided after 20 s
        feed(t, [30], inside=0, tid=5)
        t.exit(5, 31.0)
        feed(t, range(31, 55), inside=0, tid=5)
        r = t.get(5)
        self.assertTrue(r.reid_done)
        self.assertIsNone(r.entered_at)
        self.assertEqual(t.due(200, {5}), [])

    def test_crossing_in_afterwards_still_counts(self):
        t = appearing(reid=False)
        t.exit(5, 30.0)
        self.assertEqual(t.enter(5, 40.0, "Entrance"), "new")
        self.assertEqual(t.state(t.get(5), now=41), MUST_WASH)


class DoorwayHandOver(unittest.TestCase):
    def test_renumbered_in_the_doorway_on_the_way_out(self):
        t = appearing(reid=False)
        t.enter(1, 10.0, "Entrance")
        feed_at(t, [11, 12], tid=1, box=EDGE_BOX, inside=0)
        feed_at(t, [14], tid=2, box=EDGE_BOX, inside=0)          # #19 -> #21 in the doorway
        self.assertEqual(t.get(2).was, [1])
        t.exit(2, 15.0)
        self.assertEqual(t.due(200, {2}), [])                     # went out: no alert

    def test_renumbered_and_out_before_any_check(self):
        t = appearing(reid=False)
        t.enter(1, 10.0, "Entrance")
        feed_at(t, [11, 12], tid=1, box=EDGE_BOX, inside=0)
        t.exit(2, 13.0, box=EDGE_BOX, in_view={2})
        self.assertEqual(t.get(2).was, [1])
        self.assertEqual(t.due(200, set()), [])

    def test_a_wash_tick_never_passes_on_in_the_doorway(self):
        t = WashTracker(min_s=10, handover_s=3)
        feed_at(t, range(0, 12), tid=1)
        feed_at(t, [13], tid=1, box=EDGE_BOX, inside=0)
        feed_at(t, [14], tid=2, box=EDGE_BOX, inside=0)
        self.assertEqual((t.state(t.get(2)), t.get(2).was), (NOT_WASHED, []))

    def test_a_washed_person_further_along_the_edge_passes_nothing(self):
        t = WashTracker(min_s=10, handover_s=3)
        feed_at(t, range(0, 12), tid=1, box=EDGE_BOX)              # washed, then at the doorway
        feed_at(t, [13], tid=2, box=(0.0, 0.0, 0.15, 0.4), inside=0)
        self.assertEqual((t.get(2).was, t.state(t.get(2))), ([], NOT_WASHED))


def alike_visits(t: WashTracker):
    """Three visits of one person (same shirt) that each got a label, as on 14 Dec: two walk-throughs
    and one with a wash. Re-ID is off while they're made, so they aren't joined on the spot."""
    t.reid = False
    visit(t, 1, 0, 4, PURPLE, seed=10)
    visit(t, 2, 20, 4, PURPLE, seed=20)
    visit(t, 3, 40, 12, PURPLE, washing=True, seed=30)
    t.reid = True
    return [t.get(i).label for i in (1, 2, 3)]


class LookAlikes(unittest.TestCase):
    def test_earlier_visits_of_one_person_are_joined(self):
        t = WashTracker(min_s=10)
        self.assertEqual(alike_visits(t), ["P1", "P2", "P3"])
        visit(t, 9, 100, 3, PURPLE, seed=50)
        r = t.get(9)
        self.assertEqual((r.label, t.state(r)), ("P3", WASHED))
        self.assertEqual(sorted(r.was), [1, 2, 3])
        self.assertEqual([p["person"] for p in t.snapshot(in_view={9})], ["P3"])
        self.assertEqual(t.joined, 2)
        log_ = t.take_decisions()
        self.assertTrue(any("joined into P3" in x for x in log_), log_)
        self.assertTrue(any("recognised as P3" in x for x in log_), log_)

    def test_not_joined_if_seen_at_the_same_time(self):
        t = WashTracker(min_s=10)
        t.reid = False
        for ts in range(0, 5):                      # two people, same uniform, side by side
            for tid in (1, 2):
                t.update(tid, ts, 0, 2, in_view={1, 2}, look=look_of(PURPLE, ts * 2 + tid))
        t.reid = True
        visit(t, 9, 100, 3, PURPLE, seed=50)
        self.assertIsNone(t.get(9).label)
        t.prune(104.0, in_view=set())                             # left while still not sure
        self.assertEqual((t.get(9).label, t.get(9).was), ("P3", []))
        log_ = t.take_decisions()
        self.assertTrue(any("waiting for more looks" in x for x in log_), log_)
        self.assertTrue(any("still match about equally" in x for x in log_), log_)

    def test_decisions_are_logged(self):
        t = WashTracker(min_s=10)
        visit(t, 1, 0, 5, PURPLE)
        visit(t, 2, 50, 4, BROWN, seed=40)
        log_ = t.take_decisions()
        self.assertTrue(log_[0].startswith("#1 after 3 looks: nobody who left"), log_)
        self.assertIn("nobody close enough (P1 ", log_[1])
        self.assertEqual(t.take_decisions(), [])


class PPECountPerPerson(unittest.TestCase):
    def test_absorb_adds_up(self):
        tr = ViolationTracker(confirm_checks=3)
        missing = {"hairnet": "missing"}
        tr.update(1, missing, 0.0)
        tr.update(9, missing, 30.0)
        tr.absorb(9, 1)
        self.assertEqual(tr.streak(1, "hairnet"), 2)
        self.assertEqual(tr.update(1, missing, 31.0), ["hairnet"])


class MonitorPerPerson(Base):
    def test_hairnet_count_goes_on_across_a_renumbering(self):
        self.zones.add_zone("c1", "Kitchen floor", FLOOR, requires=["hairnet"])
        self.zones.add_zone("c1", "Basin", SINK, kind="sink")
        m = self.monitor(ppe=FakePPE(), pose=FakePose([make_pose(BOX, left_hand=L, right_hand=R)]))
        out = m.check("c1", self.frame, 0.0, [self.person(1)]) + m.check("c1", self.frame, 1.0, [self.person(1)])
        self.assertEqual(out, [])
        out = m.check("c1", self.frame, 2.5, [self.person(2)])     # renumbered at the basin
        self.assertEqual([(list(v.items), v.track_id) for v in out], [(["hairnet"], 2)])

    def test_reid_decisions_reach_the_log(self):
        self.zones.add_zone("c1", "Basin", SINK, kind="sink")
        m = self.monitor(ppe=FakePPE(), pose=FakePose([]))
        with self.assertLogs("test", level="INFO") as cm:
            m.check("c1", self.frame, 0.0, [self.person(1)])
            m.check("c1", self.frame, 21.0, [self.person(1)])
        self.assertTrue(any("Re-ID [c1] #1" in x for x in cm.output), cm.output)


# ---------------------------------------------------------------- 14 Dec afternoon test (plan §2.1f)
from kitchen_ppe.backend.ppe.appearance import distance as look_distance  # noqa: E402

import numpy as np  # noqa: E402

from kitchen_ppe.backend.ppe.appearance import shirt_signature  # noqa: E402

from .test_reid import BLUE, kps  # noqa: E402

DOOR_BOX = (0.10, 0.30, 0.25, 0.95)     # where people walk in
BASIN_BOX = (0.70, 0.25, 0.90, 0.90)    # where they wash
# One shirt under two lights: at the door (daylight) it measures like PURPLE, at the basin (warm
# light) like BROWN - as far apart as two people, as measured on 14 Dec.
AT_DOOR, AT_BASIN = PURPLE, BROWN


def walk(t: WashTracker, tid, t0, places, seed=0, washing=False):
    """One visit: a check a second at each (box, colour) in `places`."""
    for i, (box, colour) in enumerate(places):
        t.update(tid, t0 + i, hands_in_sink=2 if washing and box is BASIN_BOX else 0, hands_seen=2,
                 box=box, in_view={tid}, look=look_of(colour, seed + i + 1))


class SamePlace(unittest.TestCase):
    def test_returning_at_the_door_matches_their_door_looks(self):
        t = WashTracker(min_s=10)
        walk(t, 1, 0, [(DOOR_BOX, AT_DOOR)] * 2 + [(BASIN_BOX, AT_BASIN)] * 12, washing=True)
        self.assertEqual(t.state(t.get(1)), WASHED)
        whole = t.get(1).look                                     # what the old rule compared
        self.assertGreater(look_distance(whole, look_of(AT_DOOR, 90)), 0.6)
        walk(t, 9, 100, [(DOOR_BOX, AT_DOOR)] * 3, seed=50)
        r = t.get(9)
        self.assertEqual((r.label, t.state(r)), ("P1", WASHED))
        self.assertTrue(any("recognised as P1" in x for x in t.take_decisions()))

    def test_someone_else_at_the_door_is_not_matched(self):
        t = WashTracker(min_s=10)
        walk(t, 1, 0, [(DOOR_BOX, AT_DOOR)] * 2 + [(BASIN_BOX, AT_BASIN)] * 12, washing=True)
        walk(t, 9, 100, [(DOOR_BOX, BLUE)] * 3, seed=50)
        self.assertEqual(t.get(9).label, "P2")

    def test_no_looks_in_common_places_uses_the_whole_visit(self):
        t = WashTracker(min_s=10)
        walk(t, 1, 0, [(BASIN_BOX, AT_BASIN)] * 12, washing=True)
        d, same = t._compare(t.get(1), t.get(1))
        self.assertTrue(same)
        walk(t, 9, 100, [(DOOR_BOX, AT_DOOR)] * 3, seed=50)    # only ever seen at the basin before
        self.assertEqual(t.get(9).label, "P2")                    # can't tell: a new person
        self.assertFalse(t._compare(t.get(9), t.get(1))[1])


class DecidedOnLeaving(unittest.TestCase):
    def test_a_walk_through_is_compared_when_it_leaves(self):
        t = WashTracker(min_s=10, brief_s=2)
        walk(t, 1, 0, [(DOOR_BOX, AT_DOOR)] * 2 + [(BASIN_BOX, AT_BASIN)] * 12, washing=True)
        t.update(9, 100, 0, 2, box=DOOR_BOX, in_view={9}, look=look_of(AT_DOOR, 50))
        for ts in (101, 102):                                     # walking on: no clean look
            t.update(9, ts, 0, 2, box=DOOR_BOX, in_view={9})
        self.assertFalse(t.get(9).reid_done)
        t.prune(110.0, in_view=set())                             # left before being compared
        self.assertIsNone(t.get(1))
        r = t.get(9)
        self.assertEqual((r.label, t.state(r), r.entered_at), ("P1", WASHED, None))

    def test_someone_new_leaving_gets_their_own_label(self):
        t = WashTracker(min_s=10, brief_s=2)
        walk(t, 1, 0, [(DOOR_BOX, AT_DOOR)] * 3)
        t.prune(10.0, in_view=set())
        t.update(9, 100, 0, 2, box=DOOR_BOX, in_view={9}, look=look_of(BLUE, 50))
        for ts in (101, 102):
            t.update(9, ts, 0, 2, box=DOOR_BOX, in_view={9})
        t.prune(110.0, in_view=set())
        self.assertEqual((t.get(1).label, t.get(9).label), ("P1", "P2"))


class RedShirt(unittest.TestCase):
    def test_red_either_side_of_the_hue_seam_is_close(self):
        def hue_look(h):
            hsv = np.full((800, 800, 3), (20, 20, 200), np.uint8)
            hsv[190:430, 330:470] = (h, 170, 150)                # the shirt
            return shirt_signature(hsv, kps())
        seam = look_distance(hue_look(2), hue_look(177))         # red, 5 apart across the seam
        self.assertAlmostEqual(seam, look_distance(hue_look(8), hue_look(13)), places=3)   # like any boundary
        self.assertLess(seam, 0.6)                                # it was 1.0: "nothing in common"
        self.assertGreater(look_distance(hue_look(2), hue_look(60)), 0.9)


# ---------------------------------------------------------------- 14 Dec 15:25 test (plan §2.1g)
class WaitWhenUnsure(unittest.TestCase):
    """#21 matched P2 0.38 and an earlier short visit P1 0.44: wait, and the basin settles it."""

    def setup(self, entry=False):
        """P1 and P2 came in together in the same shirt (so they're two people); P1 stayed by the
        door and left, P2 went on to wash at the basin and left."""
        t = appearing() if entry else WashTracker(min_s=10, entry_s=60)
        t.reid = False
        for i in range(3):
            for tid in (1, 2):
                t.update(tid, 20 + i, 0, 2, box=DOOR_BOX, in_view={1, 2}, look=look_of(AT_DOOR, 10 * tid + i))
        walk(t, 2, 23, [(BASIN_BOX, AT_BASIN)] * 12, washing=True, seed=30)
        t.reid = True
        self.assertEqual((t.get(1).label, t.get(2).label, t.state(t.get(2))), ("P1", "P2", WASHED))
        return t

    def test_more_looks_at_the_basin_settle_it(self):
        t = self.setup()
        walk(t, 9, 100, [(DOOR_BOX, AT_DOOR)] * 3, seed=50)      # at the door both match
        self.assertIsNone(t.get(9).label)
        self.assertFalse(t.get(9).reid_done)
        walk(t, 9, 103, [(BASIN_BOX, AT_BASIN)] * 3, seed=60)    # at the basin only P2 was seen
        r = t.get(9)
        self.assertEqual((r.label, t.state(r)), ("P2", WASHED))
        log_ = t.take_decisions()
        self.assertTrue(any("waiting for more looks" in x for x in log_), log_)
        self.assertTrue(any("recognised as P2" in x for x in log_), log_)

    def test_no_must_wash_while_waiting_and_none_if_recognised(self):
        t = self.setup(entry=True)
        walk(t, 9, 100, [(DOOR_BOX, AT_DOOR)] * 3, seed=50)
        self.assertIsNone(t.get(9).entered_at)                    # undecided: no "must wash" yet
        walk(t, 9, 103, [(BASIN_BOX, AT_BASIN)] * 3, seed=60)
        self.assertEqual(t.get(9).label, "P2")
        self.assertEqual([d["person"] for d in t.due(300, {9})], ["P1"])   # only P1, who never washed

    def test_a_rival_just_over_the_limit_is_still_a_tie(self):
        # 15 Dec 15:56: a man in white matched P3 (a woman in a dark kurta) 0.59 and P2 0.60. P2 was
        # left out as over 0.6, so P3 "clearly" won - wrong, and two later people followed into P3.
        t = self.setup()
        fixed = {"P1": 0.59, "P2": 0.605}
        t._compare = lambda r, c: (fixed[c.label], False)
        walk(t, 9, 100, [(DOOR_BOX, AT_DOOR)] * 3, seed=50)
        self.assertIsNone(t.get(9).label)                        # waits for more looks
        self.assertTrue(any("match about equally" in x for x in t.take_decisions()))
        walk(t, 9, 103, [(DOOR_BOX, AT_DOOR)] * 18, seed=60)     # still tied after 20 s
        self.assertEqual(t.get(9).label, "P3")                   # a new person, not P1

    def test_still_tied_after_20_s_is_a_new_person_who_must_wash(self):
        t = self.setup(entry=True)
        walk(t, 9, 100, [(DOOR_BOX, AT_DOOR)] * 21, seed=50)     # stays at the door
        r = t.get(9)
        self.assertEqual((r.label, t.state(r)), ("P3", MUST_WASH))
        self.assertEqual(r.entered_at, 100)                       # the deadline counts from appearing


# ---------------------------------------------------------------- 14 Dec 15:56 test (plan §2.1h)
class LostOnTheWayIn(unittest.TestCase):
    """#4 came in at the door (P1, must wash), was lost passing the door panel, and came back as #6
    half the picture away 2 s later; #6 washed, but P1's duty stayed and alert #214 was logged."""

    def test_the_duty_passes_to_a_new_number_anywhere_within_4_s(self):
        t = appearing(reid=False)
        feed_at(t, [20, 21], tid=4, box=DOOR_BOX, inside=0)       # appeared inside: must wash
        self.assertEqual(t.state(t.get(4)), MUST_WASH)
        feed_at(t, [23], tid=6, box=BASIN_BOX, inside=0)          # lost, then mid-room
        r = t.get(6)
        self.assertEqual((r.was, t.state(r), r.entered_at), ([4], MUST_WASH, 20))
        feed_at(t, range(24, 36), tid=6, box=BASIN_BOX)           # washes
        self.assertEqual(t.state(t.get(6)), WASHED)
        self.assertEqual(t.due(200, {6}), [])                     # no alert

    def test_not_after_4_s(self):
        t = appearing(reid=False)
        feed_at(t, [20, 21], tid=4, box=DOOR_BOX, inside=0)
        feed_at(t, [26], tid=6, box=BASIN_BOX, inside=0)
        self.assertEqual(t.get(6).was, [])

    def test_not_from_someone_who_went_out(self):
        t = appearing(reid=False)
        feed_at(t, [20, 21], tid=4, box=DOOR_BOX, inside=0)
        t.exit(4, 21.5)
        feed_at(t, [23], tid=6, box=BASIN_BOX, inside=0)
        self.assertEqual(t.get(6).was, [])

    def test_a_wash_tick_never_passes_this_way(self):
        t = WashTracker(min_s=10)
        feed_at(t, range(0, 12), tid=1, box=BASIN_BOX)            # washed
        feed_at(t, [14], tid=2, box=DOOR_BOX, inside=0)           # someone far away, 2 s later
        self.assertEqual((t.get(2).was, t.state(t.get(2))), ([], NOT_WASHED))

    def test_deadline_backstop_finds_the_number_that_washed(self):
        t = appearing(reid=False)
        t.handover_s = 0                                          # no hand-over: rely on the backstop
        feed_at(t, [20, 21], tid=4, box=DOOR_BOX, inside=0)
        feed_at(t, range(23, 36), tid=6, box=BASIN_BOX)           # "came in" by appearing, washed
        self.assertEqual(t.state(t.get(6)), WASHED)
        self.assertEqual(t.due(200, {6}), [])
        self.assertEqual(t.get(4).washed_by, 6)


class CrowdTakeOver(unittest.TestCase):
    """21 Dec, 3-4 people at the basin: a lost woman's record went to the man beside her, and a third
    person was then "recognised" as the mix (P7)."""

    def test_a_record_taken_by_someone_else_is_split_off(self):
        t = WashTracker(min_s=10, entry_s=60)
        walk(t, 1, 0, [(BASIN_BOX, PURPLE)] * 5, seed=0, washing=True)   # P1 washing at the basin
        self.assertEqual(t.get(1).label, "P1")
        # P1 lost; a new number right there - taken over - but it's someone in a different shirt
        walk(t, 2, 6, [(BASIN_BOX, BLUE)] * 4, seed=20)
        r = t.get(2)
        self.assertNotEqual(r.label, "P1")                    # not P1
        self.assertIsNotNone(t.get(1))                        # P1's record is back, as it was
        self.assertEqual((t.get(1).label, t.get(1).look_n, t.get(1).best_s), ("P1", 5, 4.0))
        self.assertEqual(r.best_s, 0.0)                       # P1's wash time stays with P1
        self.assertTrue(any("split off" in x for x in t.take_decisions()))

    def test_the_same_person_keeps_the_record(self):
        t = WashTracker(min_s=10, entry_s=60)
        walk(t, 1, 0, [(BASIN_BOX, PURPLE)] * 5, seed=0, washing=True)
        walk(t, 2, 6, [(BASIN_BOX, PURPLE)] * 4, seed=20)     # renumbered, same shirt
        self.assertEqual(t.get(2).label, "P1")
        self.assertIsNone(t.get(1))

    def test_two_lost_people_equally_near_is_too_close_to_call(self):
        t = WashTracker(min_s=10, entry_s=60)
        a, b = (0.70, 0.25, 0.80, 0.90), (0.80, 0.25, 0.90, 0.90)
        for i in range(5):
            t.update(1, i, 0, 2, box=a, in_view={1, 2}, look=look_of(PURPLE, i))
            t.update(2, i, 0, 2, box=b, in_view={1, 2}, look=look_of(BLUE, 10 + i))
            t.session_start = None
        t.get(1).best_s = t.get(2).best_s = 3.0               # both had wash time: hand-over candidates
        t.update(3, 6, 0, 2, box=(0.75, 0.25, 0.85, 0.90), in_view={3}, look=look_of(PURPLE, 30))
        self.assertIsNotNone(t.get(1))
        self.assertIsNotNone(t.get(2))
        self.assertEqual(t.get(3).was, [])                    # started as itself
