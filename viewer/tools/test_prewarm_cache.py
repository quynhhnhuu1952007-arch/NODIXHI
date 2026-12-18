"""Standard-library tests for the prewarm cache script."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prewarm_cache


class PrewarmCacheTests(unittest.TestCase):
    def test_prewarm_calls_each_main_target(self):
        calls = []

        def load_epochs(root, ra, dec, fov, detector, per_visit, refresh):
            calls.append((ra, dec, fov, detector, per_visit, refresh))
            return {"units": [{}], "seconds": 1, "source": "IRSA"}

        with patch.object(prewarm_cache.spherex_live, "load_epochs", side_effect=load_epochs):
            code = prewarm_cache.main()

        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 5)
        self.assertEqual([c[3] for c in calls], ["D2", "D6", "D2", "D2", "D3"])
        self.assertTrue(all(c[4] == 6 and c[5] is True for c in calls))


if __name__ == "__main__":
    unittest.main()
