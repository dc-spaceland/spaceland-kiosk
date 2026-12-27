"""HTTP integration checks; run where the application dependencies exist."""
import importlib.util
import unittest
from unittest.mock import patch

HAS_WEB_DEPS = all(importlib.util.find_spec(name) is not None
                   for name in ("flask", "psutil"))

@unittest.skipUnless(HAS_WEB_DEPS, "Flask and psutil are not installed")
class SetupRouteTests(unittest.TestCase):
    def setUp(self):
        import web
        from setup_navigation import NavigationTracker

        self.web = web
        self.now = 0.0
        self.tracker = NavigationTracker(lambda: self.now)
        replacement = patch.object(web, "setup_navigation", self.tracker)
        replacement.start()
        self.addCleanup(replacement.stop)
        self.client = web.app.test_client()

    def get(self, path, remote="127.0.0.1", scheme="http"):
        return self.client.get(path, base_url=f"{scheme}://127.0.0.1",
                               environ_overrides={"REMOTE_ADDR": remote})

    def test_untagged_setup_and_liveness_probe(self):
        token = "a" * 32
        response = self.get("/setup")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Spaceland Kiosk Setup", response.data)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(self.get("/setup?probe=" + token).status_code, 202)
        self.assertEqual(self.get("/setup?launch=" + token).status_code, 200)
        self.assertEqual(self.get("/setup?probe=" + token).status_code, 202)
        self.now = 8
        self.assertEqual(self.get("/setup?launch=" + token).status_code, 200)
        self.assertEqual(self.get("/setup?probe=" + token).status_code, 204)

    def test_probe_remains_loopback_only_and_validated(self):
        token = "b" * 32
        self.assertEqual(self.get("/setup?probe=invalid").status_code, 400)
        self.assertEqual(self.get("/setup?launch=" + token + "&probe=" + token).status_code, 400)
        self.assertEqual(self.get("/setup?probe=" + token, remote="192.0.2.2").status_code, 403)
        self.assertEqual(self.get("/setup?probe=" + token, remote="192.0.2.2",
                                  scheme="https").status_code, 404)


if __name__ == "__main__":
    unittest.main()
