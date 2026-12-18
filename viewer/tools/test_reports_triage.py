"""Standard-library tests for reports_store triage helpers."""
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import reports_store


class ReportsTriageTests(unittest.TestCase):
    def test_angular_distance(self):
        self.assertAlmostEqual(reports_store._angular_distance_arcsec(10, 20, 10, 20), 0, places=6)
        self.assertGreater(reports_store._angular_distance_arcsec(10, 20, 10.001, 20), 0)

    def test_labels(self):
        known = [{"source": "gaia", "status": "ok", "match": True}]
        possible = [{"source": "skybot", "status": "ok", "match": True}]
        unclear = [
            {"source": "gaia", "status": "ok", "match": False},
            {"source": "simbad", "status": "ok", "match": False},
            {"source": "skybot", "status": "ok", "match": False},
        ]
        unchecked = [
            {"source": "gaia", "status": "error", "error": "timeout"},
            {"source": "simbad", "status": "ok", "match": False},
            {"source": "skybot", "status": "error", "error": "timeout"},
        ]
        self.assertEqual(reports_store._triage_label(known), "known")
        self.assertEqual(reports_store._triage_label(possible), "possible")
        self.assertEqual(reports_store._triage_label(unclear), "unclear")
        self.assertEqual(reports_store._triage_label(unchecked), "unchecked")

    def test_skybot_parser(self):
        text = """# Num | Name | RA | DEC | Type | V | Offset
1 | 1 Ceres | 269.452 | 4.693 | Asteroid | 8.1 | 0
2 | 2 Pallas | 270.000 | 5.000 | Asteroid | 9.1 | 20
"""
        parsed = reports_store._parse_skybot_text(text, 269.452, 4.693, 3)
        self.assertTrue(parsed["match"])
        self.assertEqual(parsed["matches"][0]["name"], "1 Ceres")
        self.assertLessEqual(parsed["matches"][0]["offset_arcsec"], 3)

    def test_skybot_sexagesimal_parser(self):
        text = """# Num | Name | RA | DEC | Type
1 | Ceres | 17 57 48 | -07 14 31 | Asteroid
"""
        parsed = reports_store._parse_skybot_text(text, 269.45, -7.241944, 3)
        self.assertTrue(parsed["match"])

    def test_radius_configuration(self):
        old = os.environ.get("REPORT_TRIAGE_RADIUS_ARCSEC")
        try:
            os.environ["REPORT_TRIAGE_RADIUS_ARCSEC"] = "5"
            self.assertEqual(reports_store._triage_radius(), 5)
            os.environ["REPORT_TRIAGE_RADIUS_ARCSEC"] = "bad"
            self.assertEqual(reports_store._triage_radius(), 3)
        finally:
            if old is None:
                os.environ.pop("REPORT_TRIAGE_RADIUS_ARCSEC", None)
            else:
                os.environ["REPORT_TRIAGE_RADIUS_ARCSEC"] = old


if __name__ == "__main__":
    unittest.main()
