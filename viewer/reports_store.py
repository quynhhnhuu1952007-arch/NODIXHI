"""
Mover reports sent from the viewer ("I found a new star") are stored here, for the project admin to review.

    <store>/<id>/report.json   the form (reporter, field, marks, per-frame measurements, motion)
    <store>/<id>/snapshot.jpg  the picture the user marked
    <store>/<id>/evidence.png  crops around the mark from several frames

The report folder is git-ignored and never served as static files; the admin reads it through /api/admin/* with a token
(environment variable ADMIN_TOKEN) or, if no token is set, only from this computer (loopback). A background triage
checks Gaia, SIMBAD and SkyBoT with urllib; failures are stored as evidence and never block report submission.
Standard library only.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
import math
import re
import secrets
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

MAX_BODY = 6_000_000            # bytes of JSON accepted per report
MAX_IMAGE = 2_500_000           # bytes per decoded image
PER_IP_PER_HOUR = 8
GLOBAL_PER_HOUR = 200
TRIAGE_TIMEOUT_SECONDS = 10
TRIAGE_RADIUS_ARCSEC = 3.0
GAIA_TAP_URL = "https://gea.esac.esa.int/tap-server/tap/sync"
SIMBAD_TAP_URL = "https://simbad.cds.unistra.fr/simbad/sim-tap/sync"
SKYBOT_URL = "https://vo.imcce.fr/webservices/skybot/skybotconesearch_query.php"
USER_AGENT = "spherex-planet-x-viewer/1.0 (python urllib)"
SUPABASE_URL_ENV = "SUPABASE_URL"
SUPABASE_KEY_ENV = "SUPABASE_SERVICE_ROLE_KEY"
_lock = threading.Lock()
_hits: dict[str, list[float]] = {}
_all: list[float] = []
_triage_lock = threading.Lock()
_triage_running: set[str] = set()


class ReportError(Exception):
    pass


def _clean(s, limit: int) -> str:
    s = "" if s is None else str(s)
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", s).strip()
    return s[:limit]


def _num(v, lo: float, hi: float, name: str) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ReportError(f"{name} must be a number")
    if not math.isfinite(x) or x < lo or x > hi:
        raise ReportError(f"{name} is out of range")
    return x


def _image(data_url, kinds: tuple[str, ...]) -> tuple[bytes, str]:
    m = re.match(r"^data:image/(png|jpeg);base64,([A-Za-z0-9+/=\s]+)$", data_url or "")
    if not m or m.group(1) not in kinds:
        raise ReportError("image must be a PNG or JPEG data URL")
    raw = base64.b64decode(m.group(2), validate=False)
    if len(raw) > MAX_IMAGE:
        raise ReportError("image is too large")
    ok = raw.startswith(b"\x89PNG\r\n\x1a\n") if m.group(1) == "png" else raw.startswith(b"\xff\xd8\xff")
    if not ok:
        raise ReportError("image bytes do not match their type")
    return raw, "png" if m.group(1) == "png" else "jpg"


def _rate_ok(ip: str) -> bool:
    now = time.time()
    with _lock:
        mine = [t for t in _hits.get(ip, []) if now - t < 3600]
        _all[:] = [t for t in _all if now - t < 3600]
        if len(mine) >= PER_IP_PER_HOUR or len(_all) >= GLOBAL_PER_HOUR:
            _hits[ip] = mine
            return False
        mine.append(now); _all.append(now); _hits[ip] = mine
        return True


def store_dir(root: Path) -> Path:
    """Where reports live: env REPORTS_DIR, else <repo>/reports, which is NOT inside the folder the web server serves
    (names and contacts must never be reachable as static files, on case-insensitive disks included)."""
    env = os.environ.get("REPORTS_DIR")
    return Path(env).expanduser().resolve() if env else root.resolve().parent / "reports"


def _durable_enabled() -> bool:
    return bool(os.environ.get("DATABASE_URL"))


def _supabase_config() -> tuple[str, str]:
    url = os.environ.get(SUPABASE_URL_ENV, "").strip().rstrip("/")
    if not url:
        database_url = os.environ.get("DATABASE_URL", "")
        host = urllib.parse.urlsplit(database_url).hostname or ""
        prefix = "db."
        suffix = ".supabase.co"
        if host.startswith(prefix) and host.endswith(suffix):
            url = f"https://{host[len(prefix):-len(suffix)]}.supabase.co"
    key = os.environ.get(SUPABASE_KEY_ENV, "").strip()
    if not url or not key:
        raise ReportError("durable storage requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY")
    return url, key


def _supabase_headers(key: str, json_body: bool = False) -> dict[str, str]:
    headers = {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "User-Agent": USER_AGENT,
    }
    if json_body:
        headers["Content-Type"] = "application/json"
    return headers


def _supabase_request(method: str, path: str, payload=None, headers=None, timeout: float = 10.0):
    url, key = _supabase_config()
    req_headers = _supabase_headers(key)
    if headers:
        req_headers.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url + path, data=data, headers=req_headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read()


def _supabase_request_json(method: str, path: str, payload=None, headers=None) -> dict | list:
    raw = _supabase_request(method, path, payload, headers)
    return json.loads(raw.decode("utf-8")) if raw else []


def _supabase_upload(rid: str, name: str, ext: str, data: bytes, mime: str) -> None:
    url, key = _supabase_config()
    path = f"/storage/v1/object/report-images/{rid}/{name}.{ext}"
    headers = _supabase_headers(key)
    headers.update({
        "Content-Type": mime,
        "x-upsert": "true",
    })
    req = urllib.request.Request(url + path, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=10) as response:
        if response.status not in (200, 201):
            raise ReportError(f"Supabase Storage returned HTTP {response.status}")


def _supabase_insert_report(rid: str, report: dict) -> None:
    payload = {
        "id": rid,
        "received_utc": report["received_utc"],
        "report_json": report,
        "triage_json": report.get("triage") or {},
    }
    _supabase_request_json(
        "POST", "/rest/v1/reports",
        payload,
        {"Prefer": "return=minimal"},
    )


def _supabase_save_report(rid: str, report: dict, images: dict[str, tuple[bytes, str]]) -> None:
    for name, (data, ext) in images.items():
        mime = "image/png" if ext == "png" else "image/jpeg"
        _supabase_upload(rid, name, ext, data, mime)
    _supabase_insert_report(rid, report)


def _supabase_list_reports() -> list[dict]:
    query = urllib.parse.urlencode({
        "select": "id,received_utc,report_json,triage_json",
        "order": "received_utc.desc",
    })
    rows = _supabase_request_json("GET", f"/rest/v1/reports?{query}")
    out = []
    for row in rows:
        report = row.get("report_json")
        if not isinstance(report, dict):
            continue
        report = {**report, "triage": row.get("triage_json") or report.get("triage") or {}}
        out.append(report)
    return out


def _supabase_load_report(rid: str) -> dict:
    query = urllib.parse.urlencode({"id": f"eq.{rid}", "select": "report_json,triage_json"})
    rows = _supabase_request_json("GET", f"/rest/v1/reports?{query}")
    if not rows:
        raise ReportError("report not found in durable storage")
    report = rows[0].get("report_json")
    if not isinstance(report, dict):
        raise ReportError("durable report is invalid")
    return {**report, "triage": rows[0].get("triage_json") or report.get("triage") or {}}


def _supabase_write_triage(rid: str, triage: dict) -> None:
    query = urllib.parse.urlencode({"id": f"eq.{rid}"})
    _supabase_request_json(
        "PATCH", f"/rest/v1/reports?{query}",
        {"triage_json": triage},
        {"Prefer": "return=minimal"},
    )


def _supabase_read_image(rid: str, name: str) -> tuple[bytes, str] | None:
    report = _supabase_load_report(rid)
    file_name = (report.get("files") or {}).get(name)
    if not file_name:
        return None
    url, key = _supabase_config()
    path = f"/storage/v1/object/report-images/{rid}/{file_name}"
    req = urllib.request.Request(url + path, headers=_supabase_headers(key), method="GET")
    with urllib.request.urlopen(req, timeout=10) as response:
        data = response.read()
    mime = "image/png" if file_name.endswith(".png") else "image/jpeg"
    return data, mime


def _triage_radius() -> float:
    try:
        radius = float(os.environ.get("REPORT_TRIAGE_RADIUS_ARCSEC", TRIAGE_RADIUS_ARCSEC))
    except ValueError:
        radius = TRIAGE_RADIUS_ARCSEC
    return max(0.1, min(radius, 30.0))


def _angular_distance_arcsec(ra1: float, dec1: float, ra2: float, dec2: float) -> float:
    a1, d1, a2, d2 = (math.radians(x) for x in (ra1, dec1, ra2, dec2))
    da = (a2 - a1 + math.pi) % (2 * math.pi) - math.pi
    x = math.sin((d2 - d1) / 2) ** 2 + math.cos(d1) * math.cos(d2) * math.sin(da / 2) ** 2
    return 2 * math.asin(min(1.0, math.sqrt(max(0.0, x)))) * 180 / math.pi * 3600


def _tap_json(url: str, query: str) -> dict:
    data = urllib.parse.urlencode({
        "REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "json", "QUERY": query,
    }).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=TRIAGE_TIMEOUT_SECONDS) as response:
        return json.loads(response.read().decode("utf-8"))


def _gaia_check(ra: float, dec: float, radius_arcsec: float) -> dict:
    radius_deg = radius_arcsec / 3600.0
    query = f"""
    SELECT TOP 5 source_id, ra, dec, pmra, pmdec, phot_g_mean_mag
    FROM gaiadr3.gaia_source
    WHERE 1=CONTAINS(POINT('ICRS', ra, dec), CIRCLE('ICRS', {ra:.6f}, {dec:.6f}, {radius_deg:.8f}))
    """
    payload = _tap_json(GAIA_TAP_URL, query)
    rows = payload.get("data") or []
    matches = []
    for row in rows:
        if len(row) < 6:
            continue
        try:
            s_ra, s_dec = float(row[1]), float(row[2])
            offset = _angular_distance_arcsec(ra, dec, s_ra, s_dec)
            pmra = float(row[3]) if row[3] is not None else None
            pmdec = float(row[4]) if row[4] is not None else None
            matches.append({
                "source_id": str(row[0]), "ra": s_ra, "dec": s_dec,
                "offset_arcsec": round(offset, 3),
                "pmra_mas_yr": pmra, "pmdec_mas_yr": pmdec,
                "motion_mas_yr": round(math.hypot(pmra or 0.0, pmdec or 0.0), 3),
                "mag_g": float(row[5]) if row[5] is not None else None,
            })
        except (TypeError, ValueError):
            continue
    matches.sort(key=lambda x: x["offset_arcsec"])
    return {"source": "gaia", "status": "ok", "match": bool(matches), "matches": matches}


def _simbad_check(ra: float, dec: float, radius_arcsec: float) -> dict:
    radius_deg = radius_arcsec / 3600.0
    query = f"""
    SELECT TOP 10 main_id, ra, dec, otype
    FROM basic
    WHERE 1=CONTAINS(POINT('ICRS', ra, dec), CIRCLE('ICRS', {ra:.6f}, {dec:.6f}, {radius_deg:.8f}))
    """
    payload = _tap_json(SIMBAD_TAP_URL, query)
    rows = payload.get("data") or []
    matches = []
    for row in rows:
        if len(row) < 4:
            continue
        try:
            s_ra, s_dec = float(row[1]), float(row[2])
            matches.append({
                "main_id": str(row[0]), "ra": s_ra, "dec": s_dec,
                "offset_arcsec": round(_angular_distance_arcsec(ra, dec, s_ra, s_dec), 3),
                "otype": str(row[3]) if row[3] is not None else "",
            })
        except (TypeError, ValueError):
            continue
    matches.sort(key=lambda x: x["offset_arcsec"])
    return {"source": "simbad", "status": "ok", "match": bool(matches), "matches": matches}


def _parse_angle(value: str, is_ra: bool = False) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    parts = re.split(r"[:\s]+", str(value).strip())
    if len(parts) < 3:
        return None
    try:
        sign = -1.0 if parts[0].startswith("-") else 1.0
        a, b, c = abs(float(parts[0])), float(parts[1]), float(parts[2])
        result = sign * (a + b / 60.0 + c / 3600.0)
        return result * 15.0 if is_ra else result
    except (TypeError, ValueError):
        return None


def _parse_skybot_text(text: str, ra: float, dec: float, radius_arcsec: float) -> dict:
    header = None
    matches = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            fields = [x.strip() for x in stripped.lstrip("#").split("|")]
            upper = [x.upper() for x in fields]
            if "RA" in upper and "DEC" in upper:
                header = fields
            continue
        fields = [x.strip() for x in stripped.split("|")]
        if header:
            upper = [x.upper() for x in header]
            try:
                ra_i, dec_i = upper.index("RA"), upper.index("DEC")
                name_i = upper.index("NAME") if "NAME" in upper else 1
                type_i = upper.index("TYPE") if "TYPE" in upper else 4
            except (ValueError, IndexError):
                continue
        elif len(fields) >= 5:
            ra_i, dec_i, name_i, type_i = 2, 3, 1, 4
        else:
            continue
        if max(ra_i, dec_i, name_i, type_i) >= len(fields):
            continue
        s_ra, s_dec = _parse_angle(fields[ra_i], is_ra=True), _parse_angle(fields[dec_i])
        if s_ra is None or s_dec is None:
            continue
        offset = _angular_distance_arcsec(ra, dec, s_ra, s_dec)
        if offset <= radius_arcsec:
            matches.append({
                "name": fields[name_i], "type": fields[type_i],
                "ra": s_ra, "dec": s_dec, "offset_arcsec": round(offset, 3),
            })
    matches.sort(key=lambda x: x["offset_arcsec"])
    return {"source": "skybot", "status": "ok", "match": bool(matches), "matches": matches}


def _skybot_check(ra: float, dec: float, radius_arcsec: float, date: str) -> dict:
    params = {
        "-ep": date, "-ra": f"{ra:.6f}", "-dec": f"{dec:.6f}",
        "-rd": f"{radius_arcsec / 3600.0:.8f}", "-mime": "text", "-out": "basic",
    }
    url = SKYBOT_URL + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=TRIAGE_TIMEOUT_SECONDS) as response:
        text = response.read().decode("utf-8", "replace")
    return _parse_skybot_text(text, ra, dec, radius_arcsec)


def _safe_check(source: str, fn) -> dict:
    try:
        return fn()
    except Exception as exc:
        return {"source": source, "status": "error", "error": f"{type(exc).__name__}: {exc}"}


def _triage_label(evidence: list[dict]) -> str:
    known = any(x["source"] in ("gaia", "simbad") and x.get("match") for x in evidence)
    possible = any(x["source"] == "skybot" and x.get("match") for x in evidence)
    if known:
        return "known"
    if possible:
        return "possible"
    if evidence and all(x.get("status") == "ok" for x in evidence):
        return "unclear"
    return "unchecked"


def _observation_date(mark: dict, report: dict) -> str:
    date = mark.get("date") or (report.get("window") or {}).get("start") or ""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        return date + "T12:00:00"
    return date


def _triage_mark(mark: dict, report: dict, radius_arcsec: float, mark_index: int) -> dict:
    ra, dec = float(mark["ra"]), float(mark["dec"])
    date = _observation_date(mark, report)
    calls = {
        "gaia": lambda: _gaia_check(ra, dec, radius_arcsec),
        "simbad": lambda: _simbad_check(ra, dec, radius_arcsec),
        "skybot": lambda: _skybot_check(ra, dec, radius_arcsec, date),
    }
    evidence = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {name: pool.submit(_safe_check, name, fn) for name, fn in calls.items()}
        for name, future in futures.items():
            item = future.result()
            item["mark_index"] = mark_index
            evidence.append(item)
    return {"mark_index": mark_index, "ra": ra, "dec": dec, "date": date, "evidence": evidence}


def _triage_report(report: dict) -> dict:
    radius = _triage_radius()
    marks = report.get("marks") or []
    checked = []
    evidence = []
    for i, mark in enumerate(marks[:2]):
        item = _triage_mark(mark, report, radius, i)
        checked.append(item)
        evidence.extend(item["evidence"])
    return {
        "status": "complete", "checked_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "radius_arcsec": radius, "label": _triage_label(evidence), "marks": checked, "evidence": evidence,
    }


def _local_report(root: Path, rid: str) -> dict:
    report_path = store_dir(root) / rid / "report.json"
    return json.loads(report_path.read_text("utf-8"))


def _load_report_for_triage(root: Path, rid: str) -> dict:
    if _durable_enabled():
        try:
            return _supabase_load_report(rid)
        except Exception as exc:
            print(f"  WARNING: could not load durable report {rid} for triage; using local fallback: "
                  f"{type(exc).__name__}: {exc}", file=sys.stderr)
    return _local_report(root, rid)


def _write_triage(root: Path, rid: str, triage: dict) -> None:
    wrote_local = False
    report_path = store_dir(root) / rid / "report.json"
    if report_path.exists():
        data = json.loads(report_path.read_text("utf-8"))
        data["triage"] = triage
        tmp = report_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
        tmp.replace(report_path)
        wrote_local = True
    if _durable_enabled():
        try:
            _supabase_write_triage(rid, triage)
            return
        except Exception as exc:
            print(f"  WARNING: could not write durable triage for {rid}: "
                  f"{type(exc).__name__}: {exc}", file=sys.stderr)
    if not wrote_local and _durable_enabled():
        print(f"  WARNING: triage for {rid} could not be persisted", file=sys.stderr)


def _run_triage(root: Path, rid: str) -> None:
    try:
        report = _load_report_for_triage(root, rid)
        triage = _triage_report(report)
    except Exception as exc:
        triage = {
            "status": "complete", "checked_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "radius_arcsec": _triage_radius(), "label": "unchecked",
            "evidence": [{"source": "triage", "status": "error", "error": f"{type(exc).__name__}: {exc}"}],
        }
    try:
        _write_triage(root, rid, triage)
    finally:
        with _triage_lock:
            _triage_running.discard(rid)


def start_triage(root: Path, rid: str) -> None:
    with _triage_lock:
        if rid in _triage_running:
            return
        _triage_running.add(rid)
    thread = threading.Thread(target=_run_triage, args=(root, rid), daemon=True)
    try:
        thread.start()
    except RuntimeError as exc:
        with _triage_lock:
            _triage_running.discard(rid)
        print(f"  WARNING: could not start report triage for {rid}: {exc}", file=sys.stderr)


def _save_local_report(root: Path, rid: str, report: dict,
                       images: dict[str, tuple[bytes, str]]) -> None:
    folder = store_dir(root) / rid
    folder.mkdir(parents=True, exist_ok=False)
    for name, (data, ext) in images.items():
        (folder / f"{name}.{ext}").write_bytes(data)
    (folder / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), "utf-8"
    )


def save_report(root: Path, body: bytes, ip: str) -> dict:
    if len(body) > MAX_BODY:
        raise ReportError("report is too large")
    if not _rate_ok(ip):
        raise ReportError("too many reports from this address, please try again later")
    try:
        d = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ReportError("report is not valid JSON")
    if not isinstance(d, dict):
        raise ReportError("report must be an object")
    rep = d.get("reporter") or {}
    name, contact = _clean(rep.get("name"), 80), _clean(rep.get("contact"), 120)
    if not name or not contact:
        raise ReportError("name and contact are required (the contact is how the admin reaches you)")
    if d.get("consent") is not True:
        raise ReportError("consent to share the report with the admin is required")
    field = d.get("field") or {}
    clean = {
        "version": 1,
        "received_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "reporter": {"name": name, "contact": contact},
        "note": _clean(d.get("note"), 2000),
        "field": {
            "ra": _num(field.get("ra"), 0, 360, "field ra"), "dec": _num(field.get("dec"), -90, 90, "field dec"),
            "fov_arcsec": _num(field.get("fov"), 1, 3600, "field of view"),
            "band": _clean(field.get("band"), 40), "mission": _clean(field.get("mission"), 40), "unit": _clean(field.get("unit"), 60),
            "target": _clean(field.get("target"), 80),
        },
        "window": {"start": _clean((d.get("window") or {}).get("start"), 32), "end": _clean((d.get("window") or {}).get("end"), 32)},
        "frames": [], "marks": [], "detections": [],
        "motion": None,
        "triage": {
            "status": "pending", "label": "unchecked", "radius_arcsec": _triage_radius(),
            "evidence": [],
        },
    }
    for f in (d.get("frames") or [])[:60]:
        clean["frames"].append({"t": _num(f.get("t"), 1900, 2200, "frame epoch"), "date": _clean(f.get("date"), 32), "obsid": _clean(f.get("obsid"), 40)})
    for m in (d.get("marks") or [])[:2]:
        clean["marks"].append({
            "ra": _num(m.get("ra"), 0, 360, "mark ra"), "dec": _num(m.get("dec"), -90, 90, "mark dec"),
            "epoch": _num(m.get("t"), 1900, 2200, "mark epoch"), "date": _clean(m.get("date"), 32),
            "px": [_num(m.get("k"), -1, 1024, "mark column"), _num(m.get("r"), -1, 1024, "mark row")],
            "radius_arcsec": _num(m.get("radius") or 0, 0, 3600, "mark radius"),
        })
    if not clean["marks"]:
        raise ReportError("mark where you saw the object on the picture")
    for x in (d.get("detections") or [])[:60]:
        clean["detections"].append({"date": _clean(x.get("date"), 32), "snr": round(_num(x.get("snr"), -1000, 100000, "snr"), 1)})
    mo = d.get("motion")
    if isinstance(mo, dict):
        clean["motion"] = {"arcsec": round(_num(mo.get("arcsec"), 0, 100000, "motion"), 3), "mas_per_yr": round(_num(mo.get("masyr"), 0, 1e9, "motion rate"), 1),
                           "pa_deg": round(_num(mo.get("pa"), 0, 360, "position angle"), 1), "years": round(_num(mo.get("years"), 0, 400, "baseline"), 3)}
    imgs = d.get("images") or {}
    snap, snap_ext = _image(imgs.get("snapshot"), ("jpeg", "png"))
    evid, evid_ext = _image(imgs.get("evidence"), ("png", "jpeg")) if imgs.get("evidence") else (None, None)

    rid = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + secrets.token_hex(3)
    clean["id"] = rid
    clean["files"] = {
        "snapshot": f"snapshot.{snap_ext}",
        "evidence": f"evidence.{evid_ext}" if evid else None,
    }
    images = {"snapshot": (snap, snap_ext)}
    if evid:
        images["evidence"] = (evid, evid_ext)

    storage = "local"
    if _durable_enabled():
        clean["storage"] = "database"
        try:
            _supabase_save_report(rid, clean, images)
            storage = "database"
        except Exception as exc:
            storage_error = f"{type(exc).__name__}: {exc}"
            print(f"  WARNING: durable report storage failed; using local fallback for {rid}: {storage_error}",
                  file=sys.stderr)
            clean["storage"] = "local_fallback"
            clean["storage_error"] = storage_error
            storage = "local_fallback"
            _save_local_report(root, rid, clean, images)
    else:
        clean["storage"] = "local"
        _save_local_report(root, rid, clean, images)

    start_triage(root, rid)
    return {"ok": True, "id": rid, "storage": storage}


def _local_reports(root: Path) -> list[dict]:
    out = []
    base = store_dir(root)
    if not base.exists():
        return out
    for p in sorted(base.iterdir(), reverse=True):
        f = p / "report.json"
        if p.is_dir() and f.exists():
            try:
                report = json.loads(f.read_text("utf-8"))
                out.append(report)
            except ValueError:
                continue
    return out


def list_reports(root: Path) -> list[dict]:
    durable = []
    if _durable_enabled():
        try:
            durable = _supabase_list_reports()
        except Exception as exc:
            print(f"  WARNING: could not load durable reports; using local fallback: "
                  f"{type(exc).__name__}: {exc}", file=sys.stderr)
    local = _local_reports(root)
    by_id = {report.get("id"): report for report in local}
    by_id.update({report.get("id"): report for report in durable})
    out = sorted(by_id.values(), key=lambda r: str(r.get("received_utc") or ""), reverse=True)
    for report in out:
        triage = report.get("triage") or {}
        if triage.get("status") != "complete":
            start_triage(root, str(report.get("id") or ""))
    return out


def _read_local_image(root: Path, rid: str, name: str) -> tuple[bytes, str] | None:
    folder = store_dir(root) / rid
    for ext, mime in (("jpg", "image/jpeg"), ("png", "image/png")):
        f = folder / f"{name}.{ext}"
        if f.exists():
            return f.read_bytes(), mime
    return None


def read_image(root: Path, rid: str, name: str) -> tuple[bytes, str] | None:
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}", rid or "") or name not in ("snapshot", "evidence"):
        return None
    if _durable_enabled():
        try:
            hit = _supabase_read_image(rid, name)
            if hit:
                return hit
        except Exception as exc:
            print(f"  WARNING: could not read durable image {rid}/{name}; using local fallback: "
                  f"{type(exc).__name__}: {exc}", file=sys.stderr)
    return _read_local_image(root, rid, name)
