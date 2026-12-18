"""Prewarm real SPHEREx data for the five main targets.

Run from any directory:
  python viewer/tools/prewarm_cache.py

Cache files are written to viewer/spherex_cache/ (the same directory used by spherex_live.py).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

VIEWER_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(VIEWER_ROOT))

import spherex_live


def main() -> int:
    targets = json.loads((VIEWER_ROOT / "sky" / "targets.json").read_text("utf-8")).get("targets", [])
    failures = []
    for target in targets:
        target_id = target.get("id", "")
        detector = str(target.get("band", "")).upper().replace("SD", "D")
        if detector not in spherex_live.DETECTORS:
            failures.append(f"{target_id}: unsupported band {detector}")
            continue
        try:
            data = spherex_live.load_epochs(
                VIEWER_ROOT,
                float(target["ra"]),
                float(target["dec"]),
                float(target.get("fov", 120)),
                detector,
                per_visit=6,
                refresh=True,
            )
            print(f"PREWARM {target_id}: {len(data['units'])} frames, {data['seconds']}s, "
                  f"{data['source']}")
        except Exception as exc:
            failures.append(f"{target_id}: {type(exc).__name__}: {exc}")
            print(f"FAILED {target_id}: {type(exc).__name__}: {exc}", file=sys.stderr)
    if failures:
        print(f"PREWARM incomplete ({len(failures)} failures)", file=sys.stderr)
        return 1
    print(f"PREWARM complete: {len(targets)} targets")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
