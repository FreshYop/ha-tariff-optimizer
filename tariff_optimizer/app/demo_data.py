from __future__ import annotations

import math
import random
from datetime import datetime, timedelta
from typing import List

from app.models import HourlyRecord
from app.tempo import build_realistic_tempo_fallback


def generate_realistic_demo_dataset(days: int = 365, seed: int = 42) -> List[HourlyRecord]:
    """
    Generates a physically realistic 1-year hourly dataset for a French home equipped with:
      - 6 kWp rooftop solar PV (export surplus on sunny midday hours)
      - Electric Vehicle (~13 500 km/yr -> ~2 400 kWh/yr, mostly evening/night charging with some daytime charges)
      - Electric heating / heat pump (~3 800 kWh/yr, strongly correlated with outdoor temperature & cold snaps)
      - Freezer (~360 kWh/yr steady cycling load)
      - Domestic appliances & baseload (~2 600 kWh/yr: water heater, cooking, laundry, IT/home lab)
      - Realistic hourly peak power (kW) for kVA optimization analysis
    """
    rng = random.Random(seed)
    end_dt = datetime.now().replace(minute=0, second=0, microsecond=0)
    start_dt = end_dt - timedelta(hours=days * 24 - 1)

    tempo_cal = build_realistic_tempo_fallback(start_dt.date(), end_dt.date())
    records: List[HourlyRecord] = []

    # Pre-generate daily weather cloudiness & cold-snap factor
    daily_cloud: dict = {}
    daily_cold_snap: dict = {}
    cur_date = start_dt.date()
    while cur_date <= end_dt.date():
        iso = cur_date.isoformat()
        color = tempo_cal.get(iso, "BLUE")
        # Red days happen during cold clear/anticyclonic snaps -> high heating, moderate sun!
        if color == "RED":
            daily_cold_snap[iso] = rng.uniform(1.35, 1.75)
            daily_cloud[iso] = rng.uniform(0.55, 0.95)
        elif color == "WHITE":
            daily_cold_snap[iso] = rng.uniform(1.10, 1.35)
            daily_cloud[iso] = rng.uniform(0.35, 0.85)
        else:
            daily_cold_snap[iso] = rng.uniform(0.82, 1.12)
            daily_cloud[iso] = rng.uniform(0.30, 1.00)
        cur_date += timedelta(days=1)

    # Plan realistic EV charging sessions (3 to 4 times per week)
    ev_schedule: dict[datetime, float] = {}
    day_cursor = start_dt.date()
    while day_cursor <= end_dt.date():
        # Charge ~every 2 days (Mon, Wed, Fri, sometimes Sun)
        if day_cursor.weekday() in (0, 2, 4) or (day_cursor.weekday() == 6 and rng.random() < 0.45):
            kwh_needed = rng.uniform(11.0, 22.0)
            # Mix of habits: 55% plugged in around 18h-20h (partly HP!), 35% after 22h, 10% weekend midday
            r = rng.random()
            if day_cursor.weekday() >= 5 and r < 0.35:
                start_h = rng.choice([11, 12, 13])
            elif r < 0.55:
                start_h = rng.choice([18, 19, 20])
            else:
                start_h = rng.choice([22, 23, 0])
            power_kw = rng.choice([3.6, 5.5, 7.0])
            remaining = kwh_needed
            dt_h = datetime(day_cursor.year, day_cursor.month, day_cursor.day, start_h)
            while remaining > 0.05:
                chunk = min(power_kw, remaining)
                ev_schedule[dt_h] = ev_schedule.get(dt_h, 0.0) + chunk
                remaining -= chunk
                dt_h += timedelta(hours=1)
        day_cursor += timedelta(days=1)

    for i in range(days * 24):
        ts = start_dt + timedelta(hours=i)
        d_iso = ts.date().isoformat()
        h = ts.hour
        doy = ts.timetuple().tm_yday
        is_weekend = ts.weekday() >= 5
        color = tempo_cal.get(d_iso, "BLUE")

        # Seasonal factor: 1.0 in mid-January (doy ~15), 0.0 in mid-July (doy ~196)
        winter_factor = 0.5 * (1.0 + math.cos(2.0 * math.pi * (doy - 15) / 365.0))
        summer_factor = 1.0 - winter_factor

        # 1. Solar PV production (6 kWp)
        solar_prod = 0.0
        sunrise = 8.2 - 2.3 * summer_factor
        sunset = 16.8 + 4.0 * summer_factor
        if sunrise < h + 0.5 < sunset:
            day_progress = (h + 0.5 - sunrise) / (sunset - sunrise)
            bell = math.sin(math.pi * day_progress) ** 1.35
            peak_kw = 2.0 + 3.4 * summer_factor
            solar_prod = max(0.0, peak_kw * bell * daily_cloud[d_iso] * rng.uniform(0.90, 1.08))

        # 2. Freezer (steady ~40W average with slight summer increase + 2-day realistic defrost/door-ajar event)
        freezer_kwh = (0.036 + 0.012 * summer_factor) * rng.uniform(0.85, 1.15)
        days_from_end = (end_dt.date() - ts.date()).days
        if days_from_end in (6, 7):
            freezer_kwh *= 2.35  # Realistic frost / door-seal anomaly (~+1.1 kWh/day)

        # 3. Heating (heat pump / electric radiators, active when winter_factor > 0.32)
        heating_kwh = 0.0
        if winter_factor > 0.30:
            base_heat = ((winter_factor - 0.30) / 0.70) ** 1.5 * 1.45 * daily_cold_snap[d_iso]
            # Higher heating demand morning (6-9h) & evening (17-22h), setback at night
            if 6 <= h <= 9:
                tod_mult = 1.35
            elif 17 <= h <= 22:
                tod_mult = 1.45
            elif 0 <= h <= 5:
                tod_mult = 0.72
            else:
                tod_mult = 0.85 if not is_weekend else 1.05
            heating_kwh = max(0.0, base_heat * tod_mult * rng.uniform(0.80, 1.22))

        # 4. EV charging
        ev_kwh = ev_schedule.get(ts, 0.0)

        # 5. Household baseload + appliances (cooking, laundry, water heater, home server)
        # Subtle +55W standby drift in the last 30 days (e.g. forgotten server/dehumidifier) for demo diagnostics
        standby_drift = 0.055 if days_from_end < 30 else 0.0
        baseload = 0.22 + standby_drift + rng.uniform(-0.03, 0.04)  # Home lab, box, VMC, fridge, standby
        activity = 0.0
        if h in (7, 8):
            activity += rng.uniform(0.25, 0.65)
        elif h in (12, 13):
            activity += rng.uniform(0.35, 1.10) if is_weekend else rng.uniform(0.10, 0.40)
        elif h in (18, 19, 20, 21):
            activity += rng.uniform(0.45, 1.35)
        elif h in (1, 2, 3):
            # Hot water tank recharge (~2.2 kWh spread across 2 night hours)
            if h in (2, 3):
                activity += rng.uniform(0.75, 1.15)
        # Occasional laundry / dishwasher cycle during day/evening
        if h in (10, 14, 19, 20) and rng.random() < (0.28 if is_weekend else 0.14):
            activity += rng.uniform(0.8, 1.5)

        other_kwh = baseload + activity
        gross_load_kwh = freezer_kwh + heating_kwh + ev_kwh + other_kwh

        # Net grid balance (self-consumption happens instantly behind the meter)
        net_grid = gross_load_kwh - solar_prod
        if net_grid >= 0:
            grid_import = net_grid
            grid_export = 0.0
        else:
            grid_import = 0.0
            grid_export = -net_grid

        # Realistic instantaneous peak power during the hour (typically 1.15x - 1.55x hourly avg for cycling loads)
        peak_multiplier = 1.18 if ev_kwh > 2.0 else rng.uniform(1.15, 1.55)
        peak_power_kw = round(grid_import * peak_multiplier, 3)

        records.append(
            HourlyRecord(
                timestamp=ts,
                grid_import_kwh=round(grid_import, 4),
                grid_export_kwh=round(grid_export, 4),
                solar_production_kwh=round(solar_prod, 4),
                ev_kwh=round(ev_kwh, 4),
                heating_kwh=round(heating_kwh, 4),
                freezer_kwh=round(freezer_kwh, 4),
                peak_power_kw=peak_power_kw,
                tempo_color=color,
            )
        )

    return records
