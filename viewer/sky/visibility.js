import * as A from './astro.js';

const MINUTE_MS = 60_000;
const SUNSET_ALT = -0.833;

function partsAt(ms, timeZone) {
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone, year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  }).formatToParts(new Date(ms));
  const values = {};
  for (const p of parts) if (p.type !== 'literal') values[p.type] = Number(p.value);
  return values;
}

function localMidnightForParts(y, m, d, timeZone) {
  let guess = Date.UTC(y, m, d);
  for (let i = 0; i < 4; i++) {
    const q = partsAt(guess, timeZone);
    const represented = Date.UTC(q.year, q.month - 1, q.day, q.hour, q.minute, q.second);
    guess += Date.UTC(y, m, d) - represented;
  }
  return guess;
}

function localMidnightMs(dateMs, timeZone) {
  const p = partsAt(dateMs, timeZone);
  return localMidnightForParts(p.year, p.month - 1, p.day, timeZone);
}

function nextLocalMidnightMs(dateMs, timeZone) {
  const p = partsAt(dateMs, timeZone);
  return localMidnightForParts(p.year, p.month - 1, p.day + 1, timeZone);
}

function altitudeAt(ra, dec, lat, lon, ms) {
  const jd = A.toJD(ms);
  const lst = A.lstDeg(jd, lon);
  return A.altAz(ra, dec, lst, lat).alt;
}

function sunAltitude(eph, lat, lon, ms) {
  const sun = eph.bodies.sun.at(A.toJD(ms));
  return altitudeAt(sun.ra, sun.dec, lat, lon, ms);
}

function findCrossing(fn, start, end, threshold, stepMs) {
  let a = start, fa = fn(a) - threshold;
  for (let t = start + stepMs; t <= end; t += stepMs) {
    const fb = fn(t) - threshold;
    if (fa === 0) return a;
    if ((fa < 0) !== (fb < 0)) {
      let lo = a, hi = t, flo = fa;
      for (let i = 0; i < 24; i++) {
        const mid = (lo + hi) / 2, fm = fn(mid) - threshold;
        if ((flo < 0) !== (fm < 0)) hi = mid;
        else { lo = mid; flo = fm; }
      }

      return (lo + hi) / 2;
    }
    a = t; fa = fb;
  }
  return null;
}

export function nextRiseAt(eph, ra, dec, lat, lon, dateMs) {
  const targetAlt = (ms) => altitudeAt(ra, dec, lat, lon, ms);
  const step = 10 * MINUTE_MS;
  const end = dateMs + 48 * 60 * MINUTE_MS;
  let previous = targetAlt(dateMs);
  for (let t = dateMs + step; t <= end; t += step) {
    const current = targetAlt(t);
    if (previous <= 0 && current > 0) {
      return findCrossing(targetAlt, t - step, t, 0, MINUTE_MS);
    }
    previous = current;
  }
  return null;
}

function intervalsAtThreshold(fn, start, end, threshold, stepMs) {
  const intervals = [];
  let inside = fn(start) > threshold, intervalStart = inside ? start : null;
  let prev = start, prevValue = fn(start);
  for (let t = start + stepMs; t <= end; t += stepMs) {
    const value = fn(t);
    if ((prevValue > threshold) !== (value > threshold)) {
      const crossing = findCrossing(fn, prev, t, threshold, Math.min(MINUTE_MS, stepMs));
      if (crossing == null) continue;
      if (inside) {
        intervals.push([intervalStart, crossing]);
        intervalStart = null;
      } else {
        intervalStart = crossing;
      }
      inside = !inside;
    }
    prev = t; prevValue = value;
  }
  if (inside && intervalStart != null) intervals.push([intervalStart, end]);
  return intervals;
}

function refineMaximum(fn, around, stepMs, boundLo, boundHi) {
  let lo = Math.max(boundLo, around - stepMs), hi = Math.min(boundHi, around + stepMs);
  for (let i = 0; i < 22; i++) {
    const m1 = lo + (hi - lo) / 3, m2 = hi - (hi - lo) / 3;
    if (fn(m1) < fn(m2)) lo = m1;
    else hi = m2;
  }
  const at = (lo + hi) / 2;
  return { value: fn(at), at };
}

export function nightBounds(eph, lat, lon, dateMs, timeZone) {
  const start = localMidnightMs(dateMs, timeZone);
  const next = nextLocalMidnightMs(dateMs, timeZone);
  const noon = start + 12 * 60 * MINUTE_MS;
  const nextNoon = next + 12 * 60 * MINUTE_MS;
  const fn = (ms) => sunAltitude(eph, lat, lon, ms);
  let evening = null, morning = null;
  let prev = fn(noon);
  for (let t = noon + 10 * MINUTE_MS; t <= nextNoon; t += 10 * MINUTE_MS) {
    const cur = fn(t);
    if (evening == null && prev >= SUNSET_ALT && cur < SUNSET_ALT) evening = findCrossing(fn, t - 10 * MINUTE_MS, t, SUNSET_ALT, MINUTE_MS);
    if (evening != null && morning == null && prev < SUNSET_ALT && cur >= SUNSET_ALT) morning = findCrossing(fn, t - 10 * MINUTE_MS, t, SUNSET_ALT, MINUTE_MS);
    prev = cur;
  }
  if (evening == null || morning == null) throw new Error('Could not determine tonight’s night bounds');
  return { start: evening, end: morning };
}

export function visibilityForNight({ eph, ra, dec, lat, lon, dateMs, timeZone }) {
  const bounds = nightBounds(eph, lat, lon, dateMs, timeZone);
  const targetAlt = (ms) => altitudeAt(ra, dec, lat, lon, ms);
  const step = 5 * MINUTE_MS;
  let maxAlt = -90, maxAt = bounds.start;
  for (let t = bounds.start; t <= bounds.end; t += step) {
    const value = targetAlt(t);
    if (value > maxAlt) { maxAlt = value; maxAt = t; }
  }
  const peak = refineMaximum(targetAlt, maxAt, step, bounds.start, bounds.end);

  const riseIntervals = intervalsAtThreshold(targetAlt, bounds.start, bounds.end, 0, step);
  const above20Intervals = intervalsAtThreshold(targetAlt, bounds.start, bounds.end, 20, step);
  const startUp = targetAlt(bounds.start) > 0;
  const endUp = targetAlt(bounds.end) > 0;
  const startAbove20 = targetAlt(bounds.start) > 20;
  const endAbove20 = targetAlt(bounds.end) > 20;

  const riseAt = riseIntervals.length && riseIntervals[0][0] > bounds.start + step ? riseIntervals[0][0] : null;
  const setAt = riseIntervals.length && riseIntervals[0][1] < bounds.end - step ? riseIntervals[0][1] : null;
  const above20Hours = above20Intervals.reduce((sum, [a, b]) => sum + (b - a), 0) / 3_600_000;
  const phaseAt = (bounds.start + bounds.end) / 2;
  const jd = A.toJD(phaseAt);
  const moon = A.moonPhase(eph.bodies.sun.at(jd), eph.bodies.moon.at(jd));

  return {
    nightStart: bounds.start,
    nightEnd: bounds.end,
    maxAlt: peak.value,
    maxAt: peak.at,
    riseAt,
    setAt,
    wasUpAtStart: startUp,
    stillUpAtEnd: endUp,
    neverRises: !startUp && riseIntervals.length === 0,
    circumpolar: startUp && riseIntervals.length === 0,
    above20Hours,
    above20AtStart: startAbove20,
    above20AtEnd: endAbove20,
    neverAbove20: !startAbove20 && above20Intervals.length === 0,
    moonFraction: moon.fraction,
    moonName: A.moonPhaseName(moon.fraction, moon.waxing),
  };
}

export function meridianAltitude(dec, lat) {
  return A.altAz(0, dec, 0, lat).alt;
}

export function observabilityScore(v, cloudCover) {
  const altitude = A.clamp((v.maxAlt - 20) / 70, 0, 1);
  const duration = A.clamp(v.above20Hours / 6, 0, 1);
  const moon = A.clamp(1 - v.moonFraction, 0, 1);
  const cloud = cloudCover == null ? null : A.clamp(1 - cloudCover / 100, 0, 1);
  const weights = { altitude: 0.4, duration: 0.3, moon: 0.2, cloud: cloud == null ? 0 : 0.1 };
  const denominator = cloud == null ? 0.9 : 1;
  const score = 10 * (
    weights.altitude * altitude +
    weights.duration * duration +
    weights.moon * moon +
    (cloud == null ? 0 : weights.cloud * cloud)
  ) / denominator;
  return {
    score: A.clamp(score, 0, 10),
    components: { altitude, duration, moon, cloud },
  };
}

export function createEphemeris(json) {
  return new A.Ephemeris(json);
}
