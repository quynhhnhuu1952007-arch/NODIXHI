// node viewer/tools/test_reliability.mjs : checks comparison reliability classification
import { readFileSync } from 'node:fs';
import { classifyPair } from '../sky/reliability.js';

const config = JSON.parse(readFileSync(new URL('../reliability_config.json', import.meta.url)));
let fail = 0;
const ok = (name, cond, extra = '') => {
  console.log((cond ? 'PASS ' : 'FAIL ') + name + (extra ? '  ' + extra : ''));
  if (!cond) fail++;
};

const pair = (a = {}, b = {}) => classifyPair(
  { detector: 'D2', wavelength_um: 1.35, ...a },
  { detector: 'D2', wavelength_um: 1.38, ...b },
  config,
);

ok('same detector and small wavelength difference is reliable', pair().level === 'reliable');
ok('medium wavelength difference is caution', pair({ wavelength_um: 1.25 }).level === 'caution');
ok('flagged pixels near target are caution', pair({ flagged_near_target: true }).level === 'caution');
ok('different detector is inconclusive', pair({ detector: 'D3' }).level === 'inconclusive');
ok('large wavelength difference is inconclusive', pair({ wavelength_um: 1.00 }).level === 'inconclusive');
ok('saturation near target is inconclusive', pair({ saturation_near_target: true }).level === 'inconclusive');
ok('missing wavelength is unknown', pair({ wavelength_um: null }).level === 'unknown');
ok('missing saturation metadata is unknown', pair({ saturation_available: false }).level === 'unknown');

console.log(fail ? `\n${fail} FAILED` : '\nall passed');
process.exit(fail ? 1 : 0);
