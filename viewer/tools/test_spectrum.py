"""No-network unit tests for the optional Mini-Spectrum pipeline."""
import sys
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

BACKEND = Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(BACKEND))

import spectrum_pipeline as sp

VIEWER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(VIEWER))
import spherex_spectrum


class SpectrumPipelineTests(unittest.TestCase):
    def test_unit_conversion(self):
        value = sp.unit_conversion_mjy_sr_to_jy(6.15)
        self.assertAlmostEqual(value, 0.000889, places=6)

    def test_annulus_background_and_error(self):
        n = 64
        yy, xx = np.indices((n, n))
        rng = np.random.default_rng(7)
        image = np.full((n, n), 10.0)
        image += rng.normal(0.0, 0.2, (n, n))
        image[31, 31] = 100.0
        variance = np.full((n, n), 2.0)
        bad = np.zeros((n, n), dtype=bool)
        result = sp.aperture_photometry(
            image, variance, bad, 31.0, 31.0, 6.15,
            9.0, 12.0, 20.0, 3.0,
        )
        self.assertTrue(result["used"])
        self.assertAlmostEqual(result["background_mjy_sr"], 10.0, places=1)
        self.assertEqual(result["error_method"], "variance")
        self.assertGreater(result["flux"], 0)

    def test_bad_pixel_flags(self):
        flags = np.zeros((2, 2), dtype=np.uint32)
        flags[0, 0] = 1 << 1
        flags[0, 1] = 1 << 21
        header = {"MSKN0001": "OVERFLOW", "MSKN0021": "SOURCE"}
        bad = sp._bad_mask(flags, header)
        self.assertTrue(bad[0, 0])
        self.assertFalse(bad[0, 1])

    def test_variance_fallback(self):
        n = 64
        yy, xx = np.indices((n, n))
        rng = np.random.default_rng(11)
        image = np.full((n, n), 10.0)
        image += rng.normal(0.0, 0.2, (n, n))
        image[31, 31] = 100.0
        bad = np.zeros((n, n), dtype=bool)
        result = sp.aperture_photometry(
            image, None, bad, 31.0, 31.0, 6.15,
            9.0, 12.0, 20.0, 3.0,
        )
        self.assertEqual(result["error_method"], "annulus_std")
        self.assertGreater(result["flux_err"], 0)

    def test_gaussian_flux_recovery(self):
        n = 64
        yy, xx = np.indices((n, n))
        x0 = y0 = 31.0
        sigma = 0.8
        gaussian = 100.0 * np.exp(-((xx - x0) ** 2 + (yy - y0) ** 2) / (2 * sigma ** 2))
        image = 10.0 + gaussian
        variance = np.full((n, n), 0.25)
        bad = np.zeros((n, n), dtype=bool)
        result = sp.aperture_photometry(
            image, variance, bad, x0, y0, 6.15,
            9.0, 12.0, 20.0, 3.0,
        )
        yy, xx = np.indices((n, n))
        radius = np.hypot((xx - x0) * 6.15, (yy - y0) * 6.15)
        expected_mjy_sr = float(np.sum(gaussian[radius <= 9.0]))
        expected_jy = expected_mjy_sr * sp.unit_conversion_mjy_sr_to_jy(6.15)
        self.assertTrue(result["used"])
        self.assertLess(abs(result["flux"] - expected_jy) / expected_jy, 0.03)

    def test_proper_motion_at_mjd(self):
        ra0, dec0 = 269.446074, 4.770706
        ra, dec = sp.source_position_at_mjd(
            ra0, dec0, 2026.87, 10000.0, 0.0, 60908.98
        )
        dt = sp.mjd_to_year(60908.98) - 2026.87
        expected_ra = ra0 + 10000.0 * dt / (np.cos(np.radians(dec0)) * 3600000.0)
        self.assertAlmostEqual(ra, expected_ra, places=8)
        self.assertAlmostEqual(dec, dec0, places=8)


class SpectrumJobTests(unittest.TestCase):
    def test_all_main_targets_have_motion_metadata(self):
        targets = json.loads((VIEWER / "sky" / "targets.json").read_text("utf-8"))
        ids = []
        for target in targets["targets"]:
            target_id, pmra, pmdec, epoch = spherex_spectrum._target_motion(
                target["ra"], target["dec"]
            )
            ids.append(target_id)
            self.assertEqual(target_id, target["id"])
            self.assertTrue(np.isfinite(pmra))
            self.assertTrue(np.isfinite(pmdec))
            self.assertTrue(np.isfinite(epoch))
        self.assertEqual(ids, ["barnard", "wise0855", "epsindib", "rwaur", "rdra"])

    def test_cache_hit_is_ready_without_network(self):
        with tempfile.TemporaryDirectory() as temp:
            cache_dir = Path(temp)
            config = spherex_spectrum._config()
            key = spherex_spectrum._cache_key(
                248.16722, 66.755025, 9.0, 40, "D3", config["algorithm_version"]
            )
            payload = {
                "ok": True,
                "status": "ready",
                "source": "IRSA",
                "fetched_utc": "2026-12-18T00:00:00Z",
                "frames": [],
            }
            (cache_dir / f"{key}.json").write_text(json.dumps(payload), "utf-8")
            with patch.object(spherex_spectrum, "CACHE_DIR", cache_dir):
                result = spherex_spectrum.start_job(
                    248.16722, 66.755025, 9.0, 40, "D3"
                )
            self.assertEqual(result["status"], "ready")
            self.assertEqual(result["source"], "disk cache")
            self.assertEqual(result["job_id"], key)

    def test_unknown_job_is_clear_error(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(spherex_spectrum, "CACHE_DIR", Path(temp)):
                result = spherex_spectrum.get_job("missing")
        self.assertFalse(result["ok"])
        self.assertIn("unknown job_id", result["error"])


if __name__ == "__main__":
    unittest.main()
