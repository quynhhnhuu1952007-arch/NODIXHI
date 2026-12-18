"""Standard-library tests for report storage fallback and Supabase configuration."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import reports_store


PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="


def report_body():
    return json.dumps({
        "reporter": {"name": "Test", "contact": "test@example.com"},
        "consent": True,
        "note": "test",
        "field": {"ra": 269.452, "dec": 4.693, "fov": 120, "band": "D2", "mission": "SPHEREx", "unit": "MJy/sr"},
        "window": {"start": "2026-12-18", "end": "2026-12-18"},
        "marks": [{"ra": 269.452, "dec": 4.693, "t": 2026.0, "date": "2026-12-18", "k": 0, "r": 0, "radius": 0}],
        "images": {"snapshot": PNG},
    }).encode("utf-8")


class ReportsStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "viewer"
        self.root.mkdir()
        self.env = patch.dict(os.environ, {
            "REPORTS_DIR": str(Path(self.temp.name) / "reports"),
            "DATABASE_URL": "",
            "SUPABASE_URL": "",
            "SUPABASE_SERVICE_ROLE_KEY": "",
        }, clear=False)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def test_supabase_config_from_database_url(self):
        with patch.dict(os.environ, {
            "DATABASE_URL": "postgresql://postgres:pw@db.demo.supabase.co:5432/postgres",
            "SUPABASE_SERVICE_ROLE_KEY": "test-key",
        }, clear=False):
            os.environ.pop("SUPABASE_URL", None)
            self.assertEqual(reports_store._supabase_config(), ("https://demo.supabase.co", "test-key"))

    def test_local_storage_without_database_url(self):
        os.environ.pop("DATABASE_URL", None)
        with patch.object(reports_store, "start_triage"):
            result = reports_store.save_report(self.root, report_body(), "test-local")
        self.assertEqual(result["storage"], "local")
        report = json.loads((reports_store.store_dir(self.root) / result["id"] / "report.json").read_text())
        self.assertEqual(report["storage"], "local")

    def test_database_failure_falls_back_to_local(self):
        os.environ["DATABASE_URL"] = "postgresql://postgres:pw@db.demo.supabase.co:5432/postgres"
        os.environ["SUPABASE_URL"] = "https://demo.supabase.co"
        os.environ["SUPABASE_SERVICE_ROLE_KEY"] = "test-key"
        with patch.object(reports_store, "_supabase_save_report", side_effect=RuntimeError("offline")), \
             patch.object(reports_store, "start_triage"):
            result = reports_store.save_report(self.root, report_body(), "test-fallback")
        self.assertEqual(result["storage"], "local_fallback")
        report = json.loads((reports_store.store_dir(self.root) / result["id"] / "report.json").read_text())
        self.assertEqual(report["storage"], "local_fallback")
        self.assertIn("RuntimeError: offline", report["storage_error"])

    def test_database_success_does_not_write_local_file(self):
        os.environ["DATABASE_URL"] = "postgresql://postgres:pw@db.demo.supabase.co:5432/postgres"
        os.environ["SUPABASE_URL"] = "https://demo.supabase.co"
        os.environ["SUPABASE_SERVICE_ROLE_KEY"] = "test-key"
        with patch.object(reports_store, "_supabase_save_report"), \
             patch.object(reports_store, "start_triage"):
            result = reports_store.save_report(self.root, report_body(), "test-database")
        self.assertEqual(result["storage"], "database")
        self.assertFalse((reports_store.store_dir(self.root) / result["id"]).exists())


if __name__ == "__main__":
    unittest.main()
