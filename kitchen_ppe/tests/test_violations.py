import tempfile
import unittest
from pathlib import Path

from kitchen_ppe.backend.database.db import Database
from kitchen_ppe.backend.violations.store import ViolationError, ViolationStore, start_of_today


class Violations(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.db = Database(tmp / "k.db")
        self.store = ViolationStore(self.db, tmp / "snaps")

    def tearDown(self):
        self.db.close()

    def test_record_orders_items_and_rejects_empty(self):
        v = self.store.record(camera_id="c1", track_id=4, zone="Prep", items=["gloves", "hairnet"])
        self.assertEqual(v.items, ("hairnet", "gloves"))
        self.assertEqual(v.status, "open")
        with self.assertRaises(ViolationError):
            self.store.record(camera_id="c1", track_id=4, zone=None, items=["helmet"])

    def test_snapshot_written_and_found(self):
        v = self.store.record(camera_id="c1", track_id=None, zone=None, items=["hairnet"], snapshot_jpeg=b"\xff\xd8jpeg")
        path = self.store.snapshot_path(v.id)
        self.assertIsNotNone(path)
        self.assertEqual(path.read_bytes(), b"\xff\xd8jpeg")
        v2 = self.store.record(camera_id="c1", track_id=1, zone=None, items=["hairnet"])
        self.assertIsNone(self.store.snapshot_path(v2.id))
        self.assertIsNone(self.store.snapshot_path(999))

    def test_filters(self):
        self.store.record(camera_id="c1", track_id=1, zone="A", items=["hairnet"], now=1000.0)
        self.store.record(camera_id="c1", track_id=2, zone="B", items=["gloves"], now=2000.0)
        b = self.store.record(camera_id="c1", track_id=3, zone="B", items=["hairnet", "gloves"], now=3000.0)
        self.store.set_status(b.id, "false_alarm")
        self.assertEqual([v.track_id for v in self.store.list()], [3, 2, 1])  # newest first
        self.assertEqual([v.track_id for v in self.store.list(item="gloves")], [3, 2])
        self.assertEqual([v.track_id for v in self.store.list(status="false_alarm")], [3])
        self.assertEqual([v.track_id for v in self.store.list(since_ts=1500.0)], [3, 2])
        with self.assertRaises(ViolationError):
            self.store.list(status="nope")

    def test_status_changes(self):
        v = self.store.record(camera_id="c1", track_id=1, zone=None, items=["hairnet"], now=10.0)
        v2 = self.store.set_status(v.id, "ack", now=20.0)
        self.assertEqual((v2.status, v2.updated_at, v2.created_at), ("ack", 20.0, 10.0))
        with self.assertRaises(ViolationError):
            self.store.set_status(v.id, "deleted")
        with self.assertRaises(ViolationError):
            self.store.set_status(12345, "closed")

    def test_summary(self):
        self.store.record(camera_id="c1", track_id=1, zone=None, items=["hairnet"])
        v = self.store.record(camera_id="c1", track_id=2, zone=None, items=["hairnet", "gloves"])
        self.store.set_status(v.id, "closed")
        self.store.record(camera_id="c1", track_id=3, zone=None, items=["gloves"], now=start_of_today() - 60)
        s = self.store.summary(since_ts=start_of_today())
        self.assertEqual(s["total"], 2)
        self.assertEqual(s["by_status"], {"open": 1, "ack": 0, "closed": 1, "false_alarm": 0})
        self.assertEqual(s["by_item"], {"hairnet": 2, "gloves": 1, "hand_wash": 0})
        self.assertEqual(self.store.summary()["total"], 3)


if __name__ == "__main__":
    unittest.main()
