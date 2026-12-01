from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from app.anomalies import analyze_anomalies
from app.models import (
    ApplianceBreakdown,
    BatteryAnalysis,
    BatteryDailyPoint,
    BatteryHourlyPoint,
    BatteryMonthlyPoint,
    BatteryTariffRoi,
    BreakEvenAnalysis,
    DatasetSummary,
    ExpensiveDay,
    HourlyProfilePoint,
    HourlyRecord,
    KvaTierAnalysis,
    SimulationResponse,
    SolarHourlyCurvePoint,
    SolarMonthlyCurvePoint,
    SolarOrientationScenario,
    SolarProductionAnalysis,
    SolarSummary,
    TariffDefinition,
    TariffResult,
    TempoColor,
    WhatIfParams,
)
from app.solar import extract_weather_calibration, synthesize_added_solar_kwh

KVA_TIERS = [6, 9, 12, 15]


@dataclass
class _WorkingHour:
    timestamp: datetime
    day_key: str
    month_key: str
    hour: int
    minute: int
    weekday: int
    step_minutes: int
    tempo_color: TempoColor
    grid_import: float
    grid_export: float
    ev: float
    heating: float
    freezer: float
    other: float
    peak_power_kw: float
    solar_production: float = 0.0


@dataclass
class _BatteryHourTrace:
    day_key: str
    month_key: str
    hour: int
    tempo_color: TempoColor
    soc_pct: float
    charged_solar_kwh: float
    charged_grid_kwh: float
    discharged_kwh: float


def _effective_tempo_color(
    ts: datetime,
    color_by_date: Dict[str, TempoColor],
    fallback: TempoColor,
) -> TempoColor:
    """Official EDF Tempo day runs from 06:00 to 06:00 the next day."""
    if ts.hour < 6:
        prev_day = (ts.date() - timedelta(days=1)).isoformat()
        return color_by_date.get(prev_day, fallback)
    return color_by_date.get(ts.date().isoformat(), fallback)


def _minute_in_windows(hour: int, minute: int, windows: List[str]) -> bool:
    """Checks if (hour, minute) falls inside any 'HH:MM-HH:MM' window (supports midnight wrap-around)."""
    cur = hour * 60 + minute
    for win in windows:
        parts = win.strip().split("-")
        if len(parts) != 2:
            continue
        try:
            sh, sm = (int(x) for x in parts[0].strip().split(":"))
            eh, em = (int(x) for x in parts[1].strip().split(":"))
        except ValueError:
            continue
        start_m = sh * 60 + sm
        end_m = eh * 60 + em
        if start_m < end_m:
            if start_m <= cur < end_m:
                return True
        else:
            # Overnight wrap-around (e.g. 22:30-06:30)
            if cur >= start_m or cur < end_m:
                return True
    return False


def _is_in_super_hc(tariff: TariffDefinition, hour: int, minute: int) -> bool:
    if tariff.super_hc_windows:
        return _minute_in_windows(hour, minute, tariff.super_hc_windows)
    return hour in tariff.super_hc_hours


def _is_in_hc(tariff: TariffDefinition, hour: int, minute: int, default_hours: Optional[List[int]] = None) -> bool:
    if tariff.hc_windows:
        return _minute_in_windows(hour, minute, tariff.hc_windows)
    hc_list = tariff.hc_hours if tariff.hc_hours else (default_hours or [])
    return hour in hc_list


def get_hourly_rate(
    tariff: TariffDefinition,
    hour: int,
    weekday: int,
    tempo_color: TempoColor,
    minute: int = 0,
) -> Tuple[float, str]:
    """Returns (price_eur_per_kwh, slot_category) where category in {base, hp, hc, super_hc, red_hp}."""
    if tariff.type == "base":
        return tariff.rates["base"], "base"

    if tariff.type == "tou":
        if _is_in_super_hc(tariff, hour, minute) and "super_hc" in tariff.rates:
            return tariff.rates["super_hc"], "super_hc"
        if tariff.weekend_as_hc and weekday >= 5:
            return tariff.rates["hc"], "hc"
        if _is_in_hc(tariff, hour, minute):
            return tariff.rates["hc"], "hc"
        return tariff.rates["hp"], "hp"

    if tariff.type == "tempo":
        is_hc = _is_in_hc(tariff, hour, minute, default_hours=[22, 23, 0, 1, 2, 3, 4, 5])
        if tempo_color == "RED":
            return (tariff.rates["red_hc"], "hc") if is_hc else (tariff.rates["red_hp"], "red_hp")
        if tempo_color == "WHITE":
            return (tariff.rates["white_hc"], "hc") if is_hc else (tariff.rates["white_hp"], "hp")
        return (tariff.rates["blue_hc"], "hc") if is_hc else (tariff.rates["blue_hp"], "hp")

    if tariff.type == "peak_days":
        is_hc = _is_in_hc(tariff, hour, minute)
        is_peak_day = tempo_color == "RED"
        if is_peak_day:
            return (tariff.rates["peak_hc"], "hc") if is_hc else (tariff.rates["peak_hp"], "red_hp")
        return (tariff.rates["eco_hc"], "hc") if is_hc else (tariff.rates["eco_hp"], "hp")

    raise ValueError(f"Type de tarif inconnu : {tariff.type}")


def _subscription_for_kva(tariff: TariffDefinition, kva: int, days_count: int) -> float:
    subs = tariff.subscriptions_annual
    if kva in subs:
        annual = subs[kva]
    else:
        nearest = min(subs.keys(), key=lambda k: abs(k - kva))
        annual = subs[nearest]
    return annual * (days_count / 365.0)


def _prepare_working_hours(records: List[HourlyRecord]) -> List[_WorkingHour]:
    color_by_date: Dict[str, TempoColor] = {
        r.timestamp.date().isoformat(): r.tempo_color for r in records
    }
    working: List[_WorkingHour] = []
    for r in records:
        eff_color = _effective_tempo_color(r.timestamp, color_by_date, r.tempo_color)
        sub_sum = r.ev_kwh + r.heating_kwh + r.freezer_kwh
        other = max(0.0, r.grid_import_kwh - sub_sum)
        dt_hours = max(1, r.step_minutes) / 60.0
        peak_kw = (
            r.peak_power_kw
            if r.peak_power_kw is not None
            else round((r.grid_import_kwh / dt_hours) * (1.05 if r.step_minutes <= 30 else 1.25), 3)
        )
        working.append(
            _WorkingHour(
                timestamp=r.timestamp,
                day_key=r.timestamp.date().isoformat(),
                month_key=r.timestamp.strftime("%Y-%m"),
                hour=r.timestamp.hour,
                minute=r.timestamp.minute,
                weekday=r.timestamp.weekday(),
                step_minutes=r.step_minutes,
                tempo_color=eff_color,
                grid_import=max(0.0, r.grid_import_kwh),
                grid_export=max(0.0, r.grid_export_kwh),
                ev=max(0.0, r.ev_kwh),
                heating=max(0.0, r.heating_kwh),
                freezer=max(0.0, r.freezer_kwh),
                other=other,
                peak_power_kw=max(0.0, peak_kw),
                solar_production=max(0.0, r.solar_production_kwh),
            )
        )
    return working


def _apply_added_solar_to_hours(
    hours: List[_WorkingHour],
    added_kwh: List[float],
) -> Tuple[List[_WorkingHour], float, float]:
    """
    Applies additional PV production interval-by-interval before EV/battery/tariff dispatch.
    Extra PV first offsets simultaneous household grid_import (direct self-consumption);
    any remaining surplus increases grid_export.
    Returns (updated_hours, direct_self_consumed_kwh, direct_export_kwh).
    """
    updated: List[_WorkingHour] = []
    direct_self_total = 0.0
    direct_exp_total = 0.0
    for h, extra_raw in zip(hours, added_kwh):
        extra = max(0.0, extra_raw)
        direct_self = min(h.grid_import, extra)
        extra_exp = extra - direct_self
        direct_self_total += direct_self
        direct_exp_total += extra_exp
        updated.append(
            _WorkingHour(
                timestamp=h.timestamp,
                day_key=h.day_key,
                month_key=h.month_key,
                hour=h.hour,
                minute=h.minute,
                weekday=h.weekday,
                step_minutes=h.step_minutes,
                tempo_color=h.tempo_color,
                grid_import=h.grid_import - direct_self,
                grid_export=h.grid_export + extra_exp,
                ev=h.ev,
                heating=h.heating,
                freezer=h.freezer,
                other=h.other,
                peak_power_kw=h.peak_power_kw,
                solar_production=h.solar_production + extra,
            )
        )
    return updated, direct_self_total, direct_exp_total


def _apply_what_if_for_tariff(
    base_hours: List[_WorkingHour],
    tariff: TariffDefinition,
    params: WhatIfParams,
) -> Tuple[List[_WorkingHour], float, float, List[_BatteryHourTrace]]:
    """
    Applies physically conservative What-If adjustments for a specific tariff:
      1. EV charging redirected onto same-day solar export surplus
      2. EV charging shifted from HP into cheapest HC / Super-HC windows
      3. Heating curtailment during Tempo Red HP / Zen Flex peak HP hours
      4. Flexible generic HP load shifted to HC windows
      5. Physical home battery dispatch (charge from surplus, discharge to cover import)
    Returns (transformed_hours, ev_solar_charged_kwh, battery_self_consumed_kwh, battery_trace).
    """
    hours = [
        _WorkingHour(
            timestamp=h.timestamp,
            day_key=h.day_key,
            month_key=h.month_key,
            hour=h.hour,
            minute=h.minute,
            weekday=h.weekday,
            step_minutes=h.step_minutes,
            tempo_color=h.tempo_color,
            grid_import=h.grid_import,
            grid_export=h.grid_export,
            ev=h.ev,
            heating=h.heating,
            freezer=h.freezer,
            other=h.other,
            peak_power_kw=h.peak_power_kw,
            solar_production=h.solar_production,
        )
        for h in base_hours
    ]

    # Group indices by calendar day
    day_indices: Dict[str, List[int]] = defaultdict(list)
    for idx, h in enumerate(hours):
        day_indices[h.day_key].append(idx)

    ev_solar_charged_total = 0.0

    # 1. EV -> Solar surplus redirection (same-day solar export absorption)
    if params.ev_shift_to_solar_pct > 0.0:
        ratio = params.ev_shift_to_solar_pct / 100.0
        for indices in day_indices.values():
            day_export_avail = sum(hours[i].grid_export for i in indices)
            if day_export_avail <= 1e-6:
                continue
            ev_importable = sum(min(hours[i].ev, hours[i].grid_import) for i in indices)
            target_shift = min(ev_importable * ratio, day_export_avail)
            if target_shift <= 1e-6:
                continue

            rem = target_shift
            for i in indices:
                ev_imp = min(hours[i].ev, hours[i].grid_import)
                if ev_imp > 0 and rem > 0:
                    take = min(ev_imp, target_shift * (ev_imp / ev_importable), rem)
                    hours[i].grid_import -= take
                    hours[i].ev -= take
                    rem -= take

            rem_exp = target_shift - rem
            ev_solar_charged_total += rem_exp
            for i in indices:
                if hours[i].grid_export > 0 and rem_exp > 0:
                    take = min(hours[i].grid_export, (target_shift - rem) * (hours[i].grid_export / day_export_avail), rem_exp)
                    hours[i].grid_export -= take
                    rem_exp -= take

    # 2. Heating curtailment during Red HP / Peak HP hours (for tempo & peak_days)
    if params.heating_red_curtailment_pct > 0.0 and tariff.type in ("tempo", "peak_days"):
        curtail_ratio = params.heating_red_curtailment_pct / 100.0
        for h in hours:
            _, slot = get_hourly_rate(tariff, h.hour, h.weekday, h.tempo_color, h.minute)
            if slot == "red_hp" and h.heating > 0 and h.grid_import > 0:
                curtailed = min(h.heating * curtail_ratio, h.grid_import)
                h.heating -= curtailed
                h.grid_import -= curtailed

    # 3. EV HP -> HC/Super-HC shifting & 4. Generic HP -> HC shifting
    has_hc_tiers = tariff.type != "base"
    if has_hc_tiers and (params.ev_shift_to_hc_pct > 0.0 or params.generic_hp_to_hc_pct > 0.0):
        ev_ratio = params.ev_shift_to_hc_pct / 100.0
        gen_ratio = params.generic_hp_to_hc_pct / 100.0

        for indices in day_indices.values():
            hc_targets: List[Tuple[float, int]] = []
            hp_ev_pool = 0.0
            hp_gen_pool = 0.0

            for i in indices:
                h = hours[i]
                rate, slot = get_hourly_rate(tariff, h.hour, h.weekday, h.tempo_color, h.minute)
                if slot in ("hc", "super_hc"):
                    hc_targets.append((rate, i))
                elif slot in ("hp", "red_hp"):
                    if ev_ratio > 0 and h.ev > 0 and h.grid_import > 0:
                        move_ev = min(h.ev, h.grid_import) * ev_ratio
                        h.ev -= move_ev
                        h.grid_import -= move_ev
                        hp_ev_pool += move_ev
                    if gen_ratio > 0 and h.other > 0 and h.grid_import > 0:
                        move_gen = min(h.other, h.grid_import) * gen_ratio
                        h.other -= move_gen
                        h.grid_import -= move_gen
                        hp_gen_pool += move_gen

            if hc_targets and (hp_ev_pool > 1e-6 or hp_gen_pool > 1e-6):
                hc_targets.sort(key=lambda x: x[0])

                # Distribute EV with realistic 7.4 kW charger cap scaled to slot duration
                rem_ev = hp_ev_pool
                for _, idx in hc_targets:
                    if rem_ev <= 1e-6:
                        break
                    slot_cap_kwh = 7.4 * (hours[idx].step_minutes / 60.0)
                    headroom = max(0.0, slot_cap_kwh - hours[idx].ev)
                    add = min(rem_ev, headroom)
                    hours[idx].ev += add
                    hours[idx].grid_import += add
                    rem_ev -= add
                if rem_ev > 1e-6:
                    per_slot = rem_ev / len(hc_targets)
                    for _, idx in hc_targets:
                        hours[idx].ev += per_slot
                        hours[idx].grid_import += per_slot

                if hp_gen_pool > 1e-6:
                    per_slot = hp_gen_pool / len(hc_targets)
                    for _, idx in hc_targets:
                        hours[idx].other += per_slot
                        hours[idx].grid_import += per_slot

    # 5. Physical Home Battery simulation (step-by-step SOC tracking + optional HC arbitrage)
    battery_self_consumed = 0.0
    battery_trace: List[_BatteryHourTrace] = []
    if params.battery_capacity_kwh > 0.0:
        cap = params.battery_capacity_kwh
        max_p_kw = params.battery_max_power_kw
        eff = params.battery_roundtrip_eff
        half_eff = math.sqrt(eff)
        soc = cap * 0.5  # Start at 50% SOC for steady-state annual fairness

        hourly_rates_slots = [
            get_hourly_rate(tariff, h.hour, h.weekday, h.tempo_color, h.minute) for h in hours
        ]
        n_steps = len(hours)
        avg_dt_hours = (hours[0].step_minutes / 60.0) if hours else 1.0
        steps_18h = max(1, int(round(18.0 / avg_dt_hours)))
        steps_20h = max(1, int(round(20.0 / avg_dt_hours)))

        for idx, h in enumerate(hours):
            rate, slot = hourly_rates_slots[idx]
            max_e = max_p_kw * (h.step_minutes / 60.0)
            ch_solar = 0.0
            ch_grid = 0.0
            discharged = 0.0

            # Priority 1: Store solar surplus
            if h.grid_export > 1e-6 and soc < cap:
                max_charge_in = min(h.grid_export, max_e, (cap - soc) / half_eff)
                h.grid_export -= max_charge_in
                soc += max_charge_in * half_eff
                ch_solar = max_charge_in

            # Priority 2 (optional): Solar-aware grid arbitrage charge in HC/Super-HC
            if (
                params.battery_grid_arbitrage
                and slot in ("hc", "super_hc")
                and soc < cap - 1e-6
                and ch_solar < max_e - 1e-6
            ):
                lookahead_end = min(n_steps, idx + steps_18h)
                max_upcoming_rate = max(
                    (hourly_rates_slots[j][0] for j in range(idx + 1, lookahead_end)),
                    default=rate,
                )
                if max_upcoming_rate * eff > rate + 0.05:
                    upcoming_solar_export = sum(
                        hours[j].grid_export for j in range(idx + 1, min(n_steps, idx + steps_20h))
                    )
                    target_soc = max(0.0, cap - upcoming_solar_export * half_eff)
                    if soc < target_soc - 1e-6:
                        rem_energy = max_e - ch_solar
                        grid_ch = min(rem_energy, (target_soc - soc) / half_eff)
                        if grid_ch > 1e-6:
                            h.grid_import += grid_ch
                            soc += grid_ch * half_eff
                            ch_grid = grid_ch

            # Priority 3: Discharge to cover household grid import
            if h.grid_import > 1e-6 and soc > 1e-6 and ch_grid <= 1e-6:
                if params.battery_grid_arbitrage and tariff.type != "base":
                    should_discharge = slot in ("base", "hp", "red_hp")
                else:
                    should_discharge = (
                        slot in ("base", "hp", "red_hp")
                        or rate > params.solar_export_price_eur
                    )
                if should_discharge:
                    max_deliver = min(h.grid_import, max_e, soc * half_eff)
                    h.grid_import -= max_deliver
                    soc -= max_deliver / half_eff
                    discharged = max_deliver
                    battery_self_consumed += max_deliver

            battery_trace.append(
                _BatteryHourTrace(
                    day_key=h.day_key,
                    month_key=h.month_key,
                    hour=h.hour,
                    tempo_color=h.tempo_color,
                    soc_pct=min(100.0, max(0.0, (soc / cap) * 100.0)),
                    charged_solar_kwh=ch_solar,
                    charged_grid_kwh=ch_grid,
                    discharged_kwh=discharged,
                )
            )

    return hours, ev_solar_charged_total, battery_self_consumed, battery_trace


def _simulate_single_tariff(
    base_hours: List[_WorkingHour],
    tariff: TariffDefinition,
    params: WhatIfParams,
    days_count: int,
) -> Tuple[TariffResult, Dict[str, float], Dict[str, float], List[_BatteryHourTrace]]:
    """
    Simulates one tariff across all intervals.
    Returns (TariffResult, daily_costs_by_date, solar_metrics, battery_trace).
    """
    hours, ev_solar_kwh, battery_kwh, battery_trace = _apply_what_if_for_tariff(
        base_hours, tariff, params
    )

    energy_cost = 0.0
    solar_revenue = 0.0
    vb_balance = 0.0
    vb_stored = 0.0
    vb_drawn = 0.0
    vb_turpe_cost = 0.0
    export_remaining = 0.0

    hp_kwh = 0.0
    hc_kwh = 0.0
    super_hc_kwh = 0.0
    red_hp_kwh = 0.0

    monthly_energy: Dict[str, float] = defaultdict(float)
    daily_costs: Dict[str, float] = defaultdict(float)

    app_kwh = {"ev": 0.0, "heating": 0.0, "freezer": 0.0, "other": 0.0}
    app_cost = {"ev": 0.0, "heating": 0.0, "freezer": 0.0, "other": 0.0}

    for h in hours:
        rate, slot = get_hourly_rate(tariff, h.hour, h.weekday, h.tempo_color, h.minute)
        imp = h.grid_import
        exp = h.grid_export

        if slot == "super_hc":
            super_hc_kwh += imp
        elif slot == "hc":
            hc_kwh += imp
        elif slot == "red_hp":
            red_hp_kwh += imp
            hp_kwh += imp
        else:
            hp_kwh += imp

        # Solar surplus / virtual battery accounting
        hour_energy_cost = 0.0
        if params.solar_mode == "virtual_battery":
            if exp > 0:
                vb_balance += exp
                vb_stored += exp
            if imp > 0:
                drawn = min(imp, vb_balance)
                vb_balance -= drawn
                vb_drawn += drawn
                grid_paid = imp - drawn
                t_cost = drawn * params.virtual_battery_turpe_eur
                vb_turpe_cost += t_cost
                hour_energy_cost = grid_paid * rate + t_cost
        else:
            hour_energy_cost = imp * rate
            if exp > 0:
                export_remaining += exp
                if params.solar_mode == "oa_sell":
                    solar_revenue += exp * params.solar_export_price_eur

        energy_cost += hour_energy_cost
        monthly_energy[h.month_key] += hour_energy_cost
        daily_costs[h.day_key] += hour_energy_cost

        # Subtract OA export revenue monthly/daily for accurate net tracking
        if params.solar_mode == "oa_sell" and exp > 0:
            rev = exp * params.solar_export_price_eur
            monthly_energy[h.month_key] -= rev
            daily_costs[h.day_key] -= rev

        # Attribute hour import & cost across sub-metered appliances
        if imp > 1e-6:
            gross_parts = h.ev + h.heating + h.freezer + h.other
            if gross_parts > 1e-6:
                scale = imp / gross_parts
                for key, raw_val in (
                    ("ev", h.ev),
                    ("heating", h.heating),
                    ("freezer", h.freezer),
                    ("other", h.other),
                ):
                    part_kwh = raw_val * scale
                    app_kwh[key] += part_kwh
                    app_cost[key] += hour_energy_cost * (raw_val / gross_parts)
            else:
                app_kwh["other"] += imp
                app_cost["other"] += hour_energy_cost

    subscription_eur = _subscription_for_kva(tariff, params.subscribed_kva, days_count)
    vb_sub_eur = (
        params.virtual_battery_monthly_eur * 12.0 * (days_count / 365.0)
        if params.solar_mode == "virtual_battery"
        else 0.0
    )
    virtual_battery_cost_eur = vb_sub_eur + vb_turpe_cost

    # Distribute fixed subscription evenly across months present
    months_present = sorted(monthly_energy.keys())
    per_month_fixed = (subscription_eur + vb_sub_eur) / max(1, len(months_present))
    monthly_totals = {
        m: round(monthly_energy[m] + per_month_fixed, 2) for m in months_present
    }

    net_total_eur = subscription_eur + energy_cost + vb_sub_eur - solar_revenue
    total_imp_kwh = sum(app_kwh.values())
    avg_kwh_price = (energy_cost / total_imp_kwh) if total_imp_kwh > 1e-6 else 0.0

    labels = {
        "heating": "Chauffage",
        "ev": "Véhicule Électrique",
        "freezer": "Congélateur",
        "other": "Talon & Autres usages",
    }
    total_app_cost = sum(app_cost.values())
    breakdown: List[ApplianceBreakdown] = []
    for key in ("heating", "ev", "other", "freezer"):
        kwh_v = app_kwh[key]
        cost_v = app_cost[key]
        breakdown.append(
            ApplianceBreakdown(
                key=key,
                label=labels[key],
                kwh=round(kwh_v, 1),
                cost_eur=round(cost_v, 2),
                share_kwh_pct=round((kwh_v / total_imp_kwh * 100.0) if total_imp_kwh > 0 else 0.0, 1),
                share_cost_pct=round((cost_v / total_app_cost * 100.0) if total_app_cost > 0 else 0.0, 1),
            )
        )

    result = TariffResult(
        tariff_id=tariff.id,
        name=tariff.name,
        provider=tariff.provider,
        type=tariff.type,
        description=tariff.description,
        subscription_eur=round(subscription_eur, 2),
        energy_cost_eur=round(energy_cost, 2),
        solar_revenue_eur=round(solar_revenue, 2),
        virtual_battery_cost_eur=round(virtual_battery_cost_eur, 2),
        net_total_eur=round(net_total_eur, 2),
        delta_vs_current_eur=0.0,  # Filled once all tariffs are compared
        delta_vs_best_eur=0.0,
        avg_kwh_price_eur=round(avg_kwh_price, 4),
        hp_kwh=round(hp_kwh, 1),
        hc_kwh=round(hc_kwh, 1),
        super_hc_kwh=round(super_hc_kwh, 1),
        red_hp_kwh=round(red_hp_kwh, 1),
        monthly_totals=monthly_totals,
        appliance_breakdown=breakdown,
    )

    solar_metrics = {
        "ev_solar_charged_kwh": ev_solar_kwh,
        "battery_self_consumed_kwh": battery_kwh,
        "virtual_battery_stored_kwh": vb_stored,
        "virtual_battery_drawn_kwh": vb_drawn,
        "export_remaining_kwh": export_remaining,
        "solar_revenue_eur": solar_revenue,
    }
    return result, daily_costs, solar_metrics, battery_trace


def _compute_kva_analysis(
    hours: List[_WorkingHour],
    reference_tariff: TariffDefinition,
    current_kva: int,
    days_count: int,
) -> List[KvaTierAnalysis]:
    max_recorded = max((h.peak_power_kw for h in hours), default=0.0)
    current_sub = _subscription_for_kva(reference_tariff, current_kva, days_count)

    results: List[KvaTierAnalysis] = []
    for tier in KVA_TIERS:
        # Linky trips strictly above subscribed apparent power; assume cos(phi) ~ 0.96 -> kW limit ~ 0.96 * kVA
        kw_limit = tier * 0.96
        exceeded_slots = [h for h in hours if h.peak_power_kw > kw_limit]
        hours_exceeded = int(round(sum(h.step_minutes / 60.0 for h in exceeded_slots)))
        if exceeded_slots and hours_exceeded == 0:
            hours_exceeded = 1
        days_exceeded = len({h.day_key for h in exceeded_slots})
        max_excess = max((h.peak_power_kw - kw_limit for h in exceeded_slots), default=0.0)

        sheddable = 0
        for h in exceeded_slots:
            dt_h = max(1, h.step_minutes) / 60.0
            sheddable_kw = (h.ev + h.heating) / dt_h
            if (h.peak_power_kw - sheddable_kw) <= kw_limit:
                sheddable += 1
        sheddable_pct = (sheddable / len(exceeded_slots) * 100.0) if exceeded_slots else 100.0

        tier_sub = _subscription_for_kva(reference_tariff, tier, days_count)
        delta_sub = tier_sub - current_sub

        if hours_exceeded == 0:
            reco = "Suffisant sans aucun délestage"
        elif hours_exceeded <= 25 and sheddable_pct >= 80.0:
            reco = f"Viable avec délestage HA ({hours_exceeded} h/an faciles à écrêter)"
        elif hours_exceeded <= 80:
            reco = f"Possible avec délesteur actif ({hours_exceeded} h/an de pics)"
        else:
            reco = f"Sous-dimensionné ({hours_exceeded} h/an de dépassement)"

        results.append(
            KvaTierAnalysis(
                kva=tier,
                annual_subscription_eur=round(tier_sub, 2),
                delta_subscription_vs_current_eur=round(delta_sub, 2),
                hours_exceeded=hours_exceeded,
                days_exceeded=days_exceeded,
                max_excess_kw=round(max_excess, 2),
                max_recorded_kw=round(max_recorded, 2),
                sheddable_with_ev_or_heating_pct=round(sheddable_pct, 1),
                recommendation=reco,
            )
        )
    return results


def _compute_breakeven(
    hours: List[_WorkingHour],
    tariffs: List[TariffDefinition],
    subscribed_kva: int,
    days_count: int,
) -> BreakEvenAnalysis:
    base_t = next((t for t in tariffs if t.type == "base"), tariffs[0])
    hphc_t = next((t for t in tariffs if t.type == "tou" and not t.weekend_as_hc), None)
    tempo_t = next((t for t in tariffs if t.type == "tempo"), None)

    total_imp = sum(h.grid_import for h in hours)
    if hphc_t:
        hc_imp = sum(h.grid_import for h in hours if _is_in_hc(hphc_t, h.hour, h.minute))
    else:
        hc_imp = sum(h.grid_import for h in hours if h.hour in (22, 23, 0, 1, 2, 3, 4, 5))
    hc_share_pct = (hc_imp / total_imp * 100.0) if total_imp > 1e-6 else 0.0

    breakeven_pct = 30.0
    if hphc_t and base_t.type == "base" and total_imp > 1e-6:
        p_base = base_t.rates["base"]
        p_hp = hphc_t.rates["hp"]
        p_hc = hphc_t.rates["hc"]
        sub_diff = _subscription_for_kva(hphc_t, subscribed_kva, days_count) - _subscription_for_kva(
            base_t, subscribed_kva, days_count
        )
        denom = p_hp - p_hc
        if denom > 1e-6:
            x = (p_hp - p_base + sub_diff / total_imp) / denom
            breakeven_pct = max(0.0, min(100.0, x * 100.0))

    red_hp_kwh = 0.0
    if tempo_t:
        red_hp_kwh = sum(
            h.grid_import
            for h in hours
            if h.tempo_color == "RED" and not _is_in_hc(tempo_t, h.hour, h.minute, [22, 23, 0, 1, 2, 3, 4, 5])
        )

    return BreakEvenAnalysis(
        current_hc_share_pct=round(hc_share_pct, 1),
        hphc_breakeven_pct=round(breakeven_pct, 1),
        is_hphc_profitable=hc_share_pct >= breakeven_pct,
        tempo_red_hp_share_pct=round((red_hp_kwh / total_imp * 100.0) if total_imp > 0 else 0.0, 2),
        tempo_red_hp_kwh=round(red_hp_kwh, 1),
    )


def run_simulation(
    records: List[HourlyRecord],
    tariffs: List[TariffDefinition],
    params: WhatIfParams,
    source_name: str = "demo",
) -> SimulationResponse:
    if not records:
        raise ValueError("Jeu de données vide : impossible de lancer la simulation.")

    raw_base_hours = _prepare_working_hours(records)
    unique_days = sorted({h.day_key for h in raw_base_hours})
    days_count = max(1, len(unique_days))
    months = sorted({h.month_key for h in raw_base_hours})
    step_minutes = min(h.step_minutes for h in raw_base_hours)
    total_hours_equiv = int(round(sum(h.step_minutes / 60.0 for h in raw_base_hours)))

    # Calibrate local weather clearness and precompute unit 1 kWp South/East/West PV curves once
    existing_configured_kwp = round(
        params.existing_solar_south_kwp
        + params.existing_solar_east_kwp
        + params.existing_solar_west_kwp,
        2,
    )
    clearness_factors, estimated_existing_kwp, has_prod_sensor = extract_weather_calibration(
        records,
        latitude_deg=params.solar_latitude,
        tilt_deg=float(params.solar_add_tilt_deg),
        existing_south_kwp=params.existing_solar_south_kwp,
        existing_east_kwp=params.existing_solar_east_kwp,
        existing_west_kwp=params.existing_solar_west_kwp,
        existing_tilt_deg=float(params.existing_solar_tilt_deg),
    )
    unit_south, unit_east, unit_west = synthesize_added_solar_kwh(
        records=records,
        clearness_factors=clearness_factors,
        south_kwp=1.0,
        east_kwp=1.0,
        west_kwp=1.0,
        tilt_deg=float(params.solar_add_tilt_deg),
        latitude_deg=params.solar_latitude,
    )

    # If user configured existing panels but has no gross PV production sensor, estimate existing production
    existing_prod_is_estimated = False
    if has_prod_sensor:
        existing_prod_series = [h.solar_production for h in raw_base_hours]
    elif existing_configured_kwp > 0.05:
        ex_s, ex_e, ex_w = synthesize_added_solar_kwh(
            records=records,
            clearness_factors=clearness_factors,
            south_kwp=params.existing_solar_south_kwp,
            east_kwp=params.existing_solar_east_kwp,
            west_kwp=params.existing_solar_west_kwp,
            tilt_deg=float(params.existing_solar_tilt_deg),
            latitude_deg=params.solar_latitude,
        )
        existing_prod_series = [
            max(h.grid_export, s + e + w) for h, s, e, w in zip(raw_base_hours, ex_s, ex_e, ex_w)
        ]
        existing_prod_is_estimated = True
    else:
        existing_prod_series = [h.grid_export for h in raw_base_hours]

    added_total_kwp = (
        params.solar_add_south_kwp + params.solar_add_east_kwp + params.solar_add_west_kwp
    )
    if added_total_kwp > 1e-6:
        added_south = [v * params.solar_add_south_kwp for v in unit_south]
        added_east = [v * params.solar_add_east_kwp for v in unit_east]
        added_west = [v * params.solar_add_west_kwp for v in unit_west]
        added_total_series = [s + e + w for s, e, w in zip(added_south, added_east, added_west)]
        base_hours, _, _ = _apply_added_solar_to_hours(raw_base_hours, added_total_series)
    else:
        n_rec = len(records)
        added_south = [0.0] * n_rec
        added_east = [0.0] * n_rec
        added_west = [0.0] * n_rec
        added_total_series = [0.0] * n_rec
        base_hours = raw_base_hours

    # Count Tempo days across calendar days
    day_color_map: Dict[str, TempoColor] = {}
    for r in records:
        day_color_map[r.timestamp.date().isoformat()] = r.tempo_color

    dataset_summary = DatasetSummary(
        source=source_name,
        hours_count=total_hours_equiv,
        days_count=days_count,
        step_minutes=step_minutes,
        start_date=unique_days[0],
        end_date=unique_days[-1],
        total_import_kwh=round(sum(h.grid_import for h in raw_base_hours), 1),
        total_export_kwh=round(sum(h.grid_export for h in raw_base_hours), 1),
        total_solar_prod_kwh=round(sum(h.solar_production for h in raw_base_hours), 1),
        total_ev_kwh=round(sum(h.ev for h in raw_base_hours), 1),
        total_heating_kwh=round(sum(h.heating for h in raw_base_hours), 1),
        total_freezer_kwh=round(sum(h.freezer for h in raw_base_hours), 1),
        tempo_days_blue=sum(1 for c in day_color_map.values() if c == "BLUE"),
        tempo_days_white=sum(1 for c in day_color_map.values() if c == "WHITE"),
        tempo_days_red=sum(1 for c in day_color_map.values() if c == "RED"),
    )

    results: List[TariffResult] = []
    daily_costs_by_tariff: Dict[str, Dict[str, float]] = {}
    solar_metrics_by_tariff: Dict[str, Dict[str, float]] = {}
    battery_traces_by_tariff: Dict[str, List[_BatteryHourTrace]] = {}

    for tariff in tariffs:
        res, daily_costs, solar_m, bat_trace = _simulate_single_tariff(
            base_hours, tariff, params, days_count
        )
        results.append(res)
        daily_costs_by_tariff[tariff.id] = daily_costs
        solar_metrics_by_tariff[tariff.id] = solar_m
        battery_traces_by_tariff[tariff.id] = bat_trace

    results.sort(key=lambda r: r.net_total_eur)
    best = results[0]

    current_id = (
        params.current_tariff_id
        if any(r.tariff_id == params.current_tariff_id for r in results)
        else results[-1].tariff_id
    )
    current = next(r for r in results if r.tariff_id == current_id)

    for r in results:
        r.delta_vs_current_eur = round(r.net_total_eur - current.net_total_eur, 2)
        r.delta_vs_best_eur = round(r.net_total_eur - best.net_total_eur, 2)

    annual_savings = round(current.net_total_eur - best.net_total_eur, 2)

    # Hourly average profile (24h): aggregate per (day_key, hour) first so 30-min slots yield true kWh/hour
    day_hour_totals: Dict[Tuple[str, int], Dict[str, float]] = defaultdict(
        lambda: {"imp": 0.0, "exp": 0.0, "ev": 0.0, "heat": 0.0, "frz": 0.0, "oth": 0.0}
    )
    for h in base_hours:
        b = day_hour_totals[(h.day_key, h.hour)]
        b["imp"] += h.grid_import
        b["exp"] += h.grid_export
        b["ev"] += h.ev
        b["heat"] += h.heating
        b["frz"] += h.freezer
        b["oth"] += h.other

    by_hour_agg: Dict[int, List[Dict[str, float]]] = defaultdict(list)
    for (_, hr), vals in day_hour_totals.items():
        by_hour_agg[hr].append(vals)

    hourly_profile: List[HourlyProfilePoint] = []
    for hr in range(24):
        pts = by_hour_agg.get(hr, [])
        n = max(1, len(pts))
        hourly_profile.append(
            HourlyProfilePoint(
                hour=hr,
                grid_import_kwh=round(sum(p["imp"] for p in pts) / n, 3),
                grid_export_kwh=round(sum(p["exp"] for p in pts) / n, 3),
                ev_kwh=round(sum(p["ev"] for p in pts) / n, 3),
                heating_kwh=round(sum(p["heat"] for p in pts) / n, 3),
                freezer_kwh=round(sum(p["frz"] for p in pts) / n, 3),
                other_kwh=round(sum(p["oth"] for p in pts) / n, 3),
            )
        )

    # Top 10 most expensive days (sorted by current contract cost)
    day_totals: Dict[str, Dict[str, float]] = defaultdict(
        lambda: {"imp": 0.0, "ev": 0.0, "heat": 0.0, "exp": 0.0}
    )
    for h in base_hours:
        d = day_totals[h.day_key]
        d["imp"] += h.grid_import
        d["ev"] += h.ev
        d["heat"] += h.heating
        d["exp"] += h.grid_export

    tempo_id = next((t.id for t in tariffs if t.type == "tempo"), best.tariff_id)
    cur_daily = daily_costs_by_tariff[current_id]
    best_daily = daily_costs_by_tariff[best.tariff_id]
    tempo_daily = daily_costs_by_tariff[tempo_id]

    expensive_days: List[ExpensiveDay] = []
    for d_key, vals in day_totals.items():
        expensive_days.append(
            ExpensiveDay(
                date=d_key,
                tempo_color=day_color_map.get(d_key, "BLUE"),
                total_kwh=round(vals["imp"], 1),
                ev_kwh=round(vals["ev"], 1),
                heating_kwh=round(vals["heat"], 1),
                export_kwh=round(vals["exp"], 1),
                cost_current_eur=round(cur_daily.get(d_key, 0.0), 2),
                cost_best_eur=round(best_daily.get(d_key, 0.0), 2),
                cost_tempo_eur=round(tempo_daily.get(d_key, 0.0), 2),
            )
        )
    expensive_days.sort(key=lambda d: d.cost_current_eur, reverse=True)
    top_expensive_days = expensive_days[:10]

    # kVA analysis using current tariff's subscription grid
    current_tariff_def = next(t for t in tariffs if t.id == current_id)
    kva_analysis = _compute_kva_analysis(base_hours, current_tariff_def, params.subscribed_kva, days_count)

    # Break-even analysis
    breakeven = _compute_breakeven(base_hours, tariffs, params.subscribed_kva, days_count)

    # Solar summary from the best tariff's simulation
    best_solar = solar_metrics_by_tariff[best.tariff_id]
    solar_summary = SolarSummary(
        total_import_kwh=round(sum(h.grid_import for h in base_hours), 1),
        total_export_kwh=round(sum(h.grid_export for h in base_hours), 1),
        battery_self_consumed_kwh=round(best_solar["battery_self_consumed_kwh"], 1),
        ev_solar_charged_kwh=round(best_solar["ev_solar_charged_kwh"], 1),
        virtual_battery_stored_kwh=round(best_solar["virtual_battery_stored_kwh"], 1),
        virtual_battery_drawn_kwh=round(best_solar["virtual_battery_drawn_kwh"], 1),
        export_remaining_kwh=round(best_solar["export_remaining_kwh"], 1),
        solar_revenue_eur=round(best_solar["solar_revenue_eur"], 2),
    )

    # Battery purchase ROI & daily/monthly/hourly utilization analysis
    battery_analysis: Optional[BatteryAnalysis] = None
    if params.battery_capacity_kwh > 0.0:
        battery_analysis = _compute_battery_analysis(
            base_hours=base_hours,
            tariffs=tariffs,
            results_with_bat=results,
            traces_by_tariff=battery_traces_by_tariff,
            reference_result=best,
            params=params,
            days_count=days_count,
            months=months,
            day_color_map=day_color_map,
        )

    # Existing solar telemetry + solar panel extension & orientation duel analysis
    best_tariff_def = next(t for t in tariffs if t.id == best.tariff_id)
    solar_analysis = _compute_solar_analysis(
        raw_base_hours=raw_base_hours,
        working_hours=base_hours,
        ref_tariff=best_tariff_def,
        reference_result=best,
        ref_solar_metrics=best_solar,
        params=params,
        days_count=days_count,
        months=months,
        has_prod_sensor=has_prod_sensor,
        existing_prod_is_estimated=existing_prod_is_estimated,
        existing_configured_kwp=existing_configured_kwp,
        estimated_existing_kwp=estimated_existing_kwp,
        existing_prod_series=existing_prod_series,
        battery_analysis=battery_analysis,
        added_south=added_south,
        added_east=added_east,
        added_west=added_west,
        unit_south=unit_south,
        unit_east=unit_east,
        unit_west=unit_west,
    )

    # Nocturnal baseload drift & per-appliance anomaly detection
    anomaly_analysis = analyze_anomalies(records, avg_kwh_price_eur=best.avg_kwh_price_eur or 0.20)

    return SimulationResponse(
        dataset=dataset_summary,
        params=params,
        best_tariff_id=best.tariff_id,
        current_tariff_id=current_id,
        annual_savings_eur=annual_savings,
        tariffs=results,
        months=months,
        kva_analysis=kva_analysis,
        breakeven=breakeven,
        solar_summary=solar_summary,
        hourly_profile=hourly_profile,
        top_expensive_days=top_expensive_days,
        battery_analysis=battery_analysis,
        anomaly_analysis=anomaly_analysis,
        solar_analysis=solar_analysis,
    )


def _compute_battery_analysis(
    base_hours: List[_WorkingHour],
    tariffs: List[TariffDefinition],
    results_with_bat: List[TariffResult],
    traces_by_tariff: Dict[str, List[_BatteryHourTrace]],
    reference_result: TariffResult,
    params: WhatIfParams,
    days_count: int,
    months: List[str],
    day_color_map: Dict[str, TempoColor],
) -> BatteryAnalysis:
    """
    Computes exact battery ROI vs no-battery baseline (including lost OA export revenue
    and roundtrip efficiency losses) plus hourly, monthly, and daily utilization curves.
    """
    cap = params.battery_capacity_kwh
    price = params.battery_price_eur
    lifespan = params.battery_lifespan_years
    annual_scale = 365.0 / max(1, days_count)

    no_bat_params = params.model_copy(update={"battery_capacity_kwh": 0.0})
    baseline_by_id: Dict[str, TariffResult] = {}
    for t in tariffs:
        base_res, _, _, _ = _simulate_single_tariff(base_hours, t, no_bat_params, days_count)
        baseline_by_id[t.id] = base_res

    roi_by_tariff: List[BatteryTariffRoi] = []
    for res in results_with_bat:
        base_res = baseline_by_id[res.tariff_id]
        trace = traces_by_tariff[res.tariff_id]
        discharged_period = sum(pt.discharged_kwh for pt in trace)
        discharged_annual = discharged_period * annual_scale

        net_savings_annual = (base_res.net_total_eur - res.net_total_eur) * annual_scale
        lost_export_annual = (base_res.solar_revenue_eur - res.solar_revenue_eur) * annual_scale
        gross_import_savings_annual = (base_res.energy_cost_eur - res.energy_cost_eur) * annual_scale

        payback = round(price / net_savings_annual, 1) if (price > 0 and net_savings_annual > 1.0) else (0.0 if price == 0 else None)
        net_profit_life = net_savings_annual * lifespan - price
        cycles_per_year = discharged_annual / cap if cap > 0 else 0.0
        total_life_kwh = discharged_annual * lifespan
        lcos = round(price / total_life_kwh, 4) if (price > 0 and total_life_kwh > 1.0) else (0.0 if price == 0 else None)

        roi_by_tariff.append(
            BatteryTariffRoi(
                tariff_id=res.tariff_id,
                tariff_name=res.name,
                cost_without_battery_eur=base_res.net_total_eur,
                cost_with_battery_eur=res.net_total_eur,
                annual_net_savings_eur=round(net_savings_annual, 2),
                lost_export_revenue_eur=round(lost_export_annual, 2),
                gross_import_savings_eur=round(gross_import_savings_annual, 2),
                payback_years=payback,
                net_profit_over_lifespan_eur=round(net_profit_life, 2),
                equivalent_cycles_per_year=round(cycles_per_year, 1),
                lcos_eur_per_kwh=lcos,
            )
        )

    roi_by_tariff.sort(key=lambda r: r.annual_net_savings_eur, reverse=True)

    # Detailed telemetry on the reference (best) tariff
    ref_id = reference_result.tariff_id
    ref_trace = traces_by_tariff[ref_id]
    ref_base = baseline_by_id[ref_id]
    ref_roi = next(r for r in roi_by_tariff if r.tariff_id == ref_id)

    total_ch_solar = sum(pt.charged_solar_kwh for pt in ref_trace)
    total_ch_grid = sum(pt.charged_grid_kwh for pt in ref_trace)
    total_dis = sum(pt.discharged_kwh for pt in ref_trace)

    # 24-hour average SOC & charge/discharge profile (aggregate per day+hour for 30-min compatibility)
    by_day: Dict[str, List[_BatteryHourTrace]] = defaultdict(list)
    by_month: Dict[str, List[_BatteryHourTrace]] = defaultdict(list)
    day_hour_bat: Dict[Tuple[str, int], Dict[str, float]] = defaultdict(
        lambda: {"soc_sum": 0.0, "soc_n": 0.0, "ch_s": 0.0, "ch_g": 0.0, "dis": 0.0}
    )
    for pt in ref_trace:
        by_day[pt.day_key].append(pt)
        by_month[pt.month_key].append(pt)
        dh = day_hour_bat[(pt.day_key, pt.hour)]
        dh["soc_sum"] += pt.soc_pct
        dh["soc_n"] += 1.0
        dh["ch_s"] += pt.charged_solar_kwh
        dh["ch_g"] += pt.charged_grid_kwh
        dh["dis"] += pt.discharged_kwh

    by_hour_agg: Dict[int, List[Dict[str, float]]] = defaultdict(list)
    for (_, hr), vals in day_hour_bat.items():
        by_hour_agg[hr].append(vals)

    hourly_profile: List[BatteryHourlyPoint] = []
    for hr in range(24):
        pts = by_hour_agg.get(hr, [])
        n = max(1, len(pts))
        hourly_profile.append(
            BatteryHourlyPoint(
                hour=hr,
                avg_soc_pct=round(sum(p["soc_sum"] / max(1.0, p["soc_n"]) for p in pts) / n, 1),
                avg_charge_solar_kwh=round(sum(p["ch_s"] for p in pts) / n, 3),
                avg_charge_grid_kwh=round(sum(p["ch_g"] for p in pts) / n, 3),
                avg_discharge_kwh=round(sum(p["dis"] for p in pts) / n, 3),
            )
        )

    # Daily utilization series
    daily_usage: List[BatteryDailyPoint] = []
    days_used = 0
    days_full = 0
    peak_socs: List[float] = []
    month_daily_peaks: Dict[str, List[float]] = defaultdict(list)

    for d_key in sorted(by_day.keys()):
        pts = by_day[d_key]
        soc_min = min(p.soc_pct for p in pts)
        soc_max = max(p.soc_pct for p in pts)
        ch_sol = sum(p.charged_solar_kwh for p in pts)
        ch_grd = sum(p.charged_grid_kwh for p in pts)
        dis = sum(p.discharged_kwh for p in pts)
        cycles = dis / cap if cap > 0 else 0.0

        if dis >= 0.1 * cap:
            days_used += 1
        if soc_max >= 90.0:
            days_full += 1
        peak_socs.append(soc_max)
        month_daily_peaks[d_key[:7]].append(soc_max)

        daily_usage.append(
            BatteryDailyPoint(
                date=d_key,
                tempo_color=day_color_map.get(d_key, "BLUE"),
                soc_min_pct=round(soc_min, 1),
                soc_max_pct=round(soc_max, 1),
                charged_solar_kwh=round(ch_sol, 2),
                charged_grid_kwh=round(ch_grd, 2),
                discharged_kwh=round(dis, 2),
                cycles=round(cycles, 2),
            )
        )

    # Monthly utilization & exact monthly € savings
    monthly_usage: List[BatteryMonthlyPoint] = []
    for m in months:
        pts = by_month.get(m, [])
        ch_sol_m = sum(p.charged_solar_kwh for p in pts)
        ch_grd_m = sum(p.charged_grid_kwh for p in pts)
        dis_m = sum(p.discharged_kwh for p in pts)
        m_peaks = month_daily_peaks.get(m, [0.0])
        m_savings = ref_base.monthly_totals.get(m, 0.0) - reference_result.monthly_totals.get(m, 0.0)
        monthly_usage.append(
            BatteryMonthlyPoint(
                month=m,
                charged_solar_kwh=round(ch_sol_m, 1),
                charged_grid_kwh=round(ch_grd_m, 1),
                discharged_kwh=round(dis_m, 1),
                avg_max_soc_pct=round(sum(m_peaks) / max(1, len(m_peaks)), 1),
                cycles=round(dis_m / cap if cap > 0 else 0.0, 1),
                net_savings_eur=round(m_savings, 2),
            )
        )

    available_solar_surplus = sum(h.grid_export for h in base_hours)
    solar_capture_pct = (
        min(100.0, (total_ch_solar / available_solar_surplus) * 100.0)
        if available_solar_surplus > 1e-6
        else 0.0
    )

    return BatteryAnalysis(
        reference_tariff_id=ref_id,
        reference_tariff_name=reference_result.name,
        capacity_kwh=cap,
        purchase_price_eur=round(price, 2),
        lifespan_years=lifespan,
        roundtrip_eff=params.battery_roundtrip_eff,
        max_power_kw=params.battery_max_power_kw,
        grid_arbitrage_enabled=params.battery_grid_arbitrage,
        available_solar_surplus_kwh=round(available_solar_surplus, 1),
        solar_surplus_capture_pct=round(solar_capture_pct, 1),
        total_charged_solar_kwh=round(total_ch_solar, 1),
        total_charged_grid_kwh=round(total_ch_grid, 1),
        total_discharged_kwh=round(total_dis, 1),
        annual_gross_import_savings_eur=ref_roi.gross_import_savings_eur,
        annual_lost_export_revenue_eur=ref_roi.lost_export_revenue_eur,
        annual_net_savings_eur=ref_roi.annual_net_savings_eur,
        amortized_annual_cost_eur=round(price / lifespan, 2),
        payback_years=ref_roi.payback_years,
        net_profit_over_lifespan_eur=ref_roi.net_profit_over_lifespan_eur,
        lcos_eur_per_kwh=ref_roi.lcos_eur_per_kwh,
        equivalent_full_cycles_per_year=ref_roi.equivalent_cycles_per_year,
        projected_lifetime_cycles=round(ref_roi.equivalent_cycles_per_year * lifespan, 0),
        days_used=days_used,
        days_full_charge=days_full,
        avg_daily_discharged_kwh=round(total_dis / max(1, days_count), 2),
        avg_daily_peak_soc_pct=round(sum(peak_socs) / max(1, len(peak_socs)), 1),
        hourly_profile=hourly_profile,
        monthly_usage=monthly_usage,
        daily_usage=daily_usage,
        roi_by_tariff=roi_by_tariff,
    )


def _compute_solar_analysis(
    raw_base_hours: List[_WorkingHour],
    working_hours: List[_WorkingHour],
    ref_tariff: TariffDefinition,
    reference_result: TariffResult,
    ref_solar_metrics: Dict[str, float],
    params: WhatIfParams,
    days_count: int,
    months: List[str],
    has_prod_sensor: bool,
    existing_prod_is_estimated: bool,
    existing_configured_kwp: float,
    estimated_existing_kwp: float,
    existing_prod_series: List[float],
    battery_analysis: Optional[BatteryAnalysis],
    added_south: List[float],
    added_east: List[float],
    added_west: List[float],
    unit_south: List[float],
    unit_east: List[float],
    unit_west: List[float],
) -> SolarProductionAnalysis:
    """
    Computes:
      1. Existing PV installation performance (production, self-consumption, autoproduction, specific yield, € savings)
      2. Simulated solar panel extension impact (marginal self-consumption, export, € savings, ROI, LCOE)
      3. 24-hour average solar curve (existing + South/East/West added vs gross household load)
      4. 12-month production & net savings breakdown
      5. Orientation duel at equal added kWp & purchase cost (Sud vs Est/Ouest vs Est vs Ouest vs Mix)
    """
    annual_scale = 365.0 / max(1, days_count)
    added_total_kwp = round(
        params.solar_add_south_kwp + params.solar_add_east_kwp + params.solar_add_west_kwp, 2
    )
    price = params.solar_add_price_eur
    lifespan = params.solar_add_lifespan_years

    # 1. Existing solar installation telemetry (measured via PV sensor OR modeled from configured existing panels)
    has_full_existing = has_prod_sensor or existing_prod_is_estimated
    existing_export_kwh = sum(h.grid_export for h in raw_base_hours)
    if has_full_existing:
        existing_prod_kwh = sum(existing_prod_series)
        existing_self_consumed_kwh = sum(
            max(0.0, ex_p - h.grid_export) for ex_p, h in zip(existing_prod_series, raw_base_hours)
        )
        gross_load_kwh = sum(
            h.grid_import + max(0.0, ex_p - h.grid_export)
            for ex_p, h in zip(existing_prod_series, raw_base_hours)
        )
    else:
        existing_prod_kwh = existing_export_kwh
        existing_self_consumed_kwh = 0.0
        gross_load_kwh = sum(h.grid_import for h in raw_base_hours)

    existing_sc_pct = (
        (existing_self_consumed_kwh / existing_prod_kwh * 100.0) if existing_prod_kwh > 1e-6 else 0.0
    )
    existing_auto_pct = (
        (existing_self_consumed_kwh / gross_load_kwh * 100.0) if gross_load_kwh > 1e-6 else 0.0
    )

    ref_kwp_for_yield = existing_configured_kwp if existing_configured_kwp > 0.05 else estimated_existing_kwp
    existing_specific_yield = (
        round((existing_prod_kwh * annual_scale) / ref_kwp_for_yield, 0)
        if (has_full_existing and ref_kwp_for_yield > 0.05 and existing_prod_kwh > 1.0)
        else None
    )

    existing_avoided_eur = 0.0
    existing_export_rev_eur = 0.0
    for h, ex_p in zip(raw_base_hours, existing_prod_series):
        rate, _ = get_hourly_rate(ref_tariff, h.hour, h.weekday, h.tempo_color, h.minute)
        if has_full_existing:
            direct_sc = max(0.0, ex_p - h.grid_export)
            existing_avoided_eur += direct_sc * rate
        if params.solar_mode == "oa_sell":
            existing_export_rev_eur += h.grid_export * params.solar_export_price_eur
        elif params.solar_mode == "virtual_battery":
            existing_export_rev_eur += h.grid_export * max(0.0, rate - params.virtual_battery_turpe_eur)
    existing_annual_savings_eur = (existing_avoided_eur + existing_export_rev_eur) * annual_scale

    # 2. Baseline without added panels on the exact same reference tariff & What-If params
    if added_total_kwp > 1e-6:
        no_add_res, _, no_add_solar_m, _ = _simulate_single_tariff(
            raw_base_hours, ref_tariff, params, days_count
        )
    else:
        no_add_res = reference_result
        no_add_solar_m = ref_solar_metrics

    def _marginal_export(with_m: Dict[str, float], base_m: Dict[str, float], prod: float) -> float:
        if params.solar_mode == "virtual_battery":
            base_net_unconsumed = max(
                0.0, base_m["virtual_battery_stored_kwh"] - base_m["virtual_battery_drawn_kwh"]
            )
            with_net_unconsumed = max(
                0.0, with_m["virtual_battery_stored_kwh"] - with_m["virtual_battery_drawn_kwh"]
            )
            return max(0.0, min(prod, with_net_unconsumed - base_net_unconsumed))
        return max(
            0.0, min(prod, with_m["export_remaining_kwh"] - base_m["export_remaining_kwh"])
        )

    added_total_series = [s + e + w for s, e, w in zip(added_south, added_east, added_west)]
    added_prod_kwh = sum(added_total_series)

    if added_total_kwp > 1e-6 and added_prod_kwh > 1e-6:
        added_export_kwh = _marginal_export(ref_solar_metrics, no_add_solar_m, added_prod_kwh)
        added_self_consumed_kwh = max(0.0, added_prod_kwh - added_export_kwh)

        annual_import_savings = (no_add_res.energy_cost_eur - reference_result.energy_cost_eur) * annual_scale
        annual_export_revenue = (
            reference_result.solar_revenue_eur - no_add_res.solar_revenue_eur
        ) * annual_scale
        annual_net_savings = (no_add_res.net_total_eur - reference_result.net_total_eur) * annual_scale
        amortized_annual_cost = price / lifespan
        payback = (
            round(price / annual_net_savings, 1)
            if (price > 0 and annual_net_savings > 1.0)
            else (0.0 if price == 0 else None)
        )
        lifetime_prod_kwh = added_prod_kwh * annual_scale * lifespan
        lcoe = (
            round(price / lifetime_prod_kwh, 4)
            if (price > 0 and lifetime_prod_kwh > 1.0)
            else (0.0 if price == 0 else None)
        )
        net_profit_life = annual_net_savings * lifespan - price
    else:
        added_export_kwh = 0.0
        added_self_consumed_kwh = 0.0
        annual_import_savings = 0.0
        annual_export_revenue = 0.0
        annual_net_savings = 0.0
        amortized_annual_cost = round(price / lifespan, 2) if price > 0 else 0.0
        payback = None
        lcoe = None
        net_profit_life = 0.0

    bat_solar_ch = battery_analysis.total_charged_solar_kwh if battery_analysis else 0.0
    bat_dis = battery_analysis.total_discharged_kwh if battery_analysis else 0.0

    new_total_prod_kwh = existing_prod_kwh + added_prod_kwh
    if has_full_existing:
        if params.solar_mode == "virtual_battery":
            final_export_kwh = max(
                0.0,
                ref_solar_metrics["virtual_battery_stored_kwh"]
                - ref_solar_metrics["virtual_battery_drawn_kwh"],
            )
        else:
            final_export_kwh = ref_solar_metrics["export_remaining_kwh"]
        total_solar_consumed = max(0.0, min(new_total_prod_kwh, new_total_prod_kwh - final_export_kwh))
        # Account for battery roundtrip losses on solar kWh stored in battery
        solar_delivered_to_load = max(
            0.0, total_solar_consumed - bat_solar_ch * (1.0 - params.battery_roundtrip_eff)
        )
        new_sc_pct = (
            (total_solar_consumed / new_total_prod_kwh * 100.0) if new_total_prod_kwh > 1e-6 else 0.0
        )
        new_auto_pct = (
            min(100.0, (solar_delivered_to_load / gross_load_kwh * 100.0))
            if gross_load_kwh > 1e-6
            else 0.0
        )
    else:
        total_self_consumed = existing_self_consumed_kwh + added_self_consumed_kwh + bat_solar_ch
        new_sc_pct = (
            min(100.0, (total_self_consumed / new_total_prod_kwh * 100.0))
            if new_total_prod_kwh > 1e-6
            else 0.0
        )
        new_auto_pct = (
            min(100.0, (total_self_consumed / gross_load_kwh * 100.0))
            if gross_load_kwh > 1e-6
            else 0.0
        )

    # Combined investment & net annual savings (added PV + battery without double counting)
    has_added_pv = added_total_kwp > 1e-6
    has_battery = params.battery_capacity_kwh > 1e-6 and battery_analysis is not None
    combined_investment = (price if has_added_pv else 0.0) + (
        params.battery_price_eur if has_battery else 0.0
    )
    if has_added_pv and has_battery:
        no_pv_no_bat_params = params.model_copy(update={"battery_capacity_kwh": 0.0})
        base_none_res, _, _, _ = _simulate_single_tariff(
            raw_base_hours, ref_tariff, no_pv_no_bat_params, days_count
        )
        combined_annual_savings = (base_none_res.net_total_eur - reference_result.net_total_eur) * annual_scale
    elif has_added_pv:
        combined_annual_savings = annual_net_savings
    elif has_battery and battery_analysis is not None:
        combined_annual_savings = battery_analysis.annual_net_savings_eur
    else:
        combined_annual_savings = 0.0

    combined_payback = (
        round(combined_investment / combined_annual_savings, 1)
        if (combined_investment > 0 and combined_annual_savings > 1.0)
        else (0.0 if (combined_investment == 0 and (has_added_pv or has_battery)) else None)
    )

    # 3. 24-hour average solar curve (aggregated per day+hour for 30-min compatibility)
    dh_solar: Dict[Tuple[str, int], Dict[str, float]] = defaultdict(
        lambda: {"ex": 0.0, "s": 0.0, "e": 0.0, "w": 0.0, "load": 0.0}
    )
    for h_raw, ex_val, s_v, e_v, w_v in zip(
        raw_base_hours, existing_prod_series, added_south, added_east, added_west
    ):
        b = dh_solar[(h_raw.day_key, h_raw.hour)]
        direct_ex_sc = max(0.0, ex_val - h_raw.grid_export) if has_full_existing else 0.0
        b["ex"] += ex_val
        b["s"] += s_v
        b["e"] += e_v
        b["w"] += w_v
        b["load"] += h_raw.grid_import + direct_ex_sc

    by_hr: Dict[int, List[Dict[str, float]]] = defaultdict(list)
    for (_, hr), vals in dh_solar.items():
        by_hr[hr].append(vals)

    bat_by_hr = (
        {pt.hour: pt for pt in battery_analysis.hourly_profile}
        if battery_analysis is not None
        else {}
    )
    hourly_curve: List[SolarHourlyCurvePoint] = []
    for hr in range(24):
        pts = by_hr.get(hr, [])
        n = max(1, len(pts))
        ex_avg = sum(p["ex"] for p in pts) / n
        s_avg = sum(p["s"] for p in pts) / n
        e_avg = sum(p["e"] for p in pts) / n
        w_avg = sum(p["w"] for p in pts) / n
        load_avg = sum(p["load"] for p in pts) / n
        bat_pt = bat_by_hr.get(hr)
        hourly_curve.append(
            SolarHourlyCurvePoint(
                hour=hr,
                existing_prod_kwh=round(ex_avg, 3),
                added_south_kwh=round(s_avg, 3),
                added_east_kwh=round(e_avg, 3),
                added_west_kwh=round(w_avg, 3),
                total_prod_kwh=round(ex_avg + s_avg + e_avg + w_avg, 3),
                gross_load_kwh=round(load_avg, 3),
                battery_charge_solar_kwh=bat_pt.avg_charge_solar_kwh if bat_pt else 0.0,
                battery_charge_grid_kwh=bat_pt.avg_charge_grid_kwh if bat_pt else 0.0,
                battery_discharge_kwh=bat_pt.avg_discharge_kwh if bat_pt else 0.0,
                battery_soc_pct=bat_pt.avg_soc_pct if bat_pt else 0.0,
            )
        )

    # 4. 12-month production & net savings curve
    m_existing: Dict[str, float] = defaultdict(float)
    m_added: Dict[str, float] = defaultdict(float)
    m_self: Dict[str, float] = defaultdict(float)
    m_exp: Dict[str, float] = defaultdict(float)

    for h_raw, h_work, ex_val, add_v in zip(
        raw_base_hours, working_hours, existing_prod_series, added_total_series
    ):
        mk = h_raw.month_key
        m_existing[mk] += ex_val
        m_added[mk] += add_v
        tot_pv_slot = ex_val + add_v
        m_exp[mk] += h_work.grid_export
        m_self[mk] += max(0.0, tot_pv_slot - h_work.grid_export)

    monthly_curve: List[SolarMonthlyCurvePoint] = []
    for mk in months:
        m_sav = (
            no_add_res.monthly_totals.get(mk, 0.0) - reference_result.monthly_totals.get(mk, 0.0)
            if added_total_kwp > 1e-6
            else 0.0
        )
        monthly_curve.append(
            SolarMonthlyCurvePoint(
                month=mk,
                existing_prod_kwh=round(m_existing[mk], 1),
                added_prod_kwh=round(m_added[mk], 1),
                self_consumed_kwh=round(m_self[mk], 1),
                exported_kwh=round(m_exp[mk], 1),
                added_net_savings_eur=round(m_sav, 2),
            )
        )

    # 5. Orientation duel at equal added kWp & purchase price
    bench_kwp = added_total_kwp if added_total_kwp > 0.05 else 1.6
    bench_price = price if price > 0 else 1800.0
    candidate_configs: List[Tuple[str, str, float, float, float]] = [
        ("south_100", "100 % Sud", bench_kwp, 0.0, 0.0),
        ("east_west_50_50", "50 % Est / 50 % Ouest", 0.0, round(bench_kwp * 0.5, 2), round(bench_kwp * 0.5, 2)),
        ("east_100", "100 % Est", 0.0, bench_kwp, 0.0),
        ("west_100", "100 % Ouest", 0.0, 0.0, bench_kwp),
        (
            "mix_south_ew",
            "50 % Sud / 25 % Est / 25 % Ouest",
            round(bench_kwp * 0.5, 2),
            round(bench_kwp * 0.25, 2),
            round(bench_kwp * 0.25, 2),
        ),
    ]
    if added_total_kwp > 0.05:
        matches_preset = any(
            abs(params.solar_add_south_kwp - s_k) < 0.05
            and abs(params.solar_add_east_kwp - e_k) < 0.05
            and abs(params.solar_add_west_kwp - w_k) < 0.05
            for _, _, s_k, e_k, w_k in candidate_configs
        )
        if not matches_preset:
            candidate_configs.append(
                (
                    "custom",
                    "Votre mix configuré",
                    round(params.solar_add_south_kwp, 2),
                    round(params.solar_add_east_kwp, 2),
                    round(params.solar_add_west_kwp, 2),
                )
            )

    orientation_comparison: List[SolarOrientationScenario] = []
    for sc_id, sc_label, s_k, e_k, w_k in candidate_configs:
        sc_series = [
            us * s_k + ue * e_k + uw * w_k
            for us, ue, uw in zip(unit_south, unit_east, unit_west)
        ]
        sc_prod = sum(sc_series)
        sc_hours, _, _ = _apply_added_solar_to_hours(raw_base_hours, sc_series)
        sc_res, _, sc_solar_m, _ = _simulate_single_tariff(sc_hours, ref_tariff, params, days_count)
        sc_exp = _marginal_export(sc_solar_m, no_add_solar_m, sc_prod)
        sc_self = max(0.0, sc_prod - sc_exp)
        sc_sc_pct = (sc_self / sc_prod * 100.0) if sc_prod > 1e-6 else 0.0
        sc_sav_annual = (no_add_res.net_total_eur - sc_res.net_total_eur) * annual_scale
        sc_payback = (
            round(bench_price / sc_sav_annual, 1)
            if (bench_price > 0 and sc_sav_annual > 1.0)
            else (0.0 if bench_price == 0 else None)
        )
        sc_profit_life = sc_sav_annual * lifespan - bench_price
        orientation_comparison.append(
            SolarOrientationScenario(
                id=sc_id,
                label=sc_label,
                south_kwp=s_k,
                east_kwp=e_k,
                west_kwp=w_k,
                added_prod_kwh=round(sc_prod * annual_scale, 1),
                added_self_consumed_kwh=round(sc_self * annual_scale, 1),
                added_export_kwh=round(sc_exp * annual_scale, 1),
                self_consumption_rate_pct=round(sc_sc_pct, 1),
                annual_net_savings_eur=round(sc_sav_annual, 2),
                payback_years=sc_payback,
                net_profit_lifespan_eur=round(sc_profit_life, 2),
            )
        )

    orientation_comparison.sort(key=lambda s: s.annual_net_savings_eur, reverse=True)

    return SolarProductionAnalysis(
        reference_tariff_id=ref_tariff.id,
        reference_tariff_name=reference_result.name,
        has_production_sensor=has_prod_sensor,
        existing_prod_is_estimated=existing_prod_is_estimated,
        existing_configured_kwp=existing_configured_kwp,
        existing_south_kwp=round(params.existing_solar_south_kwp, 2),
        existing_east_kwp=round(params.existing_solar_east_kwp, 2),
        existing_west_kwp=round(params.existing_solar_west_kwp, 2),
        existing_tilt_deg=params.existing_solar_tilt_deg,
        estimated_existing_kwp=estimated_existing_kwp,
        existing_specific_yield_kwh_per_kwp=existing_specific_yield,
        existing_prod_kwh=round(existing_prod_kwh, 1),
        existing_self_consumed_kwh=round(existing_self_consumed_kwh, 1),
        existing_export_kwh=round(existing_export_kwh, 1),
        existing_self_consumption_rate_pct=round(existing_sc_pct, 1),
        existing_autoproduction_rate_pct=round(existing_auto_pct, 1),
        existing_annual_savings_eur=round(existing_annual_savings_eur, 2),
        added_total_kwp=added_total_kwp,
        added_south_kwp=round(params.solar_add_south_kwp, 2),
        added_east_kwp=round(params.solar_add_east_kwp, 2),
        added_west_kwp=round(params.solar_add_west_kwp, 2),
        purchase_price_eur=round(price, 2),
        lifespan_years=lifespan,
        tilt_deg=params.solar_add_tilt_deg,
        added_prod_kwh=round(added_prod_kwh * annual_scale, 1),
        added_self_consumed_kwh=round(added_self_consumed_kwh * annual_scale, 1),
        added_export_kwh=round(added_export_kwh * annual_scale, 1),
        new_total_prod_kwh=round(new_total_prod_kwh, 1),
        new_self_consumption_rate_pct=round(new_sc_pct, 1),
        new_autoproduction_rate_pct=round(new_auto_pct, 1),
        annual_import_savings_eur=round(annual_import_savings, 2),
        annual_export_revenue_eur=round(annual_export_revenue, 2),
        annual_net_savings_eur=round(annual_net_savings, 2),
        amortized_annual_cost_eur=round(amortized_annual_cost, 2),
        payback_years=payback,
        lcoe_eur_per_kwh=lcoe,
        net_profit_over_lifespan_eur=round(net_profit_life, 2),
        battery_solar_charged_kwh=round(bat_solar_ch, 1),
        battery_discharged_kwh=round(bat_dis, 1),
        combined_investment_eur=round(combined_investment, 2),
        combined_annual_net_savings_eur=round(combined_annual_savings, 2),
        combined_payback_years=combined_payback,
        hourly_curve=hourly_curve,
        monthly_curve=monthly_curve,
        orientation_comparison=orientation_comparison,
    )

