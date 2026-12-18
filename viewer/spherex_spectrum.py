"""Background Mini-Spectrum job manager (standard-library viewer module).

The optional scientific pipeline lives in backend/spectrum_pipeline.py.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import math
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import spherex_live

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT.parent / "backend"
CONFIG_PATH = ROOT / "spectrum_config.json"
CACHE_DIR = ROOT / "spectrum_cache"
_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()
_running: set[str] = set()


class SpectrumError(Exception):
    pass


def _config() -> dict:
    return json.loads(CONFIG_PATH.read_text("utf-8"))


def _cache_key(ra: float, dec: float, radius: float, max_frames: int,
               detector: str, algorithm_version: str) -> str:
    raw = f"{algorithm_version}|{ra:.5f}|{dec:.5f}|{radius:.2f}|{max_frames}|{detector}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _cache_file(key: str) -> Path:
    CACHE_DIR.mkdir(exist_ok=True)
    return CACHE_DIR / f"{key}.json"


def _target_motion(ra: float, dec: float) -> tuple[str | None, float, float, float]:
    try:
        data = json.loads((ROOT / "sky" / "targets.json").read_text("utf-8"))
    except Exception:
        return None, 0.0, 0.0, 2026.87
    for target in data.get("targets", []):
        if math.hypot(target["ra"] - ra, target["dec"] - dec) < 0.2:
            epoch = float(data.get("epoch", 2026.87))
            dt = epoch - 2000.0
            cos_dec = max(1e-6, math.cos(math.radians(target["dec"])))
            pmra = (target["ra"] - target["ra2000"]) * cos_dec * 3600.0 / dt
            pmdec = (target["dec"] - target["dec2000"]) * 3600.0 / dt
            return target["id"], pmra, pmdec, epoch
    return None, 0.0, 0.0, 2026.87


def _load_backend():
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))
    try:
        return importlib.import_module("spectrum_pipeline")
    except Exception as exc:
        raise SpectrumError(
            "Optional Mini-Spectrum backend unavailable "
            f"(numpy/astropy may not be installed): {type(exc).__name__}: {exc}"
        ) from exc


def _write_cache(path: Path, payload: dict) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)


def _set_job(job_id: str, updates: dict) -> None:
    with _jobs_lock:
        job = _jobs.setdefault(job_id, {})
        job.update(updates)


def _process_job(job_id: str, ra: float, dec: float, radius: float,
                 max_frames: int, detector: str, cache_path: Path,
                 config: dict) -> None:
    try:
        backend = _load_backend()
        target_id, pmra, pmdec, epoch = _target_motion(ra, dec)
        rows = spherex_live.query_exposures(ra, dec, detector)
        if not rows:
            raise SpectrumError(f"No SPHEREx {detector} exposures found")
        picked, _ = spherex_live.pick_exposures(rows, max_frames)
        picked = picked[:max_frames]
        total = len(picked)
        _set_job(job_id, {"status": "processing", "processed": 0, "total": total})

        size_deg = (radius * 2 + 4 * spherex_live.PIXEL_SCALE) / 3600.0

        def work(exp):
            url = f"{exp['url']}?center={ra},{dec}&size={size_deg:.5f}"
            try:
                result = backend.process_frame(
                    url, ra, dec, float(exp["mjd"]), epoch, pmra, pmdec, config
                )
                result.update({
                    "mjd": exp["mjd"],
                    "obsid": exp["obsid"],
                    "collection": exp["collection"],
                    "visit": exp["visit"],
                    "detector": detector,
                })
                return result
            except Exception as exc:
                return {
                    "used": False,
                    "reason": f"{type(exc).__name__}: {exc}",
                    "mjd": exp["mjd"],
                    "obsid": exp["obsid"],
                    "collection": exp["collection"],
                    "visit": exp["visit"],
                    "detector": detector,
                }

        frames = []
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(work, exp) for exp in picked]
            for i, future in enumerate(futures, 1):
                frames.append(future.result())
                _set_job(job_id, {"processed": i, "total": total})

        payload = {
            "ok": True,
            "status": "ready",
            "source": "IRSA",
            "fetched_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "algorithm_version": config["algorithm_version"],
            "ra": ra,
            "dec": dec,
            "radius_arcsec": radius,
            "max_frames": max_frames,
            "detector": detector,
            "target_id": target_id,
            "frames": frames,
            "used_count": sum(1 for f in frames if f.get("used")),
            "wavelength_min_um": min(
                (f["wavelength_um"] for f in frames if f.get("wavelength_um") is not None),
                default=None,
            ),
            "wavelength_max_um": max(
                (f["wavelength_um"] for f in frames if f.get("wavelength_um") is not None),
                default=None,
            ),
        }
        _write_cache(cache_path, payload)
        _set_job(job_id, payload)
    except Exception as exc:
        payload = {
            "ok": False,
            "status": "error",
            "error": f"{type(exc).__name__}: {exc}",
            "processed": 0,
            "total": 0,
        }
        _set_job(job_id, payload)
    finally:
        with _jobs_lock:
            _running.discard(job_id)


def start_job(ra: float, dec: float, radius: float, max_frames: int,
              detector: str) -> dict:
    config = _config()
    radius = max(1.0, min(float(radius), 60.0))
    max_frames = max(1, min(int(max_frames), 40))
    detector = detector.upper()
    if detector not in spherex_live.DETECTORS:
        raise SpectrumError("detector must be D1-D6")
    key = _cache_key(ra, dec, radius, max_frames, detector,
                     config["algorithm_version"])
    cache_path = _cache_file(key)
    if cache_path.exists():
        payload = json.loads(cache_path.read_text("utf-8"))
        payload["source"] = "disk cache"
        payload["status"] = "ready"
        payload["job_id"] = key
        _set_job(key, payload)
        return payload

    with _jobs_lock:
        if key in _running:
            return {"ok": True, "job_id": key, "status": "processing",
                    "processed": _jobs.get(key, {}).get("processed", 0),
                    "total": _jobs.get(key, {}).get("total", 0)}
        _running.add(key)
    _set_job(key, {"ok": True, "job_id": key, "status": "queued",
                   "processed": 0, "total": 0})
    thread = threading.Thread(
        target=_process_job,
        args=(key, ra, dec, radius, max_frames, detector, cache_path, config),
        daemon=True,
    )
    thread.start()
    return {"ok": True, "job_id": key, "status": "queued",
            "processed": 0, "total": 0}


def get_job(job_id: str) -> dict:
    with _jobs_lock:
        payload = dict(_jobs.get(job_id, {}))
    if payload:
        return payload
    cache_path = CACHE_DIR / f"{job_id}.json"
    if cache_path.exists():
        payload = json.loads(cache_path.read_text("utf-8"))
        payload["source"] = "disk cache"
        payload["status"] = "ready"
        payload["job_id"] = job_id
        return payload
    return {"ok": False, "status": "error", "error": "unknown job_id"}
