import logging
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from kitchen_ppe.backend.api.routes import create_app
from kitchen_ppe.backend.cameras.runner import CameraRunner

from .test_api import cam_cfg


class Frontend(unittest.TestCase):
    def setUp(self):
        self.ui = Path(tempfile.mkdtemp()) / "dist"
        self.c = TestClient(create_app(CameraRunner(cam_cfg(""), logging.getLogger("test")), start_camera=False, ui_dir=self.ui))

    def test_says_how_to_build_until_it_is_built(self):
        r = self.c.get("/")
        self.assertEqual(r.status_code, 503)
        self.assertIn("npm run build", r.text)
        self.assertEqual(self.c.get("/api/cameras").status_code, 200)   # the backend itself works without it

    def test_serves_the_build(self):
        (self.ui / "assets").mkdir(parents=True)
        (self.ui / "index.html").write_text("<p>UI</p>")
        (self.ui / "assets" / "index-1.js").write_text("1")
        r = self.c.get("/")
        self.assertEqual((r.status_code, r.text, r.headers["cache-control"]), (200, "<p>UI</p>", "no-cache"))
        self.assertIn("javascript", self.c.get("/assets/index-1.js").headers["content-type"])
        self.assertEqual(self.c.get("/assets/../index.html").status_code, 404)
        self.assertEqual(self.c.get("/assets/%2e%2e/index.html").status_code, 404)
        for old in ("/dashboard", "/zones?camera=x"):
            self.assertEqual(self.c.get(old, follow_redirects=False).headers["location"], "/")
        self.assertEqual(self.c.get("/api/nothing").status_code, 404)


if __name__ == "__main__":
    unittest.main()
