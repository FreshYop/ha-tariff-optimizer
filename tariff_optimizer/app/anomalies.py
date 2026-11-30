from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, timedelta
from typing import Dict, List

from app.models import (
    AnomalyAnalysis,
    ApplianceAnomaly,
    HourlyRecord,
    MonthlyBaseloadPoint,
)

# Quiet nocturnal window for standby baseload analysis (01:00 -> 05:59)
NIGHT_HOURS = (1, 2, 3, 4, 5)
DRIFT_THRESHOLD_PCT = 15.0
MIN_DRIFT_WATTS = 15.0

APPLIANCE_RULES = (
    ("freezer", "Congélateur", 0.15, 0.05),
    ("other", "Talon & Autres usages", 1.80, 0.35),
    ("heating", "Chauffage", 4.00, 0.80),
    ("ev", "Véhicule Électrique", 8.00, 1.50),
)


def _percentile(sorted_vals: List[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * p
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def analyze_anomalies(
    records: List[HourlyRecord],
    avg_kwh_price_eur: float = 0.20,
) -> AnomalyAnalysis:
    """
    Detects:
      1. Sustained nocturnal standby baseload (talon nocturne) drift via monthly P10
         during 01:00-05:59 excluding EV and heating loads (> +15% & >= +15 W).
      2. Daily per-appliance spikes/drifts exceeding rolling 30-day mean + 2.5 * std.
    """
    if not records:
        return AnomalyAnalysis(
            current_baseload_watts=0.0,
            reference_baseload_watts=0.0,
            baseload_drift_pct=0.0,
            baseload_drift_detected=False,
            estimated_annual_baseload_kwh=0.0,
            estimated_annual_baseload_cost_eur=0.0,
            extra_drift_cost_eur_per_year=0.0,
            monthly_baseload=[],
            appliance_anomalies=[],
            recent_anomalies_count=0,
            total_anomalies_count=0,
            has_active_alert=False,
        )

    # 1. Monthly nocturnal standby power (W) excluding EV and heating
    night_samples_by_month: Dict[str, List[float]] = defaultdict(list)
    daily_appliances: Dict[str, Dict[str, float]] = defaultdict(
        lambda: {"freezer": 0.0, "other": 0.0, "heating": 0.0, "ev": 0.0}
    )

    for r in records:
        dt_hours = max(1, r.step_minutes) / 60.0
        d_key = r.timestamp.date().isoformat()
        sub_sum = r.ev_kwh + r.heating_kwh + r.freezer_kwh
        other_kwh = max(0.0, r.grid_import_kwh - sub_sum)

        day_b = daily_appliances[d_key]
        day_b["freezer"] += max(0.0, r.freezer_kwh)
        day_b["heating"] += max(0.0, r.heating_kwh)
        day_b["ev"] += max(0.0, r.ev_kwh)
        day_b["other"] += other_kwh

        if r.timestamp.hour in NIGHT_HOURS:
            # Exclude controlled night EV charging & heating so standby baseload stays clean
            standby_kwh = max(0.0, r.grid_import_kwh - r.ev_kwh - r.heating_kwh)
            standby_watts = (standby_kwh / dt_hours) * 1000.0
            night_samples_by_month[r.timestamp.strftime("%Y-%m")].append(standby_watts)

    sorted_months = sorted(night_samples_by_month.keys())
    raw_monthly: List[tuple[str, float, float]] = []
    for m in sorted_months:
        samples = sorted(night_samples_by_month[m])
        p10 = _percentile(samples, 0.10)
        p50 = _percentile(samples, 0.50)
        raw_monthly.append((m, p10, p50))

    if raw_monthly:
        # Reference baseload: median of the lowest half of months (excluding the latest month if >= 3 months)
        # so a recent drift does not pull up the reference baseline.
        ref_pool = [p10 for _, p10, _ in (raw_monthly[:-1] if len(raw_monthly) >= 3 else raw_monthly)]
        ref_pool_sorted = sorted(ref_pool)
        lower_half = ref_pool_sorted[: max(1, (len(ref_pool_sorted) + 1) // 2)]
        reference_watts = _percentile(lower_half, 0.50)
        current_watts = raw_monthly[-1][1]
    else:
        reference_watts = 0.0
        current_watts = 0.0

    monthly_baseload: List[MonthlyBaseloadPoint] = []
    for m, p10, p50 in raw_monthly:
        is_drift = (
            reference_watts > 1.0
            and ((p10 - reference_watts) / reference_watts * 100.0) > DRIFT_THRESHOLD_PCT
            and (p10 - reference_watts) >= MIN_DRIFT_WATTS
        )
        monthly_baseload.append(
            MonthlyBaseloadPoint(
                month=m,
                p10_watts=round(p10, 1),
                p50_watts=round(p50, 1),
                is_drift=is_drift,
            )
        )

    drift_pct = (
        ((current_watts - reference_watts) / reference_watts * 100.0)
        if reference_watts > 1.0
        else 0.0
    )
    baseload_drift_detected = bool(monthly_baseload and monthly_baseload[-1].is_drift)

    eff_price = avg_kwh_price_eur if avg_kwh_price_eur > 0.01 else 0.20
    annual_baseload_kwh = current_watts * 8.76
    annual_baseload_cost = annual_baseload_kwh * eff_price
    extra_watts = max(0.0, current_watts - reference_watts) if baseload_drift_detected else 0.0
    extra_drift_cost = extra_watts * 8.76 * eff_price

    # 2. Per-appliance rolling 30-day z-score anomaly detection
    sorted_days = sorted(daily_appliances.keys())
    anomalies: List[ApplianceAnomaly] = []

    for key, label, min_excess_kwh, min_std_kwh in APPLIANCE_RULES:
        series = [daily_appliances[d][key] for d in sorted_days]
        if sum(series) < min_excess_kwh * 3:
            continue

        for idx in range(14, len(sorted_days)):
            window = series[max(0, idx - 30) : idx]
            # For seasonal loads like heating, skip dormant zero-usage stretches
            mean_val = sum(window) / len(window)
            if key in ("heating", "ev") and mean_val < 0.2:
                continue

            variance = sum((x - mean_val) ** 2 for x in window) / max(1, len(window))
            std_val = max(math.sqrt(variance), min_std_kwh)
            val = series[idx]
            excess = val - mean_val

            if excess >= min_excess_kwh and val > mean_val + 2.5 * std_val:
                z_score = excess / std_val
                severity = "critical" if z_score >= 4.0 else "warning"
                pct_over = (excess / mean_val * 100.0) if mean_val > 0.05 else 100.0
                anomalies.append(
                    ApplianceAnomaly(
                        date=sorted_days[idx],
                        appliance_key=key,
                        appliance_label=label,
                        daily_kwh=round(val, 2),
                        rolling_mean_kwh=round(mean_val, 2),
                        z_score=round(z_score, 2),
                        excess_kwh=round(excess, 2),
                        severity=severity,
                        message=(
                            f"{label} : {val:.2f} kWh vs moyenne 30j de {mean_val:.2f} kWh "
                            f"(+{pct_over:.0f} %, {z_score:.1f}σ)."
                        ),
                    )
                )

    # Sort newest first
    anomalies.sort(key=lambda a: (a.date, a.z_score), reverse=True)
    total_anomalies = len(anomalies)

    latest_date = date.fromisoformat(sorted_days[-1])
    recent_cutoff = (latest_date - timedelta(days=14)).isoformat()
    recent_count = sum(1 for a in anomalies if a.date >= recent_cutoff)

    return AnomalyAnalysis(
        current_baseload_watts=round(current_watts, 1),
        reference_baseload_watts=round(reference_watts, 1),
        baseload_drift_pct=round(drift_pct, 1),
        baseload_drift_detected=baseload_drift_detected,
        estimated_annual_baseload_kwh=round(annual_baseload_kwh, 1),
        estimated_annual_baseload_cost_eur=round(annual_baseload_cost, 2),
        extra_drift_cost_eur_per_year=round(extra_drift_cost, 2),
        monthly_baseload=monthly_baseload,
        appliance_anomalies=anomalies[:25],
        recent_anomalies_count=recent_count,
        total_anomalies_count=total_anomalies,
        has_active_alert=baseload_drift_detected or recent_count > 0,
    )
