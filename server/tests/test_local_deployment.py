"""A local simulation must not adopt unclassified records or fake network health."""
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from app.deployment import check_volume, identity
from app.main import create_app
from app.state import TelemetryService


class LocalDeploymentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "data" / "warehouse.sqlite3"
        env = patch.dict(os.environ, {"DEMO_MODE":"true", "WAREHOUSE_SCENE":"local-demo",
                                       "WAREHOUSE_INSTANCE":"a"*32})
        env.start()
        self.addCleanup(env.stop)

    def test_profile_and_origin_survive_restart_without_migration(self):
        with patch("app.state.migrate_database", side_effect=AssertionError("must not migrate")):
            for _ in range(2):
                check_volume(self.path, identity())
                store = TelemetryService(self.path, current_only=True)
                try:
                    client = create_app(store).test_client()
                    status = client.get("/api/status").get_json()
                    self.assertEqual(status["scene"], "local-demo")
                    self.assertTrue(status["demo_mode"])
                    self.assertEqual(status["instance_id"], "a"*32)
                    self.assertEqual(status["data_status"], "awaiting_data")
                    self.assertEqual(set(client.get("/api/health").get_json()["components"]),
                                     {"broker", "telemetry", "storage"})
                    self.assertIn("本机模拟", client.get("/").get_data(as_text=True))
                finally:
                    store.close()

    def test_another_simulation_and_legacy_mode_cannot_adopt_the_volume(self):
        check_volume(self.path, identity())
        for point in (dict(scene="local-demo", instance_id="b"*32), dict(scene="legacy")):
            with self.assertRaises(ValueError):
                check_volume(self.path, point)
        check_volume(self.path, identity())
        with patch.dict(os.environ, DEMO_MODE="false"), self.assertRaises(ValueError):
            identity()
        with patch.dict(os.environ, WAREHOUSE_INSTANCE=""), self.assertRaises(ValueError):
            identity()

    def test_nonempty_unlabelled_directory_refused_before_opening_data(self):
        self.path.parent.mkdir()
        self.path.write_bytes(b"unclassified")
        with self.assertRaises(ValueError):
            check_volume(self.path, identity())
        self.assertEqual(self.path.read_bytes(), b"unclassified")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_local_mode_does_not_adapt_an_incompatible_schema(self):
        check_volume(self.path, identity())
        db = sqlite3.connect(self.path)
        db.execute("CREATE TABLE unrelated (value INTEGER)")
        db.close()
        with self.assertRaises(ValueError):
            TelemetryService(self.path, current_only=True)
        db = sqlite3.connect(self.path)
        try:
            self.assertEqual(list(db.execute("SELECT name FROM sqlite_master WHERE type='table'")),
                             [("unrelated",)])
        finally:
            db.close()
