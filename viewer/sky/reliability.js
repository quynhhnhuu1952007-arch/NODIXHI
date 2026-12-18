export function classifyPair(a, b, config) {
  const goodMax = config?.wavelength_um?.good_max;
  const cautionMax = config?.wavelength_um?.caution_max;
  const hasThresholds = Number.isFinite(goodMax) && Number.isFinite(cautionMax) && goodMax >= 0 && cautionMax >= goodMax;
  const hasDetector = typeof a?.detector === 'string' && typeof b?.detector === 'string';
  const hasWavelength = Number.isFinite(a?.wavelength_um) && Number.isFinite(b?.wavelength_um);
  const hasFlags = a?.flags_available !== false && b?.flags_available !== false;
  const hasSaturation = a?.saturation_available !== false && b?.saturation_available !== false;

  if (!hasThresholds || !hasDetector || !hasWavelength || !hasFlags || !hasSaturation) {
    return { level: 'unknown', reason: 'missingMetadata' };
  }
  if (a.detector !== b.detector) {
    return { level: 'inconclusive', reason: 'differentDetector' };
  }
  if (a.saturation_near_target === true || b.saturation_near_target === true) {
    return { level: 'inconclusive', reason: 'saturationNearTarget' };
  }

  const delta = Math.abs(a.wavelength_um - b.wavelength_um);
  if (delta > cautionMax) {
    return { level: 'inconclusive', reason: 'largeWavelengthDifference' };
  }
  if (delta > goodMax) {
    return { level: 'caution', reason: 'mediumWavelengthDifference' };
  }
  if (a.flagged_near_target === true || b.flagged_near_target === true) {
    return { level: 'caution', reason: 'flaggedPixelsNearTarget' };
  }
  return { level: 'reliable', reason: 'sameDetectorSimilarWavelength' };
}
