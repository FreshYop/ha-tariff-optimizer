from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime
from typing import Dict, List, Tuple

from app.models import HourlyRecord

# Standard Performance Ratio (inverter + cables + temperature + soiling losses)
DEFAULT_PERFORMANCE_RATIO = 0.84
# Reference France mean sky clearness index (matches PVGIS ~1 180 kWh/kWp/yr South 30° at 46.5°N)
DEFAULT_CLEARNESS_INDEX = 0.64


def _solar_noon_local_hour(doy: int) -> float:
    """
    Approximate local clock hour of solar noon in metropolitan France (UTC+1 winter, UTC+2 summer).
    French clock time is ~1h ahead of solar time in winter (~12:50) and ~2h in summer (~13:50).
    """
    is_dst = 88 <= doy <= 298  # Late March -> late October
    return 13.85 if is_dst else 12.85


def clear_sky_poa_kw_per_kwp(
    ts: datetime,
    azimuth_deg: float,
    tilt_deg: float = 30.0,
    latitude_deg: float = 46.5,
    step_minutes: int = 60,
    performance_ratio: float = DEFAULT_PERFORMANCE_RATIO,
) -> float:
    """
    Computes clear-sky AC output (kW per installed kWp) for a PV plane at given orientation:
      - azimuth_deg: 90 = East, 135 = South-East, 180 = South, 225 = South-West, 270 = West
      - tilt_deg: 0 = flat horizontal, 30 = typical French pitched roof, 90 = vertical facade
    Uses standard astronomical solar position + Meinel clear-sky DNI + isotropic diffuse + albedo.
    """
    doy = ts.timetuple().tm_yday
    mid_hour = ts.hour + (ts.minute + step_minutes * 0.5) / 60.0
    solar_noon = _solar_noon_local_hour(doy)

    # Solar declination (Cooper's equation)
    decl_rad = math.radians(23.45 * math.sin(2.0 * math.pi * (284 + doy) / 365.0))
    lat_rad = math.radians(latitude_deg)
    # Hour angle: negative in morning (East), 0 at solar noon (South), positive in afternoon (West)
    ha_rad = math.radians(15.0 * (mid_hour - solar_noon))

    sin_alt = (
        math.sin(lat_rad) * math.sin(decl_rad)
        + math.cos(lat_rad) * math.cos(decl_rad) * math.cos(ha_rad)
    )
    if sin_alt <= 0.015:
        return 0.0

    alt_rad = math.asin(min(1.0, max(-1.0, sin_alt)))
    cos_alt = math.cos(alt_rad)

    # Solar azimuth (0=North, 90=East, 180=South, 270=West)
    cos_az_from_south = (
        (math.sin(alt_rad) * math.sin(lat_rad) - math.sin(decl_rad))
        / max(1e-6, cos_alt * math.cos(lat_rad))
    )
    cos_az_from_south = min(1.0, max(-1.0, cos_az_from_south))
    az_from_south = math.acos(cos_az_from_south)
    solar_az_rad = math.pi - az_from_south if ha_rad < 0 else math.pi + az_from_south

    panel_az_rad = math.radians(azimuth_deg)
    tilt_rad = math.radians(tilt_deg)

    # Cosine of angle of incidence on tilted plane
    cos_aoi = (
        sin_alt * math.cos(tilt_rad)
        + cos_alt * math.sin(tilt_rad) * math.cos(solar_az_rad - panel_az_rad)
    )

    # Standard Meinel clear-sky Direct Normal Irradiance (kW/m², solar constant 1.353 kW/m²)
    air_mass = 1.0 / max(0.08, sin_alt + 0.15 * ((math.degrees(alt_rad) + 3.885) ** -1.253))
    direct_normal_kw_m2 = 1.353 * (0.70 ** (air_mass ** 0.678))

    # Direct POA irradiance + isotropic sky diffuse (includes circumsolar/sky scatter) + ground albedo
    beam_poa = direct_normal_kw_m2 * max(0.0, cos_aoi)
    ghi_clear = direct_normal_kw_m2 * sin_alt
    diffuse_poa = 0.22 * ghi_clear * (1.0 + math.cos(tilt_rad)) * 0.5
    albedo_poa = 0.20 * ghi_clear * (1.0 - math.cos(tilt_rad)) * 0.5

    total_poa = beam_poa + diffuse_poa + albedo_poa
    return min(0.95, max(0.0, total_poa * performance_ratio))


def extract_weather_calibration(
    records: List[HourlyRecord],
    latitude_deg: float = 46.5,
    tilt_deg: float = 30.0,
    existing_south_kwp: float = 0.0,
    existing_east_kwp: float = 0.0,
    existing_west_kwp: float = 0.0,
    existing_tilt_deg: float = 30.0,
) -> Tuple[List[float], float, bool]:
    """
    Calibrates hourly sky clearness factors (k_t) against the user's real historical PV data.
    Returns (clearness_per_record, effective_existing_kwp, has_production_sensor).

    - When the user configures their existing panels (existing_south/east/west_kwp > 0),
      the exact composite clear-sky curve of their real installation is used for calibration.
    - Otherwise, existing installed kWp is auto-estimated from P98 daytime ratios assuming South.
    - When only grid_export_kwh is available, uses daily export ratios as a weather proxy.
    """
    has_prod_sensor = any(r.solar_production_kwh > 0.01 for r in records)
    ref_series = [
        (r.solar_production_kwh if has_prod_sensor else r.grid_export_kwh) / (max(1, r.step_minutes) / 60.0)
        for r in records
    ]

    configured_kwp = existing_south_kwp + existing_east_kwp + existing_west_kwp
    if configured_kwp > 0.05:
        # Exact composite clear-sky kW for the user's declared existing PV array
        clear_ref_kw: List[float] = []
        for r in records:
            kw_total = 0.0
            if existing_south_kwp > 0.0:
                kw_total += existing_south_kwp * clear_sky_poa_kw_per_kwp(
                    r.timestamp, 180.0, existing_tilt_deg, latitude_deg, r.step_minutes
                )
            if existing_east_kwp > 0.0:
                kw_total += existing_east_kwp * clear_sky_poa_kw_per_kwp(
                    r.timestamp, 90.0, existing_tilt_deg, latitude_deg, r.step_minutes
                )
            if existing_west_kwp > 0.0:
                kw_total += existing_west_kwp * clear_sky_poa_kw_per_kwp(
                    r.timestamp, 270.0, existing_tilt_deg, latitude_deg, r.step_minutes
                )
            clear_ref_kw.append(kw_total)
        estimated_kwp = configured_kwp
    else:
        clear_per_kwp = [
            clear_sky_poa_kw_per_kwp(
                r.timestamp,
                azimuth_deg=180.0,
                tilt_deg=tilt_deg,
                latitude_deg=latitude_deg,
                step_minutes=r.step_minutes,
            )
            for r in records
        ]
        # Auto-estimate existing installed kWp from the 98th percentile of positive daytime ratios
        ratios: List[float] = []
        for kw_actual, kw_clear in zip(ref_series, clear_per_kwp):
            if kw_actual > 0.05 and kw_clear > 0.35:
                ratios.append(kw_actual / kw_clear)

        if len(ratios) >= 20:
            ratios.sort()
            idx_p98 = min(len(ratios) - 1, int(len(ratios) * 0.98))
            estimated_kwp = max(0.3, ratios[idx_p98])
            if not has_prod_sensor:
                estimated_kwp *= 1.15
        else:
            estimated_kwp = 0.0
        clear_ref_kw = [kw * estimated_kwp for kw in clear_per_kwp]

    # Compute daily clearness index first (robust for morning East & evening West hours)
    day_actual: Dict[str, float] = defaultdict(float)
    day_clear: Dict[str, float] = defaultdict(float)
    for r, kw_act, kw_clr in zip(records, ref_series, clear_ref_kw):
        dt_h = max(1, r.step_minutes) / 60.0
        d_key = r.timestamp.date().isoformat()
        day_actual[d_key] += kw_act * dt_h
        day_clear[d_key] += kw_clr * dt_h

    day_kt: Dict[str, float] = {}
    for d_key, clr_kwh in day_clear.items():
        if estimated_kwp > 0.05 and clr_kwh > 0.25 and has_prod_sensor:
            raw_kt = day_actual[d_key] / clr_kwh
            day_kt[d_key] = min(1.08, max(0.14, raw_kt))
        elif estimated_kwp > 0.05 and clr_kwh > 0.25 and day_actual[d_key] > 0.05:
            # Export-only proxy: scale gently around typical French clearness
            raw_kt = (day_actual[d_key] / clr_kwh) * 1.35 + 0.18
            day_kt[d_key] = min(1.02, max(0.20, raw_kt))
        else:
            day_kt[d_key] = DEFAULT_CLEARNESS_INDEX

    # Hourly clearness blends actual hourly ratio (when existing sun is strong) with daily clearness
    hourly_kt: List[float] = []
    min_strong_kw = max(0.15, 0.25 * estimated_kwp)
    for r, kw_act, kw_clr in zip(records, ref_series, clear_ref_kw):
        d_kt = day_kt.get(r.timestamp.date().isoformat(), DEFAULT_CLEARNESS_INDEX)
        if has_prod_sensor and estimated_kwp > 0.05 and kw_clr > min_strong_kw:
            h_kt = min(1.12, max(0.10, kw_act / kw_clr))
            hourly_kt.append(0.75 * h_kt + 0.25 * d_kt)
        else:
            hourly_kt.append(d_kt)

    return hourly_kt, round(estimated_kwp, 2), has_prod_sensor


def synthesize_added_solar_kwh(
    records: List[HourlyRecord],
    clearness_factors: List[float],
    south_kwp: float,
    east_kwp: float,
    west_kwp: float,
    tilt_deg: float = 30.0,
    latitude_deg: float = 46.5,
) -> Tuple[List[float], List[float], List[float]]:
    """
    Generates realistic interval kWh production arrays for added South, East, and West panels,
    calibrated to the user's real hourly sky clearness history.
    """
    n = len(records)
    added_south = [0.0] * n
    added_east = [0.0] * n
    added_west = [0.0] * n

    if south_kwp <= 0.0 and east_kwp <= 0.0 and west_kwp <= 0.0:
        return added_south, added_east, added_west

    for idx, (r, kt) in enumerate(zip(records, clearness_factors)):
        dt_h = max(1, r.step_minutes) / 60.0
        if south_kwp > 0.0:
            kw_s = clear_sky_poa_kw_per_kwp(
                r.timestamp, 180.0, tilt_deg, latitude_deg, r.step_minutes
            )
            added_south[idx] = south_kwp * kw_s * kt * dt_h
        if east_kwp > 0.0:
            kw_e = clear_sky_poa_kw_per_kwp(
                r.timestamp, 90.0, tilt_deg, latitude_deg, r.step_minutes
            )
            added_east[idx] = east_kwp * kw_e * kt * dt_h
        if west_kwp > 0.0:
            kw_w = clear_sky_poa_kw_per_kwp(
                r.timestamp, 270.0, tilt_deg, latitude_deg, r.step_minutes
            )
            added_west[idx] = west_kwp * kw_w * kt * dt_h

    return added_south, added_east, added_west
