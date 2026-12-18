"""Optional SPHEREx point-source spectrum pipeline (Astropy/Numpy).

This module is intentionally outside the default viewer image. The viewer
imports it only when a spectrum job is requested.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy import units as u
from astropy.wcs import WCS

CRITICAL_FLAGS = {
    "TRANSIENT", "OVERFLOW", "SUR_ERROR", "NONFUNC", "MISSING_DATA", "HOT", "COLD",
    "NONLINEAR", "PERSIST", "OUTLIER", "CROSSTALK", "GHOST", "GHOST_FPA",
    "GHOST_EXT", "STREAK", "BLOOM", "SNOWBALL", "HALO",
}


def mjd_to_year(mjd: float) -> float:
    return 2000.0 + (mjd - 51544.5) / 365.25


def source_position_at_mjd(ra: float, dec: float, epoch: float,
                           pmra_mas_yr: float, pmdec_mas_yr: float,
                           mjd: float) -> tuple[float, float]:
    dt = mjd_to_year(mjd) - epoch
    cos_dec = max(1e-6, math.cos(math.radians(dec)))
    return (
        ra + (pmra_mas_yr * dt) / (cos_dec * 3600000.0),
        dec + (pmdec_mas_yr * dt) / 3600000.0,
    )


def unit_conversion_mjy_sr_to_jy(pixel_scale_arcsec: float) -> float:
    """Convert 1 MJy/sr per pixel to Jy/pixel."""
    rad = math.radians(pixel_scale_arcsec / 3600.0)
    return 1_000_000.0 * rad * rad


def _critical_bits(flags_header) -> list[int]:
    return [
        int(key.replace("MSKN", ""))
        for key in flags_header
        if key.startswith("MSKN")
        and str(flags_header[key]).strip().upper() in CRITICAL_FLAGS
    ]


def _bad_mask(flags, flags_header) -> np.ndarray:
    if flags is None or flags_header is None:
        return np.zeros(flags.shape, dtype=bool) if flags is not None else np.array([])
    bits = _critical_bits(flags_header)
    mask = np.zeros(flags.shape, dtype=bool)
    for bit in bits:
        mask |= (flags & (1 << bit)) != 0
    return mask


def _sigma_clipped_median(values: np.ndarray, sigma: float) -> tuple[float, float]:
    values = np.asarray(values, dtype=np.float64)
    values = values[np.isfinite(values)]
    if values.size == 0:
        return float("nan"), float("nan")
    med = float(np.median(values))
    mad = float(np.median(np.abs(values - med)))
    sigma_est = 1.4826 * mad
    if sigma_est <= 0:
        return med, float(np.std(values))
    keep = np.abs(values - med) <= sigma * sigma_est
    if not np.any(keep):
        return med, sigma_est
    kept = values[keep]
    return float(np.median(kept)), float(np.std(kept))


def aperture_photometry(image: np.ndarray, variance: np.ndarray | None,
                        bad: np.ndarray, x: float, y: float,
                        pixel_scale_arcsec: float, aperture_radius_arcsec: float,
                        annulus_inner_arcsec: float, annulus_outer_arcsec: float,
                        sigma_clip: float) -> dict:
    yy, xx = np.indices(image.shape)
    radius = np.hypot((xx - x) * pixel_scale_arcsec,
                      (yy - y) * pixel_scale_arcsec)
    aperture = radius <= aperture_radius_arcsec
    annulus = (radius >= annulus_inner_arcsec) & (radius <= annulus_outer_arcsec)
    valid_aperture = aperture & ~bad & np.isfinite(image)
    valid_annulus = annulus & ~bad & np.isfinite(image)
    n_aperture = int(np.count_nonzero(aperture))
    n_flagged = int(np.count_nonzero(aperture & bad))
    bad_fraction = n_flagged / n_aperture if n_aperture else 1.0
    if np.count_nonzero(valid_aperture) == 0 or np.count_nonzero(valid_annulus) == 0:
        return {
            "used": False, "reason": "No valid pixels in aperture or annulus",
            "n_flagged": n_flagged, "bad_fraction": bad_fraction,
        }

    background, background_std = _sigma_clipped_median(image[valid_annulus], sigma_clip)
    if not math.isfinite(background):
        return {
            "used": False, "reason": "Could not estimate local background",
            "n_flagged": n_flagged, "bad_fraction": bad_fraction,
        }
    source_sum = float(np.sum(image[valid_aperture] - background))
    conversion = unit_conversion_mjy_sr_to_jy(pixel_scale_arcsec)
    flux_jy = source_sum * conversion

    if variance is not None and np.all(np.isfinite(variance[valid_aperture])):
        var_sum = float(np.sum(variance[valid_aperture]))
        flux_err_jy = math.sqrt(max(0.0, var_sum)) * conversion
        error_method = "variance"
    else:
        flux_err_jy = background_std * math.sqrt(np.count_nonzero(valid_aperture)) * conversion
        error_method = "annulus_std"

    snr = flux_jy / flux_err_jy if flux_err_jy > 0 else 0.0
    return {
        "used": True,
        "flux": flux_jy,
        "flux_err": flux_err_jy,
        "snr": snr,
        "n_flagged": n_flagged,
        "bad_fraction": bad_fraction,
        "background_mjy_sr": background,
        "background_std_mjy_sr": background_std,
        "error_method": error_method,
    }


def process_frame(url: str, ra: float, dec: float, mjd: float,
                  epoch: float, pmra_mas_yr: float, pmdec_mas_yr: float,
                  config: dict) -> dict:
    source_ra, source_dec = source_position_at_mjd(
        ra, dec, epoch, pmra_mas_yr, pmdec_mas_yr, mjd
    )
    with fits.open(url, memmap=False) as hdul:
        image_hdu = hdul["IMAGE"]
        image = np.asarray(image_hdu.data, dtype=np.float64)
        flags = np.asarray(hdul["FLAGS"].data, dtype=np.uint32)
        variance = np.asarray(hdul["VARIANCE"].data, dtype=np.float64)

        spatial_wcs = WCS(image_hdu.header)
        x, y = spatial_wcs.world_to_pixel(
            SkyCoord(source_ra * u.deg, source_dec * u.deg)
        )
        spectral_wcs = WCS(image_hdu.header, fobj=hdul, key="W")
        spectral_wcs.sip = None
        wavelength, bandwidth = spectral_wcs.pixel_to_world(float(x), float(y))

        bad = _bad_mask(flags, hdul["FLAGS"].header)
        pixel_scale = float(config.get("pixel_scale_arcsec", 6.15))
        phot = aperture_photometry(
            image, variance, bad, float(x), float(y), pixel_scale,
            float(config["aperture_radius_arcsec"]),
            float(config["annulus_inner_arcsec"]),
            float(config["annulus_outer_arcsec"]),
            float(config["sigma_clip"]),
        )

    result = {
        "wavelength_um": float(wavelength.to(u.um).value),
        "bandwidth_um": float(bandwidth.to(u.um).value),
        "mjd": mjd,
        "detector": str(image_hdu.header.get("DETECTOR", "")),
        "source_pixel": [float(x), float(y)],
        "n_flagged": phot.get("n_flagged", 0),
        "bad_fraction": phot.get("bad_fraction", 1.0),
        "used": phot.get("used", False),
        "reason": phot.get("reason", ""),
        "flux": phot.get("flux"),
        "flux_err": phot.get("flux_err"),
        "snr": phot.get("snr"),
        "error_method": phot.get("error_method"),
    }
    if result["bad_fraction"] > float(config["bad_pixel_threshold"]):
        result["used"] = False
        result["reason"] = "Too many flagged pixels in aperture"
    if result["used"] and result["snr"] is not None and result["snr"] < float(config["snr_threshold"]):
        result["used"] = False
        result["reason"] = "Below SNR threshold (upper limit)"
    return result
