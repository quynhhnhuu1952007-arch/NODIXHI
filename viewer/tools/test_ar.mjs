// node viewer/tools/test_ar.mjs : pure DeviceOrientation and Alt/Az projection checks
import { readFileSync } from 'node:fs';
import {
  altAzToScreen,
  altAzToLocalEq,
  applyCalibration,
  compassConfidence,
  normalizeOrientationEvent,
  orientationToView,
  smoothAzAlt,
} from '../sky/ar.js';

const config = JSON.parse(readFileSync(new URL('../sky/ar-config.json', import.meta.url)));
let fail = 0;
const ok = (name, cond, extra = '') => {
  console.log((cond ? 'PASS ' : 'FAIL ') + name + (extra ? '  ' + extra : ''));
  if (!cond) fail++;
};
const close = (a, b, tol) => Math.abs(a - b) <= tol;

const flat = orientationToView({ alpha: 0, beta: 0, gamma: 0, screenAngle: 0 });
ok('flat phone rear camera points at zenith', close(flat.altitude, 90, 1e-9), flat.altitude.toFixed(3));

const ios = normalizeOrientationEvent({ alpha: 180, beta: 90, gamma: 0, webkitCompassHeading: 45, webkitCompassAccuracy: 8 });
ok('iOS compass heading overrides alpha', ios.alpha === 45 && ios.accuracy === 8);

const north = orientationToView({ alpha: 0, beta: 90, gamma: 0, screenAngle: 0 });
ok('upright portrait points north and horizontal', close(north.azimuth, 0, 1e-9) && close(north.altitude, 0, 1e-9),
  `${north.azimuth.toFixed(3)} ${north.altitude.toFixed(3)}`);

const northEq = altAzToLocalEq(0, 0);
ok('north local azimuth maps to RA 270', close(northEq.ra, 270, 1e-9) && close(northEq.dec, 0, 1e-9));
const zenithEq = altAzToLocalEq(0, 90);
ok('zenith local altitude maps to Dec 90', close(zenithEq.dec, 90, 1e-9));

const landscape = orientationToView({ alpha: 90, beta: 90, gamma: 0, screenAngle: 90 });
ok('landscape screen angle keeps north heading', close(landscape.azimuth, 0, 1e-9) && close(landscape.altitude, 0, 1e-9),
  `${landscape.azimuth.toFixed(3)} ${landscape.altitude.toFixed(3)}`);

const center = altAzToScreen(0, 0, 0, 0, config.fovHorizontal, 1);
ok('target at view center projects to center', close(center.x, 0.5, 1e-9) && close(center.y, 0.5, 1e-9));

const right = altAzToScreen(10, 0, 0, 0, 60, 1);
ok('10 degree target is right of center', right.visible && right.x > 0.5, right.x.toFixed(4));

const behind = altAzToScreen(180, 0, 0, 0, 60, 1);
ok('back-facing target is marked as behind', !behind.inFront);

const calibrated = applyCalibration(350, 10, { azimuthOffset: 20, altitudeOffset: -5 });
ok('calibration offset wraps azimuth', close(calibrated.azimuth, 10, 1e-9) && close(calibrated.altitude, 5, 1e-9));

const smoothed = smoothAzAlt({ azimuth: 359, altitude: 10 }, { azimuth: 1, altitude: 20 }, 0.5);
ok('smooth azimuth wraps across north', close(smoothed.azimuth, 0, 1e-9) && close(smoothed.altitude, 15, 1e-9));

ok('compass confidence tiers', compassConfidence(2, 10) === 'good' &&
  compassConfidence(5, 20) === 'medium' && compassConfidence(12, 40) === 'poor');

console.log(fail ? `\n${fail} FAILED` : '\nall passed');
process.exit(fail ? 1 : 0);
