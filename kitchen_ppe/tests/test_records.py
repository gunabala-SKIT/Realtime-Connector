import logging
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from kitchen_ppe.backend.api.routes import create_app
from kitchen_ppe.backend.cameras.runner import CameraRunner
from kitchen_ppe.backend.database.db import Database
from kitchen_ppe.backend.ppe.monitor import PPEMonitor
from kitchen_ppe.backend.ppe.tuning import Tuning
from kitchen_ppe.backend.records import store as store_module
from kitchen_ppe.backend.records.store import RecordStore
from kitchen_ppe.backend.violations.store import ViolationStore
from kitchen_ppe.backend.zones.resolver import ZoneResolver
from kitchen_ppe.backend.zones.store import ZoneStore

from .test_api import cam_cfg
from .test_ppe_monitor import cfg as ppe_cfg

log = logging.getLogger("test")
BODY = {"module": "cooking", "name": "Lunch batch", "status": "pending", "values": {"Probe ID|Sonda": "P1"}}


class Records(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = Database(self.tmp / "k.db")
        self.cfg = ppe_cfg()
        self.monitor = PPEMonitor(self.cfg, ZoneResolver(ZoneStore(self.tmp / "z.json")),
                                  ViolationStore(self.db, self.tmp / "s"), log)
        app = create_app(CameraRunner(cam_cfg(""), log), record_store=RecordStore(self.db, self.tmp / "files"),
                         tuning=Tuning(self.db, self.cfg, [self.monitor]), start_camera=False)
        self.c = TestClient(app)

    def tearDown(self):
        self.db.close()

    def add(self, **over):
        r = self.c.post("/api/records", json={**BODY, **over})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def patch(self, r, **over):
        body = {k: r[k] for k in ("name", "status", "values", "follow_up", "updated_at")}
        return self.c.patch(f"/api/records/{r['id']}", json={**body, **over})

    def test_add_list_summary(self):
        done, todo = self.add(status="compliant"), self.add()
        self.add(module="docs", status="verified")
        self.assertEqual(self.c.get("/api/records").json()[0]["id"], todo["id"])   # still needs someone: first
        self.assertEqual(self.c.get("/api/records?limit=1").json()[0]["values"], BODY["values"])
        s = self.c.get("/api/records/summary").json()
        self.assertEqual(s["cooking"], {"pending": 1, "compliant": 1, "attention": 0, "verified": 0})
        self.assertEqual((s["docs"]["verified"], s["pest"]["pending"]), (1, 0))
        self.assertIsNone(done["follow_up"])

    def test_bad_input(self):
        for over in ({"module": "x"}, {"status": "x"}, {"name": "   "}, {"values": {"a": "x" * 200_000}}):
            self.assertEqual(self.c.post("/api/records", json={**BODY, **over}).status_code, 400, str(over)[:60])
        self.assertEqual(self.c.get("/api/records").json(), [])

    def test_update_keeps_follow_up_and_refuses_stale(self):
        r = self.add(status="attention")
        r2 = self.patch(r, follow_up={"action": "Cook longer", "attempts": []})
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertEqual(r2.json()["follow_up"]["action"], "Cook longer")
        self.assertEqual(self.patch(r, name="Old copy").status_code, 409)
        self.assertEqual(self.c.get("/api/records").json()[0]["name"], "Lunch batch")
        self.assertEqual(self.patch({**r, "id": 999}).status_code, 404)

    def test_files(self):
        r = self.add(module="docs")
        url = f"/api/records/{r['id']}/file"
        self.assertEqual(self.c.get(url).status_code, 404)
        up = self.c.put(url, params={"name": "../../plan.pdf"}, content=b"%PDF-1")
        self.assertEqual(up.json()["file_name"], "plan.pdf")
        got = self.c.get(url)
        self.assertEqual((got.content, got.headers["content-type"]), (b"%PDF-1", "application/pdf"))
        self.assertTrue(got.headers["content-disposition"].startswith("inline"))
        self.assertEqual([p.parent for p in self.tmp.rglob("*") if p.is_file() and p.read_bytes() == b"%PDF-1"], [self.tmp / "files"])
        self.assertEqual(self.patch(r).status_code, 409)             # the upload was a change too
        self.assertEqual(self.patch(up.json()).json()["file_name"], "plan.pdf")
        for name in ("page.html", "pic.svg"):                        # could run script: download only
            self.c.put(url, params={"name": name}, content=b"<script>")
            h = self.c.get(url).headers
            self.assertTrue(h["content-disposition"].startswith("attachment"), name)
            self.assertEqual((h["content-type"], h["x-content-type-options"]), ("application/octet-stream", "nosniff"))
        self.assertEqual(self.c.put(url, params={"name": "a.txt"}, content=b"").status_code, 400)
        self.assertEqual(self.c.put("/api/records/99/file", params={"name": "a"}, content=b"x").status_code, 404)

    def test_file_size_limit(self):
        r = self.add()
        with mock.patch.object(store_module, "MAX_FILE_BYTES", 10), \
                mock.patch("kitchen_ppe.backend.api.records.MAX_FILE_BYTES", 10):
            self.assertEqual(self.c.put(f"/api/records/{r['id']}/file", params={"name": "a"}, content=b"x" * 11).status_code, 413)

    def menu(self, **over):
        return self.c.post("/api/menus", json={"name": "Fryer", "icon": "flame", "items": [
            {"label": "Oil clean"}, {"label": "Oil °C", "kind": "number", "min": 160, "max": 190}], **over})

    def test_own_menu_takes_records_until_removed(self):
        m = self.menu().json()
        self.assertEqual((m["items"][0]["kind"], m["items"][1]["max"], m["archived"]), ("check", 190.0, False))
        r = self.add(module=m["module"], status="compliant")
        self.assertEqual(self.c.get("/api/records/summary").json()[m["module"]]["compliant"], 1)
        gone = self.c.patch(f"/api/menus/{m['id']}", json={**m, "archived": True})
        self.assertEqual(gone.status_code, 200, gone.text)
        self.assertEqual(self.c.post("/api/records", json={**BODY, "module": m["module"]}).status_code, 400)
        self.assertEqual(self.c.get("/api/records").json()[0]["id"], r["id"])                    # history stays
        self.assertEqual(self.patch(r, name="Corrected").status_code, 200)
        self.assertEqual(self.c.patch(f"/api/menus/{m['id']}", json={**m, "name": "x"}).status_code, 409)   # stale copy
        self.assertEqual(self.menu().status_code, 200)                                           # the name is free again
        back = self.c.patch(f"/api/menus/{m['id']}", json={**gone.json(), "archived": False})
        self.assertEqual(back.status_code, 400)                                                  # ... and now taken

    def test_bad_menus(self):
        one = {"label": "A"}
        for over in ({"name": " "}, {"name": "x" * 61}, {"items": []}, {"items": [one] * 2}, {"items": [one, {"label": "a "}]},
                     {"items": [{"label": ""}]}, {"items": [{"label": "A", "kind": "x"}]},
                     {"items": [{"label": f"i{n}"} for n in range(41)]},
                     {"items": [{"label": "A", "kind": "number", "min": 5, "max": 1}]}):
            self.assertEqual(self.menu(**over).status_code, 400, str(over)[:60])
        self.assertEqual(self.menu(name="A|B").json()["name"], "A/B")
        self.assertEqual(self.menu(name="a/b").status_code, 400)
        self.assertEqual(len(self.c.get("/api/menus").json()), 1)
        self.assertEqual(self.c.patch("/api/menus/99", json={"name": "Z", "items": [one], "updated_at": 1}).status_code, 404)

    def test_settings_apply_now_and_after_restart(self):
        new = {"wash_min_s": 20, "wash_valid_s": 1800, "confirm_checks": 5, "hairnet_absence_counts": True}
        self.assertEqual(self.c.patch("/api/settings", json=new).json(), new)
        self.assertEqual(self.c.get("/api/settings").json(), new)
        m = self.monitor
        self.assertEqual((m.wash.min_s, m.wash.valid_s, m.tracker.confirm_checks, m.tracker.absence_is_evidence),
                         (20.0, 1800.0, 5, {"hairnet"}))
        again = ppe_cfg()
        Tuning(self.db, again)
        self.assertEqual((again.wash_min_s, again.confirm_checks, again.hairnet_absence_counts), (20, 5, True))

    def test_bad_settings_change_nothing(self):
        before = self.c.get("/api/settings").json()
        for bad in ({"confirm_checks": 0}, {"wash_min_s": 0}, {"confirm_checks": 4, "wash_min_s": 9999}):
            self.assertEqual(self.c.patch("/api/settings", json=bad).status_code, 400, bad)
        self.assertEqual(self.c.patch("/api/settings", json={"confirm_checks": True}).status_code, 422)
        self.assertEqual(self.c.get("/api/settings").json(), before)


if __name__ == "__main__":
    unittest.main()
