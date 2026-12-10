import json
import tempfile
import unittest
from pathlib import Path

from kitchen_ppe.backend.zones.geometry import band_points
from kitchen_ppe.backend.zones.resolver import ZoneResolver
from kitchen_ppe.backend.zones.store import ZoneError, ZoneStore, validate_requires

SQUARE = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
W, H = 1000, 1000


class Requires(unittest.TestCase):
    def test_normalised_order_and_case(self):
        self.assertEqual(validate_requires(["gloves", "Hairnet"]), ["hairnet", "gloves"])
        self.assertEqual(validate_requires("gloves, hairnet,gloves"), ["hairnet", "gloves"])
        self.assertEqual(validate_requires(None), [])
        self.assertEqual(validate_requires([]), [])

    def test_unknown_item_rejected(self):
        with self.assertRaises(ZoneError):
            validate_requires(["helmet"])


class Store(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "zones.json"
        self.store = ZoneStore(self.path)

    def test_add_persist_reload(self):
        z = self.store.add_zone("c1", "Kitchen floor", SQUARE, requires=["hairnet"])
        self.assertEqual(z.requires, ["hairnet"])
        again = ZoneStore(self.path).list_zones("c1")
        self.assertEqual([(x.name, x.requires) for x in again], [("Kitchen floor", ["hairnet"])])

    def test_duplicate_name_rejected_case_insensitive(self):
        self.store.add_zone("c1", "Prep", SQUARE)
        with self.assertRaises(ZoneError):
            self.store.add_zone("c1", "prep", SQUARE)
        self.store.add_zone("c2", "Prep", SQUARE)  # other camera is fine

    def test_bad_points(self):
        for pts in ([[0, 0], [1, 1]], [[0, 0], [1, 0], [2, 1]], [["a", 0], [1, 0], [1, 1]]):
            with self.assertRaises(ZoneError):
                self.store.add_zone("c1", "x", pts)

    def test_update_is_all_or_nothing(self):
        z = self.store.add_zone("c1", "Prep", SQUARE, requires=["gloves"])
        with self.assertRaises(ZoneError):
            self.store.update_zone(z.id, name="Renamed", requires=["helmet"])
        self.assertEqual(self.store.get_zone(z.id).name, "Prep")  # name not half-applied
        self.store.update_zone(z.id, requires=[])
        self.assertEqual(self.store.get_zone(z.id).requires, [])

    def test_delete(self):
        z = self.store.add_zone("c1", "Prep", SQUARE)
        self.store.delete_zone(z.id)
        self.assertEqual(self.store.list_zones(), [])
        with self.assertRaises(ZoneError):
            self.store.delete_zone(z.id)

    def test_corrupt_file_starts_empty(self):
        self.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(ZoneStore(self.path).list_zones(), [])
        self.path.write_text(json.dumps({"zones": [{"bogus": 1}]}), encoding="utf-8")
        self.assertEqual(ZoneStore(self.path).list_zones(), [])


class BandPoints(unittest.TestCase):
    def test_band_inside_box(self):
        pts = band_points((100, 200, 300, 600), W, H, 0.35, 0.75)
        self.assertEqual(len(pts), 15)
        for x, y in pts:
            self.assertTrue(0.1 <= x <= 0.3)
            self.assertTrue(0.34 <= y <= 0.5)  # 200 + 0.35*400 = 340 ... 200 + 0.75*400 = 500

    def test_zero_frame(self):
        self.assertEqual(band_points((0, 0, 1, 1), 0, 0, 0.3, 0.7), [])


class Resolver(unittest.TestCase):
    """Person box (400..600, 200..800): feet at (0.5, 0.8), hand band y 0.41..0.65."""
    PERSON = (400.0, 200.0, 600.0, 800.0)

    def setUp(self):
        self.store = ZoneStore(Path(tempfile.mkdtemp()) / "zones.json")
        self.res = ZoneResolver(self.store)

    def place(self, box=None):
        return self.res.placement("c1", box or self.PERSON, W, H)

    def test_hairnet_by_feet(self):
        self.store.add_zone("c1", "Floor", [[0, 0.7], [1, 0.7], [1, 1], [0, 1]], requires=["hairnet"])
        p = self.place()
        self.assertEqual((p.zones, p.requires), (("Floor",), ("hairnet",)))

    def test_hairnet_not_triggered_by_body_only(self):
        # the zone covers the chest, not the feet -> not standing in it
        self.store.add_zone("c1", "Wall", [[0, 0.3], [1, 0.3], [1, 0.6], [0, 0.6]], requires=["hairnet"])
        self.assertEqual(self.place().requires, ())

    def test_gloves_by_hands_over_table_while_feet_outside(self):
        # a table top to the person's right, at hand height; feet (y=0.8) are not in it
        self.store.add_zone("c1", "Salad prep", [[0.58, 0.45], [0.9, 0.45], [0.9, 0.6], [0.58, 0.6]], requires=["gloves"])
        p = self.place()
        self.assertEqual((p.zones, p.requires), (("Salad prep",), ("gloves",)))

    def test_gloves_not_triggered_by_feet_only(self):
        self.store.add_zone("c1", "Mat", [[0, 0.75], [1, 0.75], [1, 1], [0, 1]], requires=["gloves"])
        self.assertEqual(self.place().requires, ())

    def test_overlapping_zones_union(self):
        self.store.add_zone("c1", "Kitchen", SQUARE, requires=["hairnet"])
        self.store.add_zone("c1", "Prep", [[0.3, 0.4], [0.7, 0.4], [0.7, 0.6], [0.3, 0.6]], requires=["gloves"])
        p = self.place()
        self.assertEqual(p.zones, ("Kitchen", "Prep"))
        self.assertEqual(p.requires, ("hairnet", "gloves"))

    def test_plain_zone_is_tracked_but_requires_nothing(self):
        self.store.add_zone("c1", "Corridor", SQUARE)
        p = self.place()
        self.assertEqual((p.zones, p.requires), (("Corridor",), ()))

    def test_other_camera_ignored(self):
        self.store.add_zone("c2", "Kitchen", SQUARE, requires=["hairnet"])
        self.assertEqual(self.place().zones, ())


if __name__ == "__main__":
    unittest.main()
