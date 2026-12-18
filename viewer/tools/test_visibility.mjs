// node viewer/tools/test_visibility.mjs : checks night visibility against the required HCM cases
import { readFileSync } from 'node:fs';
import * as A from '../sky/astro.js';
import {
  createEphemeris,
  meridianAltitude,
  nextRiseAt,
  observabilityScore,
  visibilityForNight,
} from '../sky/visibility.js';

const eph = createEphemeris(JSON.parse(readFileSync(new URL('../sky/ephemeris.json', import.meta.url))));
const targets = JSON.parse(readFileSync(new URL('../sky/targets.json', import.meta.url))).targets;
let fail = 0;
const ok = (name, cond, extra = '') => {
  console.log((cond ? 'PASS ' : 'FAIL ') + name + (extra ? '  ' + extra : ''));
  if (!cond) fail++;
};
const close = (a, b, tol) => Math.abs(a - b) <= tol;
const target = (id) => targets.find((t) => t.id === id);

const eps = meridianAltitude(target('epsindib').dec, 10.78);
ok('Epsilon Indi B max altitude at 10.78N', close(eps, 22, 1), eps.toFixed(2));

const barnard = meridianAltitude(target('barnard').dec, 10.78);
ok('Barnard’s Star max altitude at 10.78N', close(barnard, 84, 1), barnard.toFixed(2));

const epsNight = visibilityForNight({
  eph,
  ra: target('epsindib').ra,
  dec: target('epsindib').dec,
  lat: 10.78,
  lon: 106.70,
  dateMs: Date.UTC(2026, 11, 18, 12),
  timeZone: 'Asia/Ho_Chi_Minh',
});
ok('Night peak lies inside the calculated night', epsNight.maxAt >= epsNight.nightStart && epsNight.maxAt <= epsNight.nightEnd);

const perfect = observabilityScore({ maxAlt: 90, above20Hours: 6, moonFraction: 0 }, null);
ok('Perfect visibility score is 10', close(perfect.score, 10, 1e-9));

const nextRise = nextRiseAt(
  eph,
  target('barnard').ra,
  target('barnard').dec,
  10.78,
  106.70,
  Date.UTC(2026, 11, 18, 12),
);
ok('Next rise is in the future', nextRise != null && nextRise > Date.UTC(2026, 11, 18, 12));
if (nextRise != null) {
  const jd = A.toJD(nextRise);
  const alt = A.altAz(
    target('barnard').ra,
    target('barnard').dec,
    A.lstDeg(jd, 106.70),
    10.78,
  ).alt;
  ok('Next rise crossing is near horizon', close(alt, 0, 0.1), alt.toFixed(3));
}

console.log(fail ? `\n${fail} FAILED` : '\nall passed');
process.exit(fail ? 1 : 0);
