import unittest

from kitchen_ppe.backend.ppe.compliance import (MISSING, NOT_SEEN, UNKNOWN, WORN, Detection, ViolationTracker,
                                                assess_person, failing_items, item_of)
from kitchen_ppe.backend.ppe.regions import BodyParts, Pose, body_parts, head_box, hands, match_poses

from .posekit import make_pose

PERSON = (300.0, 100.0, 500.0, 700.0)   # 200 x 600 px, standing
# elbow then wrist; hands reach forward/down to a counter at about y=420
L = ((420.0, 330.0), (440.0, 420.0))
R = ((380.0, 330.0), (360.0, 420.0))


def parts(**kw) -> BodyParts:
    return body_parts(make_pose(PERSON, **kw))


class Regions(unittest.TestCase):
    def test_head_box_is_above_the_eyes_and_inside_the_person(self):
        hb = head_box(make_pose(PERSON))
        self.assertIsNotNone(hb)
        eye_y = 100 + 0.1 * 600
        self.assertLess((hb[1] + hb[3]) / 2, eye_y)          # centred above eye level (hair is above)
        self.assertAlmostEqual(hb[2] - hb[0], 0.9 * 100, 3)    # 0.9 x shoulder width (100 px)
        self.assertTrue(300 <= hb[0] and hb[2] <= 500)

    def test_no_face_no_head(self):
        self.assertIsNone(head_box(make_pose(PERSON, face=False)))

    def test_back_to_camera_head_inferred_from_shoulders(self):
        bp = body_parts(make_pose(PERSON, face=False))
        self.assertFalse(bp.head_seen)
        self.assertIsNotNone(bp.head)
        cx, cy = (bp.head[0] + bp.head[2]) / 2, (bp.head[1] + bp.head[3]) / 2
        self.assertAlmostEqual(cx, 400.0)              # above the shoulder midpoint
        self.assertLess(cy, 100 + 0.2 * 600)            # above shoulder level
        self.assertIsNone(body_parts(make_pose(PERSON, face=False, shoulders=False)).head)
        self.assertTrue(body_parts(make_pose(PERSON)).head_seen)

    def test_hand_is_past_the_wrist_along_the_forearm(self):
        hs = hands(make_pose(PERSON, left_hand=L))
        self.assertEqual([h.side for h in hs], ["left"])
        (ex, ey), (wx, wy) = L
        self.assertAlmostEqual(hs[0].point[0], wx + 0.35 * (wx - ex))
        self.assertAlmostEqual(hs[0].point[1], wy + 0.35 * (wy - ey))
        self.assertGreater(hs[0].box[2] - hs[0].box[0], 16)

    def test_hidden_hand_is_left_out_and_low_confidence_ignored(self):
        self.assertEqual(hands(make_pose(PERSON)), ())
        self.assertEqual(hands(make_pose(PERSON, left_hand=L, conf=0.2)), ())

    def test_match_poses_by_overlap(self):
        a, b = (0.0, 0.0, 100.0, 300.0), (400.0, 0.0, 500.0, 300.0)
        pa, pb = Pose(box=(5, 5, 100, 290), keypoints=[]), Pose(box=(390, 10, 505, 300), keypoints=[])
        far = Pose(box=(700, 0, 800, 300), keypoints=[])
        self.assertEqual(match_poses([a, b], [pb, far, pa]), [pa, pb])
        self.assertEqual(match_poses([a], [far]), [None])


class ClassNames(unittest.TestCase):
    def test_dataset_spellings(self):
        self.assertEqual(item_of("Glove"), ("gloves", False))
        self.assertEqual(item_of("no-glove"), ("gloves", True))
        self.assertEqual(item_of("No_Hairnet"), ("hairnet", True))
        self.assertEqual(item_of("cofia"), ("hairnet", False))
        self.assertEqual(item_of("guante"), ("gloves", False))
        self.assertIsNone(item_of("mask"))


class Hairnet(unittest.TestCase):
    def hb(self):
        return head_box(make_pose(PERSON))

    def test_worn(self):
        hb = self.hb()
        net = Detection("hairnet", 0.8, (hb[0], hb[1], hb[2], hb[1] + 30))
        a = assess_person(PERSON, parts(), [net], ["hairnet"])
        self.assertEqual(a.status["hairnet"], WORN)
        self.assertEqual(a.evidence, [net])

    def test_bare_head_detected(self):
        hb = self.hb()
        a = assess_person(PERSON, parts(), [Detection("no_hairnet", 0.7, hb)], ["hairnet"])
        self.assertEqual(a.status["hairnet"], MISSING)

    def test_stronger_evidence_wins(self):
        hb = self.hb()
        dets = [Detection("hairnet", 0.4, hb), Detection("no_hairnet", 0.9, hb)]
        self.assertEqual(assess_person(PERSON, parts(), dets, ["hairnet"]).status["hairnet"], MISSING)

    def test_neighbours_hairnet_does_not_count(self):
        a = assess_person(PERSON, parts(), [Detection("hairnet", 0.9, (600, 100, 680, 140))], ["hairnet"])
        self.assertEqual(a.status["hairnet"], NOT_SEEN)

    def test_visible_head_nothing_seen(self):
        self.assertEqual(assess_person(PERSON, parts(), [], ["hairnet"]).status["hairnet"], NOT_SEEN)

    def test_cant_tell_cases(self):
        # no pose -> fallback head region: absence is not evidence
        self.assertEqual(assess_person(PERSON, None, [], ["hairnet"]).status["hairnet"], UNKNOWN)
        # pose found the body but not the face
        self.assertEqual(assess_person(PERSON, parts(face=False), [], ["hairnet"]).status["hairnet"], UNKNOWN)
        # hidden behind someone else
        self.assertEqual(assess_person(PERSON, parts(), [], ["hairnet"], others=[(290, 90, 510, 600)]).status["hairnet"], UNKNOWN)
        # too small to judge
        small = (10, 10, 30, 60)
        self.assertEqual(assess_person(small, None, [], ["hairnet"]).status["hairnet"], UNKNOWN)
        # head cut off by the top of the frame
        top = (300.0, -60.0, 500.0, 540.0)
        self.assertEqual(assess_person(top, body_parts(make_pose(top)), [], ["hairnet"]).status["hairnet"], UNKNOWN)

    def test_back_view_needs_explicit_evidence(self):
        back = parts(face=False)
        self.assertEqual(assess_person(PERSON, back, [], ["hairnet"]).status["hairnet"], UNKNOWN)
        self.assertEqual(assess_person(PERSON, back, [Detection("no_hairnet", 0.7, back.head)], ["hairnet"]).status["hairnet"], MISSING)
        self.assertEqual(assess_person(PERSON, back, [Detection("hairnet", 0.7, back.head)], ["hairnet"]).status["hairnet"], WORN)

    def test_explicit_bare_head_counts_even_without_pose(self):
        dets = [Detection("no_hairnet", 0.8, (360, 90, 440, 150))]
        self.assertEqual(assess_person(PERSON, None, dets, ["hairnet"]).status["hairnet"], MISSING)


class Gloves(unittest.TestCase):
    def hand_boxes(self, **kw):
        return [h.box for h in parts(**kw).hands]

    def test_both_gloved(self):
        lb, rb = self.hand_boxes(left_hand=L, right_hand=R)
        a = assess_person(PERSON, parts(left_hand=L, right_hand=R), [Detection("glove", 0.8, lb), Detection("glove", 0.7, rb)], ["gloves"])
        self.assertEqual(a.status["gloves"], WORN)
        self.assertEqual(a.hands, [("left", WORN), ("right", WORN)])

    def test_one_bare_hand_is_a_violation(self):
        lb, rb = self.hand_boxes(left_hand=L, right_hand=R)
        a = assess_person(PERSON, parts(left_hand=L, right_hand=R), [Detection("glove", 0.8, lb), Detection("no_glove", 0.7, rb)], ["gloves"])
        self.assertEqual(a.status["gloves"], MISSING)
        self.assertEqual(a.hands, [("left", WORN), ("right", MISSING)])

    def test_no_detection_is_never_a_violation(self):
        a = assess_person(PERSON, parts(left_hand=L, right_hand=R), [], ["gloves"])
        self.assertEqual((a.status["gloves"], a.hands), (UNKNOWN, [("left", UNKNOWN), ("right", UNKNOWN)]))
        self.assertEqual(assess_person(PERSON, parts(), [], ["gloves"]).status["gloves"], UNKNOWN)  # hands hidden

    def test_glove_on_the_counter_is_not_on_the_hand(self):
        a = assess_person(PERSON, parts(left_hand=L), [Detection("glove", 0.9, (600, 400, 640, 440))], ["gloves"])
        self.assertEqual(a.status["gloves"], UNKNOWN)

    def test_fallback_region_without_pose(self):
        a = assess_person(PERSON, None, [Detection("no_gloves", 0.6, (480, 380, 520, 420))], ["gloves"])
        self.assertEqual(a.status["gloves"], MISSING)
        self.assertEqual(assess_person(PERSON, None, [], ["gloves"]).status["gloves"], UNKNOWN)


class Confirmation(unittest.TestCase):
    def test_failing_items(self):
        st = {"hairnet": NOT_SEEN, "gloves": UNKNOWN}
        self.assertEqual(failing_items(st), (["hairnet"], []))
        self.assertEqual(failing_items(st, absence_is_evidence=set()), ([], []))
        self.assertEqual(failing_items({"hairnet": WORN, "gloves": MISSING}), (["gloves"], ["hairnet"]))

    def test_confirm_after_n_and_cooldown(self):
        t = ViolationTracker(confirm_checks=3, cooldown_s=100)
        miss = {"hairnet": MISSING}
        self.assertEqual([t.update(1, miss, s) for s in (0, 1, 2, 3)], [[], [], ["hairnet"], []])
        self.assertEqual(t.update(1, miss, 102.5), ["hairnet"])  # cooldown over

    def test_unknown_neither_advances_nor_resets(self):
        t = ViolationTracker(confirm_checks=3)
        t.update(1, {"gloves": MISSING}, 0)
        t.update(1, {"gloves": UNKNOWN}, 1)
        t.update(1, {"gloves": MISSING}, 2)
        self.assertEqual(t.update(1, {"gloves": MISSING}, 3), ["gloves"])

    def test_wearing_it_resets_streak_and_ends_cooldown(self):
        t = ViolationTracker(confirm_checks=2, cooldown_s=1000)
        t.update(1, {"hairnet": MISSING}, 0)
        self.assertEqual(t.update(1, {"hairnet": MISSING}, 1), ["hairnet"])
        t.update(1, {"hairnet": WORN}, 2)
        t.update(1, {"hairnet": WORN}, 3)       # complied for 2 checks: next lapse is a new incident
        t.update(1, {"hairnet": MISSING}, 4)
        self.assertEqual(t.update(1, {"hairnet": MISSING}, 5), ["hairnet"])

    def test_prune(self):
        t = ViolationTracker(confirm_checks=3, stale_s=10)
        t.update(1, {"hairnet": MISSING}, 0)
        t.prune(20)
        self.assertEqual(t.streak(1, "hairnet"), 0)


if __name__ == "__main__":
    unittest.main()
