export const D2R = Math.PI / 180;
export const R2D = 180 / Math.PI;

export const wrap360 = (a) => ((a % 360) + 360) % 360;
export const wrap180 = (a) => ((a + 180) % 360 + 360) % 360 - 180;
export const clamp = (x, a, b) => Math.min(b, Math.max(a, x));

export function normalizeOrientationEvent(event) {
  const heading = Number.isFinite(event?.webkitCompassHeading)
    ? event.webkitCompassHeading
    : event?.alpha;
  return {
    alpha: Number.isFinite(heading) ? wrap360(heading) : null,
    beta: Number.isFinite(event?.beta) ? event.beta : null,
    gamma: Number.isFinite(event?.gamma) ? event.gamma : null,
    absolute: event?.absolute === true,
    accuracy: Number.isFinite(event?.webkitCompassAccuracy) ? event.webkitCompassAccuracy : null,
  };
}

export async function requestOrientationPermission(DeviceOrientationEventConstructor) {
  const Ctor = DeviceOrientationEventConstructor;
  if (!Ctor) throw new Error('DeviceOrientation API unavailable');
  if (typeof Ctor.requestPermission !== 'function') return true;
  const state = await Ctor.requestPermission();
  if (state !== 'granted') throw new Error('Device orientation permission denied');
  return true;
}

/** Convert DeviceOrientation Euler angles to the rear-camera azimuth/altitude.
 *  The rear-camera vector starts at zenith when beta=0, turns north when upright,
 *  and screenAngle compensates the screen-coordinate rotation for landscape. */
export function orientationToView({ alpha, beta, gamma, screenAngle = 0, headingOffset = 0 }) {
  if (![alpha, beta, gamma].every(Number.isFinite)) return null;
  const a = (wrap360(alpha) - wrap360(screenAngle)) * D2R;
  const b = beta * D2R;
  const g = gamma * D2R;
  const cb = Math.cos(b), sb = Math.sin(b), cg = Math.cos(g), sg = Math.sin(g);

  // Rear-camera vector: rotate zenith by -beta (pitch), gamma (roll), then -alpha (yaw).
  let x = sg * cb;
  let y = sb;
  let z = cg * cb;
  const ca = Math.cos(a), sa = Math.sin(a);
  const rx = x * ca + y * sa;
  const ry = -x * sa + y * ca;
  const az = wrap360(Math.atan2(rx, ry) * R2D + headingOffset);
  const alt = Math.asin(clamp(z, -1, 1)) * R2D;
  return { azimuth: az, altitude: alt };
}

export function applyCalibration(azimuth, altitude, calibration = {}) {
  return {
    azimuth: wrap360(azimuth + (Number(calibration.azimuthOffset) || 0)),
    altitude: clamp(altitude + (Number(calibration.altitudeOffset) || 0), -90, 90),
  };
}

export function altAzToLocalEq(azimuth, altitude) {
  const az = azimuth * D2R, alt = altitude * D2R;
  const east = Math.sin(az) * Math.cos(alt);
  const up = Math.sin(alt);
  const south = Math.cos(az) * Math.cos(alt);
  return {
    ra: wrap360(Math.atan2(-south, east) * R2D),
    dec: Math.asin(clamp(up, -1, 1)) * R2D,
  };
}

export function smoothAzAlt(current, target, amount) {
  if (!current) return { ...target };
  const k = clamp(Number(amount), 0, 1);
  const delta = wrap180(target.azimuth - current.azimuth);
  return {
    azimuth: wrap360(current.azimuth + delta * k),
    altitude: current.altitude + (target.altitude - current.altitude) * k,
  };
}

export function altAzToScreen(azimuth, altitude, viewAzimuth, viewAltitude,
                              fovHorizontal = 60, aspect = 1) {
  const az = azimuth * D2R, alt = altitude * D2R;
  const va = viewAzimuth * D2R, vp = viewAltitude * D2R;
  const target = [Math.cos(alt) * Math.sin(az), Math.cos(alt) * Math.cos(az), Math.sin(alt)];
  const forward = [Math.cos(vp) * Math.sin(va), Math.cos(vp) * Math.cos(va), Math.sin(vp)];
  const right = [Math.cos(va), -Math.sin(va), 0];
  const up = [
    -Math.sin(vp) * Math.sin(va),
    -Math.sin(vp) * Math.cos(va),
    Math.cos(vp),
  ];
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const z = dot(target, forward), x = dot(target, right), y = dot(target, up);
  const inFront = z > 0;
  const hfov = fovHorizontal * D2R;
  const vfov = 2 * Math.atan(Math.tan(hfov / 2) / Math.max(aspect, 0.01));
  const nx = inFront ? x / (z * Math.tan(hfov / 2)) : x;
  const ny = inFront ? y / (z * Math.tan(vfov / 2)) : y;
  return {
    inFront,
    visible: inFront && Math.abs(nx) <= 1 && Math.abs(ny) <= 1,
    x: 0.5 + nx * 0.5,
    y: 0.5 - ny * 0.5,
    horizontal: nx,
    vertical: ny,
  };
}

export function compassConfidence(jitterDeg, accuracyDeg) {
  const jitter = Math.max(0, Number(jitterDeg) || 0);
  const accuracy = Math.max(0, Number(accuracyDeg) || 0);
  if (jitter <= 3 && (!accuracy || accuracy <= 12)) return 'good';
  if (jitter <= 8 && (!accuracy || accuracy <= 25)) return 'medium';
  return 'poor';
}
