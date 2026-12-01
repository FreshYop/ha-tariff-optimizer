from __future__ import annotations

import math
import operator
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from app.market_catalog import (
    BATTERY_MARKET_OFFERS,
    SOLAR_MARKET_OFFERS,
    TIER_DESCRIPTIONS,
    BatteryMarketOffer,
    SolarMarketOffer,
)
from app.models import (
    AdvisorPlotPoint,
    AdvisorRecommendation,
    AdvisorRequest,
    AdvisorResponse,
    AdvisorScenario,
    HourlyRecord,
    SavingsDecomposition,
    TariffDefinition,
)
from app.simulator import (
    _apply_added_solar_to_hours,
    _apply_what_if_for_tariff,
    _prepare_working_hours,
    _subscription_for_kva,
    get_hourly_rate,
)
from app.solar import extract_weather_calibration, synthesize_added_solar_kwh

# Scientific physical constants
PV_ANNUAL_DEGRADATION = 0.005  # -0.5 % / an (N-Type TopCon / IEC 61215)
BATTERY_ANNUAL_DEGRADATION = 0.015  # -1.5 % / an (LiFePO4 -> ~82 % à 12 ans)
FRANCE_GRID_CO2_KG_PER_KWH = 0.052  # ADEME Base Empreinte mix électrique France (52 gCO2e/kWh)


@dataclass(frozen=True)
class _SolarCandidate:
    key: str
    south_kwp: float
    east_kwp: float
    west_kwp: float
    total_kwp: float
    orientation_label: str
    offer: Optional[SolarMarketOffer]
    price_eur: float


@dataclass(frozen=True)
class _BatteryCandidate:
    key: str
    capacity_kwh: float
    max_power_kw: float
    roundtrip_eff: float
    lifespan_years: int
    grid_arbitrage: bool
    offer: Optional[BatteryMarketOffer]
    price_eur: float


@dataclass
class _TariffPrecomp:
    tariff: TariffDefinition
    rates: List[float]
    slots: List[str]
    sub_eur: float
    max_upcoming_rate_18h: List[float]


@dataclass
class _DispatchResult:
    imp: List[float]
    exp: List[float]
    total_charged_solar_kwh: float
    total_discharged_kwh: float
    available_surplus_kwh: float


def _build_solar_candidates(req: AdvisorRequest) -> List[_SolarCandidate]:
    candidates: List[_SolarCandidate] = [
        _SolarCandidate(
            key="pv_0",
            south_kwp=0.0,
            east_kwp=0.0,
            west_kwp=0.0,
            total_kwp=0.0,
            orientation_label="Aucun ajout",
            offer=None,
            price_eur=0.0,
        )
    ]
    if not req.allow_solar_addition or req.max_solar_kwp <= 0.05:
        return candidates

    for offer in SOLAR_MARKET_OFFERS:
        if offer.kwp > req.max_solar_kwp + 1e-6:
            continue
        price = round(offer.price_for_tier(req.price_tier), 2)
        if req.max_budget_eur > 0 and price > req.max_budget_eur:
            continue

        k = offer.kwp
        half = round(k / 2.0, 2)
        quarter = round(k / 4.0, 2)
        orientations: List[Tuple[str, float, float, float, str]] = [
            ("S", k, 0.0, 0.0, "100 % Sud"),
            ("EW", 0.0, half, round(k - half, 2), "50 % Est / 50 % Ouest"),
            ("W", 0.0, 0.0, k, "100 % Ouest"),
        ]
        if k >= 2.0:
            orientations.append(
                ("SEW", half, quarter, round(k - half - quarter, 2), "50 % Sud / 25 % Est / 25 % Ouest")
            )

        for tag, s_k, e_k, w_k, orient_lbl in orientations:
            candidates.append(
                _SolarCandidate(
                    key=f"{offer.id}_{tag}",
                    south_kwp=s_k,
                    east_kwp=e_k,
                    west_kwp=w_k,
                    total_kwp=k,
                    orientation_label=orient_lbl,
                    offer=offer,
                    price_eur=price,
                )
            )
    return candidates


def _build_battery_candidates(req: AdvisorRequest) -> List[_BatteryCandidate]:
    candidates: List[_BatteryCandidate] = [
        _BatteryCandidate(
            key="bat_0",
            capacity_kwh=0.0,
            max_power_kw=0.0,
            roundtrip_eff=0.89,
            lifespan_years=12,
            grid_arbitrage=False,
            offer=None,
            price_eur=0.0,
        )
    ]
    if not req.allow_battery_purchase:
        return candidates

    for offer in BATTERY_MARKET_OFFERS:
        price = round(offer.price_for_tier(req.price_tier), 2)
        if req.max_budget_eur > 0 and price > req.max_budget_eur:
            continue
        candidates.append(
            _BatteryCandidate(
                key=f"{offer.id}_sol",
                capacity_kwh=offer.capacity_kwh,
                max_power_kw=offer.max_power_kw,
                roundtrip_eff=offer.roundtrip_eff,
                lifespan_years=offer.lifespan_years,
                grid_arbitrage=False,
                offer=offer,
                price_eur=price,
            )
        )
        if req.allow_battery_grid_arbitrage:
            candidates.append(
                _BatteryCandidate(
                    key=f"{offer.id}_arb",
                    capacity_kwh=offer.capacity_kwh,
                    max_power_kw=offer.max_power_kw,
                    roundtrip_eff=offer.roundtrip_eff,
                    lifespan_years=offer.lifespan_years,
                    grid_arbitrage=True,
                    offer=offer,
                    price_eur=price,
                )
            )
    return candidates


def _sliding_window_future_max(arr: List[float], window: int) -> List[float]:
    """O(N) monotonic-queue future max over arr[i+1 : min(N, i+window)] for exact parity with simulator.py."""
    from collections import deque

    n = len(arr)
    out = [0.0] * n
    if n <= 1 or window <= 1:
        return list(arr)
    dq: deque[int] = deque()
    # We want max of arr[j] for j in [i+1, min(n-1, i+window-1)]
    # Iterate i backwards from n-1 down to 0
    for i in range(n - 1, -1, -1):
        # Remove indices beyond i + window - 1
        max_j = i + window - 1
        while dq and dq[0] > max_j:
            dq.popleft()
        out[i] = arr[dq[0]] if dq else arr[i]
        # Push i for earlier indices
        val = arr[i]
        while dq and arr[dq[-1]] <= val:
            dq.pop()
        dq.append(i)
    return out


def _sliding_window_future_sum(arr: List[float], window: int) -> List[float]:
    """O(N) prefix-sum future sum over arr[i+1 : min(N, i+window)] for exact parity with simulator.py."""
    n = len(arr)
    prefix = [0.0] * (n + 1)
    acc = 0.0
    for i, v in enumerate(arr):
        acc += v
        prefix[i + 1] = acc
    out = [0.0] * n
    for i in range(n):
        start = i + 1
        end = min(n, i + window)
        out[i] = prefix[end] - prefix[start] if start < end else 0.0
    return out


def _dispatch_battery_fast(
    base_imp: List[float],
    base_exp: List[float],
    dt_hours_list: List[float],
    bat: _BatteryCandidate,
    solar_export_price_eur: float,
    tf_pre: Optional[_TariffPrecomp] = None,
    future_export_20h: Optional[List[float]] = None,
) -> _DispatchResult:
    """
    Exact fast equivalent of the physical battery dispatch loop in simulator._apply_what_if_for_tariff.
    When bat.grid_arbitrage is False and all tariff rates > solar_export_price_eur, this dispatch is
    tariff-invariant and can be reused across all tariffs.
    """
    avail_surplus = sum(base_exp)
    if bat.capacity_kwh <= 0.0:
        return _DispatchResult(
            imp=base_imp,
            exp=base_exp,
            total_charged_solar_kwh=0.0,
            total_discharged_kwh=0.0,
            available_surplus_kwh=avail_surplus,
        )

    cap = bat.capacity_kwh
    max_p_kw = bat.max_power_kw
    eff = bat.roundtrip_eff
    half_eff = math.sqrt(eff)
    soc = cap * 0.5

    imp_out = list(base_imp)
    exp_out = list(base_exp)
    ch_solar_total = 0.0
    dis_total = 0.0

    use_arb = bat.grid_arbitrage and tf_pre is not None
    rates = tf_pre.rates if tf_pre is not None else None
    slots = tf_pre.slots if tf_pre is not None else None
    max_up_18h = tf_pre.max_upcoming_rate_18h if tf_pre is not None else None
    is_non_base = (tf_pre.tariff.type != "base") if tf_pre is not None else False

    for idx in range(len(imp_out)):
        imp = imp_out[idx]
        exp = exp_out[idx]
        max_e = max_p_kw * dt_hours_list[idx]
        ch_solar = 0.0
        ch_grid = 0.0

        # Priority 1: Store solar surplus
        if exp > 1e-6 and soc < cap:
            ch = min(exp, max_e, (cap - soc) / half_eff)
            exp -= ch
            soc += ch * half_eff
            ch_solar = ch
            ch_solar_total += ch

        # Priority 2 (optional): Solar-aware HC grid arbitrage
        if use_arb and slots is not None and rates is not None and max_up_18h is not None and future_export_20h is not None:
            slot = slots[idx]
            rate = rates[idx]
            if slot in ("hc", "super_hc") and soc < cap - 1e-6 and ch_solar < max_e - 1e-6:
                if max_up_18h[idx] * eff > rate + 0.05:
                    target_soc = max(0.0, cap - future_export_20h[idx] * half_eff)
                    if soc < target_soc - 1e-6:
                        grid_ch = min(max_e - ch_solar, (target_soc - soc) / half_eff)
                        if grid_ch > 1e-6:
                            imp += grid_ch
                            soc += grid_ch * half_eff
                            ch_grid = grid_ch

        # Priority 3: Discharge to cover household grid import
        if imp > 1e-6 and soc > 1e-6 and ch_grid <= 1e-6:
            if use_arb and is_non_base and slots is not None:
                should_discharge = slots[idx] in ("base", "hp", "red_hp")
            elif rates is not None and slots is not None:
                should_discharge = (
                    slots[idx] in ("base", "hp", "red_hp")
                    or rates[idx] > solar_export_price_eur
                )
            else:
                should_discharge = True

            if should_discharge:
                deliver = min(imp, max_e, soc * half_eff)
                imp -= deliver
                soc -= deliver / half_eff
                dis_total += deliver

        imp_out[idx] = imp
        exp_out[idx] = exp

    return _DispatchResult(
        imp=imp_out,
        exp=exp_out,
        total_charged_solar_kwh=ch_solar_total,
        total_discharged_kwh=dis_total,
        available_surplus_kwh=avail_surplus,
    )


def _bill_period_eur(
    imp: List[float],
    exp: List[float],
    tf_pre: _TariffPrecomp,
    solar_mode: str,
    solar_export_price_eur: float,
    vb_turpe_eur: float,
    vb_sub_period_eur: float,
) -> Tuple[float, float]:
    """
    Computes exact period net_total_eur and final_export_kwh matching simulator._simulate_single_tariff.
    """
    rates = tf_pre.rates
    if solar_mode == "virtual_battery":
        vb_balance = 0.0
        vb_stored = 0.0
        vb_drawn = 0.0
        energy_cost = 0.0
        for im, ex, r in zip(imp, exp, rates):
            if ex > 0.0:
                vb_balance += ex
                vb_stored += ex
            if im > 0.0:
                drawn = im if im < vb_balance else vb_balance
                vb_balance -= drawn
                vb_drawn += drawn
                energy_cost += (im - drawn) * r + drawn * vb_turpe_eur
        net_total = tf_pre.sub_eur + energy_cost + vb_sub_period_eur
        return net_total, max(0.0, vb_stored - vb_drawn)

    energy_cost = sum(map(operator.mul, imp, rates))
    export_total = sum(exp)
    solar_rev = (export_total * solar_export_price_eur) if solar_mode == "oa_sell" else 0.0
    net_total = tf_pre.sub_eur + energy_cost - solar_rev
    return net_total, export_total


def _compute_cashflow_metrics(
    capex_eur: float,
    tariff_yr1_eur: float,
    solar_yr1_eur: float,
    marginal_bat_yr1_eur: float,
    zero_capex_yr1_eur: float,
    horizon_years: int,
    battery_lifespan_years: int,
    discount_rate_pct: float,
    elec_inflation_pct: float,
) -> Tuple[float, float, float, Optional[float]]:
    """
    Computes exact discounted cashflows over `horizon_years`:
      - Total NPV vs baseline (EUR)
      - Marginal Hardware NPV vs best 0 EUR tariff option (EUR)
      - Cumulative undiscounted net cash vs baseline (EUR)
      - Exact IRR (% / yr) on hardware investment vs best 0 EUR tariff option (bisection)
    """
    r = discount_rate_pct / 100.0
    infl = elec_inflation_pct / 100.0

    total_pv_cf = 0.0
    total_undisc_cf = 0.0
    hw_flows: List[float] = []

    for yr in range(1, horizon_years + 1):
        infl_factor = (1.0 + infl) ** (yr - 1)
        pv_deg = (1.0 - PV_ANNUAL_DEGRADATION) ** (yr - 1)
        bat_active = 1.0 if yr <= battery_lifespan_years else 0.0
        bat_deg = (1.0 - BATTERY_ANNUAL_DEGRADATION) ** (yr - 1)

        g_total = infl_factor * (
            tariff_yr1_eur
            + solar_yr1_eur * pv_deg
            + marginal_bat_yr1_eur * bat_active * bat_deg
        )
        g_zero = infl_factor * zero_capex_yr1_eur
        g_hw = g_total - g_zero

        disc = (1.0 + r) ** yr
        total_pv_cf += g_total / disc
        total_undisc_cf += g_total
        hw_flows.append(g_hw)

    npv_total = total_pv_cf - capex_eur
    cum_net_cash = total_undisc_cf - capex_eur

    if capex_eur <= 1e-6:
        hw_npv = 0.0
        irr_pct: Optional[float] = None
    else:
        hw_npv = sum(cf / ((1.0 + r) ** (i + 1)) for i, cf in enumerate(hw_flows)) - capex_eur
        if sum(hw_flows) <= 0.0:
            irr_pct = None
        else:
            # Solve -capex + sum(cf_t / (1 + x)^t) = 0 via bisection on [-0.45, 5.0]
            def npv_at(rate: float) -> float:
                return sum(cf / ((1.0 + rate) ** (i + 1)) for i, cf in enumerate(hw_flows)) - capex_eur

            lo, hi = -0.45, 5.0
            f_lo, f_hi = npv_at(lo), npv_at(hi)
            if f_lo < 0.0:
                irr_pct = -45.0
            elif f_hi > 0.0:
                irr_pct = 500.0
            else:
                for _ in range(50):
                    mid = 0.5 * (lo + hi)
                    if npv_at(mid) > 0.0:
                        lo = mid
                    else:
                        hi = mid
                irr_pct = round(0.5 * (lo + hi) * 100.0, 1)

    return round(npv_total, 2), round(hw_npv, 2), round(cum_net_cash, 2), irr_pct


def _compute_pareto_frontier(scenarios: List[AdvisorScenario]) -> List[AdvisorScenario]:
    """
    Computes exact Pareto non-dominated frontier for (minimize capex_eur, maximize npv_eur).
    Also flags `is_pareto_optimal = True` on those frontier scenarios.
    """
    # Keep best NPV per discrete capex bucket (within 1 EUR)
    by_capex: Dict[int, AdvisorScenario] = {}
    for sc in scenarios:
        k = int(round(sc.capex_eur))
        if k not in by_capex or sc.npv_eur > by_capex[k].npv_eur:
            by_capex[k] = sc

    ordered = sorted(by_capex.values(), key=lambda s: (s.capex_eur, -s.npv_eur))
    frontier: List[AdvisorScenario] = []
    best_npv_so_far = -float("inf")
    for sc in ordered:
        if sc.npv_eur > best_npv_so_far + 1e-6:
            sc.is_pareto_optimal = True
            frontier.append(sc)
            best_npv_so_far = sc.npv_eur
    return frontier


def run_smart_advisor(
    records: List[HourlyRecord],
    tariffs: List[TariffDefinition],
    req: AdvisorRequest,
) -> AdvisorResponse:
    """
    Scientifically optimizes (Tariff × Solar Extension × Orientation × Battery Storage)
    against the user's real hourly history and verified French market prices.
    """
    if not records:
        raise ValueError("Jeu de données vide : impossible de lancer l'optimiseur.")

    bp = req.base_params
    raw_base_hours = _prepare_working_hours(records)
    unique_days = sorted({h.day_key for h in raw_base_hours})
    days_count = max(1, len(unique_days))
    annual_scale = 365.0 / days_count
    dt_hours_list = [h.step_minutes / 60.0 for h in raw_base_hours]
    avg_dt_hours = dt_hours_list[0] if dt_hours_list else 1.0
    steps_18h = max(1, int(round(18.0 / avg_dt_hours)))
    steps_20h = max(1, int(round(20.0 / avg_dt_hours)))

    # Identify baseline tariff
    baseline_tariff = next((t for t in tariffs if t.id == bp.current_tariff_id), tariffs[0])
    candidate_tariffs = tariffs if req.allow_tariff_change else [baseline_tariff]

    # Precompute rates, slots, subscriptions & 18h future max rates ONCE per tariff
    tariff_precomps: Dict[str, _TariffPrecomp] = {}
    for tf in tariffs:
        rates_slots = [
            get_hourly_rate(tf, h.hour, h.weekday, h.tempo_color, h.minute) for h in raw_base_hours
        ]
        rates = [rs[0] for rs in rates_slots]
        slots = [rs[1] for rs in rates_slots]
        sub_eur = _subscription_for_kva(tf, bp.subscribed_kva, days_count)
        max_up = _sliding_window_future_max(rates, steps_18h)
        tariff_precomps[tf.id] = _TariffPrecomp(
            tariff=tf,
            rates=rates,
            slots=slots,
            sub_eur=sub_eur,
            max_upcoming_rate_18h=max_up,
        )

    # Calibrate local weather & precompute unit 1 kWp South / East / West profiles ONCE
    existing_configured_kwp = round(
        bp.existing_solar_south_kwp + bp.existing_solar_east_kwp + bp.existing_solar_west_kwp, 2
    )
    clearness_factors, _, has_prod_sensor = extract_weather_calibration(
        records,
        latitude_deg=bp.solar_latitude,
        tilt_deg=float(bp.solar_add_tilt_deg),
        existing_south_kwp=bp.existing_solar_south_kwp,
        existing_east_kwp=bp.existing_solar_east_kwp,
        existing_west_kwp=bp.existing_solar_west_kwp,
        existing_tilt_deg=float(bp.existing_solar_tilt_deg),
    )
    unit_south, unit_east, unit_west = synthesize_added_solar_kwh(
        records=records,
        clearness_factors=clearness_factors,
        south_kwp=1.0,
        east_kwp=1.0,
        west_kwp=1.0,
        tilt_deg=float(bp.solar_add_tilt_deg),
        latitude_deg=bp.solar_latitude,
    )

    # Existing solar production & gross load (identical to simulator.run_simulation)
    if has_prod_sensor:
        existing_prod_series = [h.solar_production for h in raw_base_hours]
    elif existing_configured_kwp > 0.05:
        ex_s, ex_e, ex_w = synthesize_added_solar_kwh(
            records=records,
            clearness_factors=clearness_factors,
            south_kwp=bp.existing_solar_south_kwp,
            east_kwp=bp.existing_solar_east_kwp,
            west_kwp=bp.existing_solar_west_kwp,
            tilt_deg=float(bp.existing_solar_tilt_deg),
            latitude_deg=bp.solar_latitude,
        )
        existing_prod_series = [
            max(h.grid_export, s + e + w) for h, s, e, w in zip(raw_base_hours, ex_s, ex_e, ex_w)
        ]
    else:
        existing_prod_series = [h.grid_export for h in raw_base_hours]

    raw_imp = [h.grid_import for h in raw_base_hours]
    raw_exp = [h.grid_export for h in raw_base_hours]
    existing_prod_total = sum(existing_prod_series)
    existing_direct_self = sum(
        max(0.0, ep - ex) for ep, ex in zip(existing_prod_series, raw_exp)
    )
    gross_load_total = sum(raw_imp) + existing_direct_self
    has_full_existing = has_prod_sensor or (existing_configured_kwp > 0.05)

    has_whatif_shifts = (
        bp.ev_shift_to_solar_pct > 0.0
        or bp.ev_shift_to_hc_pct > 0.0
        or bp.heating_red_curtailment_pct > 0.0
        or bp.generic_hp_to_hc_pct > 0.0
    )

    vb_sub_period = (
        bp.virtual_battery_monthly_eur * 12.0 * (days_count / 365.0)
        if bp.solar_mode == "virtual_battery"
        else 0.0
    )

    # Build candidate search grid
    solar_candidates = _build_solar_candidates(req)
    battery_candidates = _build_battery_candidates(req)

    # Check if all candidate tariffs have rates strictly > solar_export_price_eur
    # (allows tariff-invariant battery dispatch reuse when grid_arbitrage=False and no shifts)
    min_any_rate = min(
        min(tariff_precomps[tf.id].rates) for tf in candidate_tariffs
    )
    discharge_always_allowed = min_any_rate > bp.solar_export_price_eur

    # Precompute solar post-PV (imp, exp, added_prod_total) once per SolarCandidate
    solar_arrays: Dict[str, Tuple[List[float], List[float], float, Optional[List[float]]]] = {}
    for sol in solar_candidates:
        if sol.total_kwp <= 1e-6:
            imp_s = raw_imp
            exp_s = raw_exp
            added_total = 0.0
        else:
            s_k, e_k, w_k = sol.south_kwp, sol.east_kwp, sol.west_kwp
            imp_s = []
            exp_s = []
            added_total = 0.0
            for ri, re_, us, ue, uw in zip(raw_imp, raw_exp, unit_south, unit_east, unit_west):
                extra = max(0.0, s_k * us + e_k * ue + w_k * uw)
                added_total += extra
                d_self = ri if ri < extra else extra
                imp_s.append(ri - d_self)
                exp_s.append(re_ + (extra - d_self))
        fut_exp = (
            _sliding_window_future_sum(exp_s, steps_20h)
            if req.allow_battery_grid_arbitrage
            else None
        )
        solar_arrays[sol.key] = (imp_s, exp_s, added_total, fut_exp)

    # Evaluate exact annualized bills & metrics across the full Cartesian product
    # Cache key: (tf_id, sol_key, bat_key) -> dict of raw metrics
    eval_cache: Dict[Tuple[str, str, str], dict] = {}
    evaluated_count = 0

    for sol in solar_candidates:
        imp_s, exp_s, added_total, fut_exp_s = solar_arrays[sol.key]

        # If behavioral What-If shifts are active, prepare shifted base hours per tariff
        shifted_by_tf: Dict[str, Tuple[List[float], List[float], Optional[List[float]]]] = {}
        if has_whatif_shifts:
            if sol.total_kwp > 1e-6:
                added_vec = [
                    sol.south_kwp * us + sol.east_kwp * ue + sol.west_kwp * uw
                    for us, ue, uw in zip(unit_south, unit_east, unit_west)
                ]
                sol_hours, _, _ = _apply_added_solar_to_hours(raw_base_hours, added_vec)
            else:
                sol_hours = raw_base_hours
            no_bat_params = bp.model_copy(
                update={
                    "battery_capacity_kwh": 0.0,
                    "solar_add_south_kwp": sol.south_kwp,
                    "solar_add_east_kwp": sol.east_kwp,
                    "solar_add_west_kwp": sol.west_kwp,
                }
            )
            for tf in candidate_tariffs:
                tf_hrs, _, _, _ = _apply_what_if_for_tariff(sol_hours, tf, no_bat_params)
                sh_imp = [h.grid_import for h in tf_hrs]
                sh_exp = [h.grid_export for h in tf_hrs]
                sh_fut = (
                    _sliding_window_future_sum(sh_exp, steps_20h)
                    if req.allow_battery_grid_arbitrage
                    else None
                )
                shifted_by_tf[tf.id] = (sh_imp, sh_exp, sh_fut)

        for bat in battery_candidates:
            capex = round(sol.price_eur + bat.price_eur, 2)
            if req.max_budget_eur > 0 and capex > req.max_budget_eur:
                continue

            # Tariff-invariant fast path for solar-only battery without What-If shifts
            shared_disp: Optional[_DispatchResult] = None
            if (not has_whatif_shifts) and (not bat.grid_arbitrage) and discharge_always_allowed:
                shared_disp = _dispatch_battery_fast(
                    imp_s, exp_s, dt_hours_list, bat, bp.solar_export_price_eur
                )

            for tf in candidate_tariffs:
                # Grid arbitrage is meaningless on flat Base tariffs -> skip duplicate
                if bat.grid_arbitrage and tf.type == "base":
                    continue

                tf_pre = tariff_precomps[tf.id]
                if shared_disp is not None:
                    disp = shared_disp
                else:
                    if has_whatif_shifts:
                        use_imp, use_exp, use_fut = shifted_by_tf[tf.id]
                    else:
                        use_imp, use_exp, use_fut = imp_s, exp_s, fut_exp_s
                    disp = _dispatch_battery_fast(
                        use_imp,
                        use_exp,
                        dt_hours_list,
                        bat,
                        bp.solar_export_price_eur,
                        tf_pre=tf_pre,
                        future_export_20h=use_fut,
                    )

                period_bill, final_exp = _bill_period_eur(
                    disp.imp,
                    disp.exp,
                    tf_pre,
                    bp.solar_mode,
                    bp.solar_export_price_eur,
                    bp.virtual_battery_turpe_eur,
                    vb_sub_period,
                )
                annual_bill = period_bill * annual_scale
                total_prod = existing_prod_total + added_total
                if has_full_existing:
                    total_solar_consumed = max(0.0, min(total_prod, total_prod - final_exp))
                    solar_delivered = max(
                        0.0,
                        total_solar_consumed
                        - disp.total_charged_solar_kwh * (1.0 - bat.roundtrip_eff),
                    )
                    sc_pct = (total_solar_consumed / total_prod * 100.0) if total_prod > 1e-6 else 0.0
                    auto_pct = (
                        min(100.0, solar_delivered / gross_load_total * 100.0)
                        if gross_load_total > 1e-6
                        else 0.0
                    )
                else:
                    added_self = max(0.0, added_total - max(0.0, final_exp - sum(raw_exp)))
                    solar_delivered = max(
                        0.0,
                        added_self + disp.total_discharged_kwh,
                    )
                    sc_pct = (
                        min(100.0, solar_delivered / added_total * 100.0)
                        if added_total > 1e-6
                        else 0.0
                    )
                    auto_pct = (
                        min(100.0, solar_delivered / gross_load_total * 100.0)
                        if gross_load_total > 1e-6
                        else 0.0
                    )

                capture_pct = (
                    min(100.0, (disp.total_charged_solar_kwh / disp.available_surplus_kwh) * 100.0)
                    if (bat.capacity_kwh > 0 and disp.available_surplus_kwh > 1e-6)
                    else 0.0
                )
                annual_imp_kwh = sum(disp.imp) * annual_scale

                eval_cache[(tf.id, sol.key, bat.key)] = {
                    "annual_bill": annual_bill,
                    "sc_pct": sc_pct,
                    "auto_pct": auto_pct,
                    "capture_pct": capture_pct,
                    "annual_imp_kwh": annual_imp_kwh,
                    "bat_discharged_annual": disp.total_discharged_kwh * annual_scale,
                    "bat_solar_charged_annual": disp.total_charged_solar_kwh * annual_scale,
                    "avail_surplus_annual": disp.available_surplus_kwh * annual_scale,
                }
                evaluated_count += 1

    # Baseline (current tariff, 0 added PV, 0 battery)
    base_metrics = eval_cache[(baseline_tariff.id, "pv_0", "bat_0")]
    baseline_bill = base_metrics["annual_bill"]
    baseline_imp_kwh = base_metrics["annual_imp_kwh"]

    # Best zero-capex benchmark (capex == 0 -> pure tariff optimization if allowed)
    zero_capex_tf = min(
        candidate_tariffs,
        key=lambda tf: eval_cache[(tf.id, "pv_0", "bat_0")]["annual_bill"],
    )
    zero_capex_bill = eval_cache[(zero_capex_tf.id, "pv_0", "bat_0")]["annual_bill"]
    zero_capex_savings = baseline_bill - zero_capex_bill

    # Assemble full AdvisorScenario objects with exact waterfall decomposition & NPV/IRR
    all_scenarios: List[AdvisorScenario] = []
    # Track per-scenario individual component marginal NPVs so no strategy lets PV subsidize an unprofitable battery
    component_profitable: Dict[str, bool] = {}
    sol_by_key = {s.key: s for s in solar_candidates}
    bat_by_key = {b.key: b for b in battery_candidates}
    tf_by_id = {t.id: t for t in candidate_tariffs}

    for (tf_id, sol_key, bat_key), m in eval_cache.items():
        tf = tf_by_id[tf_id]
        sol = sol_by_key[sol_key]
        bat = bat_by_key[bat_key]

        capex = round(sol.price_eur + bat.price_eur, 2)
        annual_bill = m["annual_bill"]
        total_savings = baseline_bill - annual_bill

        # Exact algebraic waterfall on tariff T:
        # tariff_eff + solar_eff + bat_eff + synergy_eff == total_savings (exact to the cent!)
        bill_t_0_0 = eval_cache[(tf_id, "pv_0", "bat_0")]["annual_bill"]
        bill_t_pv_0 = eval_cache[(tf_id, sol_key, "bat_0")]["annual_bill"]
        bill_t_0_bat = (
            eval_cache[(tf_id, "pv_0", bat_key)]["annual_bill"]
            if (tf_id, "pv_0", bat_key) in eval_cache
            else bill_t_0_0
        )

        tariff_eff = baseline_bill - bill_t_0_0
        solar_eff = bill_t_0_0 - bill_t_pv_0
        bat_standalone_eff = bill_t_0_0 - bill_t_0_bat
        marginal_bat_eff = bill_t_pv_0 - annual_bill
        synergy_eff = marginal_bat_eff - bat_standalone_eff

        # Ensure exact sum after 2-decimal rounding
        t_r = round(tariff_eff, 2)
        s_r = round(solar_eff, 2)
        b_r = round(bat_standalone_eff, 2)
        tot_r = round(total_savings, 2)
        syn_r = round(tot_r - (t_r + s_r + b_r), 2)

        decomp = SavingsDecomposition(
            tariff_effect_eur=t_r,
            solar_effect_eur=s_r,
            battery_effect_eur=b_r,
            synergy_effect_eur=syn_r,
            total_annual_savings_eur=tot_r,
        )

        marginal_vs_zero = total_savings - zero_capex_savings
        payback = (
            round(capex / total_savings, 1)
            if (capex > 0 and total_savings > 1.0)
            else (0.0 if capex == 0 else None)
        )
        hw_payback = (
            round(capex / marginal_vs_zero, 1)
            if (capex > 0 and marginal_vs_zero > 1.0)
            else (0.0 if capex == 0 else None)
        )

        npv_eur, hw_npv_eur, cum_cash, irr_pct = _compute_cashflow_metrics(
            capex_eur=capex,
            tariff_yr1_eur=tariff_eff,
            solar_yr1_eur=solar_eff,
            marginal_bat_yr1_eur=marginal_bat_eff,
            zero_capex_yr1_eur=zero_capex_savings,
            horizon_years=req.horizon_years,
            battery_lifespan_years=bat.lifespan_years,
            discount_rate_pct=req.discount_rate_pct,
            elec_inflation_pct=req.elec_inflation_pct,
        )

        # Verify each hardware component is individually NPV-positive (prevents cross-subsidy)
        pv_ok = True
        if sol.price_eur > 0:
            pv_only_npv, _, _, _ = _compute_cashflow_metrics(
                capex_eur=sol.price_eur,
                tariff_yr1_eur=0.0,
                solar_yr1_eur=solar_eff,
                marginal_bat_yr1_eur=0.0,
                zero_capex_yr1_eur=0.0,
                horizon_years=req.horizon_years,
                battery_lifespan_years=bat.lifespan_years,
                discount_rate_pct=req.discount_rate_pct,
                elec_inflation_pct=req.elec_inflation_pct,
            )
            pv_ok = pv_only_npv > 0.0
        bat_ok = True
        if bat.price_eur > 0:
            bat_marg_npv, _, _, _ = _compute_cashflow_metrics(
                capex_eur=bat.price_eur,
                tariff_yr1_eur=0.0,
                solar_yr1_eur=0.0,
                marginal_bat_yr1_eur=marginal_bat_eff,
                zero_capex_yr1_eur=0.0,
                horizon_years=req.horizon_years,
                battery_lifespan_years=bat.lifespan_years,
                discount_rate_pct=req.discount_rate_pct,
                elec_inflation_pct=req.elec_inflation_pct,
            )
            bat_ok = bat_marg_npv > 0.0

        sc_id = f"{tf_id}__{sol_key}__{bat_key}"
        component_profitable[sc_id] = pv_ok and bat_ok and (hw_npv_eur > 0.0)

        co2_kg = max(0.0, (baseline_imp_kwh - m["annual_imp_kwh"]) * FRANCE_GRID_CO2_KG_PER_KWH)

        # Build concise human-readable label
        parts: List[str] = [tf.name]
        if sol.total_kwp > 0:
            parts.append(f"+{sol.total_kwp:.1f} kWc ({sol.orientation_label})")
        if bat.capacity_kwh > 0:
            arb_tag = " + HC" if bat.grid_arbitrage else ""
            parts.append(f"Batterie {bat.capacity_kwh:.2g} kWh{arb_tag}")
        label = " · ".join(parts)

        # Build exact mathematical proof bullets
        proof: List[str] = [
            f"Facture annuelle : {baseline_bill:.0f} € → {annual_bill:.0f} € (gain brut An 1 : {tot_r:+.0f} €/an).",
        ]
        if abs(t_r) >= 1.0:
            proof.append(f"Effet changement d'abonnement ({tf.name}) : {t_r:+.0f} €/an pour 0 € d'investissement.")
        if sol.total_kwp > 0:
            proof.append(
                f"Effet extension +{sol.total_kwp:.1f} kWc ({sol.orientation_label}, {sol.price_eur:.0f} €) : {s_r:+.0f} €/an."
            )
        if bat.capacity_kwh > 0:
            proof.append(
                f"Effet marginal batterie {bat.capacity_kwh:.2g} kWh ({bat.price_eur:.0f} €) : "
                f"{marginal_bat_eff:+.0f} €/an (capte {m['capture_pct']:.0f} % du surplus, "
                f"{m['bat_discharged_annual']:.0f} kWh/an restitués)."
            )
        if capex > 0:
            roi_txt = f"{hw_payback:.1f} ans" if hw_payback is not None else "non amorti"
            irr_txt = f"TRI matériel {irr_pct:.1f} %/an" if irr_pct is not None else "TRI négatif"
            proof.append(
                f"Rentabilité marginale matériel vs option 0 € : +{marginal_vs_zero:.0f} €/an pour {capex:.0f} € "
                f"→ ROI matériel {roi_txt}, {irr_txt}, VAN matériel ({req.horizon_years} ans) {hw_npv_eur:+.0f} €."
            )
        else:
            proof.append(
                f"Investissement nul (0 €) : gain actualisé sur {req.horizon_years} ans de {npv_eur:+.0f} € sans immobilisation de capital."
            )

        all_scenarios.append(
            AdvisorScenario(
                id=sc_id,
                label=label,
                tariff_id=tf_id,
                tariff_name=tf.name,
                tariff_provider=tf.provider,
                tariff_changed=(tf_id != baseline_tariff.id),
                solar_south_kwp=sol.south_kwp,
                solar_east_kwp=sol.east_kwp,
                solar_west_kwp=sol.west_kwp,
                solar_total_kwp=sol.total_kwp,
                solar_orientation_label=sol.orientation_label,
                solar_offer_label=sol.offer.label if sol.offer else None,
                solar_price_eur=sol.price_eur,
                battery_kwh=bat.capacity_kwh,
                battery_max_power_kw=bat.max_power_kw,
                battery_grid_arbitrage=bat.grid_arbitrage,
                battery_offer_label=bat.offer.label if bat.offer else None,
                battery_price_eur=bat.price_eur,
                capex_eur=capex,
                annual_bill_eur=round(annual_bill, 2),
                annual_savings_eur=tot_r,
                marginal_savings_vs_zero_capex_eur=round(marginal_vs_zero, 2),
                payback_years=payback,
                hardware_payback_years=hw_payback,
                npv_eur=npv_eur,
                hardware_npv_eur=hw_npv_eur,
                cumulative_net_cash_eur=cum_cash,
                irr_pct=irr_pct,
                self_consumption_pct=round(m["sc_pct"], 1),
                autoproduction_pct=round(m["auto_pct"], 1),
                battery_surplus_capture_pct=round(m["capture_pct"], 1),
                annual_co2_avoided_kg=round(co2_kg, 1),
                is_pareto_optimal=False,
                decomposition=decomp,
                math_proof=proof,
            )
        )

    pareto_frontier = _compute_pareto_frontier(all_scenarios)

    # Select distinct mathematically optimal recommendations
    recommendations: List[AdvisorRecommendation] = []
    used_ids: set[str] = set()

    # 1. Best 0 EUR option (reference benchmark)
    zero_sc = next(
        sc for sc in all_scenarios if sc.tariff_id == zero_capex_tf.id and sc.capex_eur == 0.0
    )
    if req.allow_tariff_change or (not req.allow_solar_addition and not req.allow_battery_purchase):
        used_ids.add(zero_sc.id)
        why_zero = (
            f"Économie immédiate de {zero_sc.annual_savings_eur:+.0f} €/an sans dépenser 1 € en passant sur {zero_sc.tariff_name}."
            if zero_sc.tariff_changed
            else f"Votre forfait actuel ({zero_sc.tariff_name}) est déjà le plus compétitif sans investissement matériel."
        )
        recommendations.append(
            AdvisorRecommendation(
                strategy_key="zero_capex",
                badge="0 € · Sans investissement",
                title="Optimisation gratuite (Forfait)",
                subtitle=zero_sc.label,
                why_chosen=why_zero,
                scenario=zero_sc,
            )
        )

    # 2. Best overall NPV over horizon H (maximizes total discounted wealth creation)
    best_npv_sc = max(all_scenarios, key=lambda s: (s.npv_eur, -s.capex_eur))
    if best_npv_sc.id not in used_ids:
        used_ids.add(best_npv_sc.id)
        recommendations.append(
            AdvisorRecommendation(
                strategy_key="best_npv",
                badge="Optimum mathématique (VAN max)",
                title="Meilleur compromis global",
                subtitle=best_npv_sc.label,
                why_chosen=(
                    f"Maximise la Valeur Actuelle Nette sur {req.horizon_years} ans ({best_npv_sc.npv_eur:+.0f} €, "
                    f"dont {best_npv_sc.hardware_npv_eur:+.0f} € créés par le matériel au-delà du choix tarifaire, "
                    f"TRI {best_npv_sc.irr_pct:.1f} %/an)."
                    if best_npv_sc.irr_pct is not None
                    else f"Maximise la Valeur Actuelle Nette sur {req.horizon_years} ans ({best_npv_sc.npv_eur:+.0f} €)."
                ),
                scenario=best_npv_sc,
            )
        )
    elif len(recommendations) == 1:
        # 0 EUR IS the mathematical NPV optimum! Update its badge/text clearly
        recommendations[0].badge = "Optimum VAN · 0 €"
        recommendations[0].why_chosen += (
            f" Sur un horizon de {req.horizon_years} ans à {req.discount_rate_pct:.1f} % d'actualisation, "
            f"aucun investissement matériel ne bat cette option en VAN."
        )

    # 3. Fastest hardware payback / Highest IRR among individually profitable hardware configs
    profitable_hw = [
        sc
        for sc in all_scenarios
        if sc.capex_eur > 0
        and component_profitable.get(sc.id, False)
        and sc.marginal_savings_vs_zero_capex_eur >= 35.0
        and sc.irr_pct is not None
    ]
    if profitable_hw:
        fastest_sc = max(
            profitable_hw,
            key=lambda s: (s.irr_pct or -999.0, -(s.hardware_payback_years or 999.0), s.npv_eur),
        )
        if fastest_sc.id not in used_ids:
            used_ids.add(fastest_sc.id)
            recommendations.append(
                AdvisorRecommendation(
                    strategy_key="fastest_roi",
                    badge="Meilleur rendement (TRI max)",
                    title="Amortissement le plus rapide",
                    subtitle=fastest_sc.label,
                    why_chosen=(
                        f"Meilleur rendement du capital investi : TRI matériel de {fastest_sc.irr_pct:.1f} %/an "
                        f"(ROI matériel {fastest_sc.hardware_payback_years:.1f} ans pour {fastest_sc.capex_eur:.0f} €)."
                    ),
                    scenario=fastest_sc,
                )
            )

        # 4. Maximum Autonomy while every included hardware component remains individually profitable
        max_auto_sc = max(
            profitable_hw,
            key=lambda s: (s.autoproduction_pct, s.npv_eur),
        )
        if max_auto_sc.id not in used_ids and max_auto_sc.autoproduction_pct > (
            best_npv_sc.autoproduction_pct + 2.0
        ):
            used_ids.add(max_auto_sc.id)
            recommendations.append(
                AdvisorRecommendation(
                    strategy_key="max_autonomy_profitable",
                    badge="Autonomie max rentable",
                    title="Indépendance maximale (VAN > 0)",
                    subtitle=max_auto_sc.label,
                    why_chosen=(
                        f"Porte votre autoproduction à {max_auto_sc.autoproduction_pct:.1f} % tout en gardant "
                        f"chaque équipement individuellement rentable (VAN matériel {max_auto_sc.hardware_npv_eur:+.0f} € sur {req.horizon_years} ans)."
                    ),
                    scenario=max_auto_sc,
                )
            )

    # Order recommendations intuitively: best_npv first, then fastest_roi, max_autonomy, zero_capex
    order_rank = {
        "best_npv": 0,
        "fastest_roi": 1,
        "max_autonomy_profitable": 2,
        "zero_capex": 3,
    }
    recommendations.sort(key=lambda r: order_rank.get(r.strategy_key, 9))

    # Build mathematical insights on rejected levers (why battery or PV was excluded from best_npv!)
    rejected_insights: List[str] = []
    if req.allow_battery_purchase and best_npv_sc.battery_kwh == 0.0:
        bat_candidates_same_cfg = [
            sc
            for sc in all_scenarios
            if sc.tariff_id == best_npv_sc.tariff_id
            and sc.solar_south_kwp == best_npv_sc.solar_south_kwp
            and sc.solar_east_kwp == best_npv_sc.solar_east_kwp
            and sc.solar_west_kwp == best_npv_sc.solar_west_kwp
            and sc.battery_kwh > 0.0
        ]
        if bat_candidates_same_cfg:
            best_bat_try = max(bat_candidates_same_cfg, key=lambda s: s.npv_eur)
            delta_npv = best_bat_try.npv_eur - best_npv_sc.npv_eur
            delta_yr = best_bat_try.annual_savings_eur - best_npv_sc.annual_savings_eur
            roi_bat = (
                f"{best_bat_try.battery_price_eur / delta_yr:.1f} ans"
                if delta_yr > 1.0
                else "∞"
            )
            rejected_insights.append(
                f"Batterie écartée de l'optimum VAN : même la meilleure batterie ({best_bat_try.battery_kwh:.2g} kWh à "
                f"{best_bat_try.battery_price_eur:.0f} €) n'ajoute que {delta_yr:+.0f} €/an (ROI marginal {roi_bat}), "
                f"ce qui réduirait la VAN sur {req.horizon_years} ans de {delta_npv:+.0f} €."
            )

    if req.allow_solar_addition and best_npv_sc.solar_total_kwp == 0.0:
        sol_candidates_same_tf = [
            sc
            for sc in all_scenarios
            if sc.tariff_id == best_npv_sc.tariff_id
            and sc.solar_total_kwp > 0.0
            and sc.battery_kwh == 0.0
        ]
        if sol_candidates_same_tf:
            best_sol_try = max(sol_candidates_same_tf, key=lambda s: s.npv_eur)
            delta_npv = best_sol_try.npv_eur - best_npv_sc.npv_eur
            delta_yr = best_sol_try.annual_savings_eur - best_npv_sc.annual_savings_eur
            rejected_insights.append(
                f"Ajout solaire écarté de l'optimum sur {req.horizon_years} ans : la meilleure extension "
                f"(+{best_sol_try.solar_total_kwp:.1f} kWc {best_sol_try.solar_orientation_label} à "
                f"{best_sol_try.solar_price_eur:.0f} €) économise {delta_yr:+.0f} €/an, soit une VAN marginale de "
                f"{delta_npv:+.0f} € (essayez un horizon de 15 ans ou la grille « Bons plans »)."
            )

    if best_npv_sc.solar_total_kwp > 0.0:
        # Compare winning orientation against alternative orientations at the same kWp!
        same_size_other_orient = [
            sc
            for sc in all_scenarios
            if sc.tariff_id == best_npv_sc.tariff_id
            and abs(sc.solar_total_kwp - best_npv_sc.solar_total_kwp) < 1e-6
            and sc.battery_kwh == best_npv_sc.battery_kwh
            and sc.solar_orientation_label != best_npv_sc.solar_orientation_label
        ]
        if same_size_other_orient:
            runner_orient = max(same_size_other_orient, key=lambda s: s.npv_eur)
            gap_npv = best_npv_sc.npv_eur - runner_orient.npv_eur
            if gap_npv >= 10.0:
                rejected_insights.append(
                    f"Orientation retenue ({best_npv_sc.solar_orientation_label}) : bat « {runner_orient.solar_orientation_label} » "
                    f"à puissance égale (+{best_npv_sc.solar_total_kwp:.1f} kWc) de +{gap_npv:.0f} € de VAN sur {req.horizon_years} ans."
                )

    # Compact plot points for the SVG Pareto chart (all unique tariff-best points per hardware config + Pareto)
    rec_by_id = {r.scenario.id: r.strategy_key for r in recommendations}
    best_per_hw: Dict[Tuple[float, float, str, bool], AdvisorScenario] = {}
    for sc in all_scenarios:
        k = (sc.solar_total_kwp, sc.battery_kwh, sc.solar_orientation_label, sc.battery_grid_arbitrage)
        if k not in best_per_hw or sc.npv_eur > best_per_hw[k].npv_eur:
            best_per_hw[k] = sc
    # Ensure all Pareto & recommended scenarios are included
    plot_scenarios_map = {sc.id: sc for sc in best_per_hw.values()}
    for sc in pareto_frontier:
        plot_scenarios_map[sc.id] = sc
    for rec in recommendations:
        plot_scenarios_map[rec.scenario.id] = rec.scenario

    plot_points: List[AdvisorPlotPoint] = []
    for sc in sorted(plot_scenarios_map.values(), key=lambda s: (s.capex_eur, s.npv_eur)):
        if sc.capex_eur == 0.0 and not sc.tariff_changed:
            cat = "baseline"
        elif sc.capex_eur == 0.0:
            cat = "tariff_only"
        elif sc.solar_total_kwp > 0 and sc.battery_kwh > 0:
            cat = "solar_battery"
        elif sc.solar_total_kwp > 0:
            cat = "solar_only"
        else:
            cat = "battery_only"
        plot_points.append(
            AdvisorPlotPoint(
                id=sc.id,
                label=sc.label,
                capex_eur=sc.capex_eur,
                npv_eur=sc.npv_eur,
                annual_savings_eur=sc.annual_savings_eur,
                autoproduction_pct=sc.autoproduction_pct,
                irr_pct=sc.irr_pct,
                is_pareto=sc.is_pareto_optimal,
                category=cat,
                strategy_key=rec_by_id.get(sc.id),
            )
        )

    assumptions = [
        f"Grille de prix : {TIER_DESCRIPTIONS.get(req.price_tier, req.price_tier)}",
        f"Horizon économique : {req.horizon_years} ans · Taux d'actualisation : {req.discount_rate_pct:.1f} %/an · Inflation électricité : {req.elec_inflation_pct:.1f} %/an.",
        "Dégradation physique intégrée : panneaux PV −0,5 %/an (durée de vie 25 ans), batterie LiFePO₄ −1,5 %/an (durée de vie 10–12 ans).",
        "Arbitrage scientifique : chaque matériel (panneaux / batterie) est évalué en gain marginal par rapport au meilleur forfait à 0 €, sans jamais masquer un matériel déficitaire derrière une économie tarifaire gratuite.",
        f"Émissions évitées : facteur ADEME Base Empreinte France ({int(FRANCE_GRID_CO2_KG_PER_KWH * 1000)} gCO₂e/kWh).",
    ]

    return AdvisorResponse(
        baseline_tariff_id=baseline_tariff.id,
        baseline_tariff_name=baseline_tariff.name,
        baseline_annual_bill_eur=round(baseline_bill, 2),
        baseline_autoproduction_pct=round(base_metrics["auto_pct"], 1),
        baseline_self_consumption_pct=round(base_metrics["sc_pct"], 1),
        horizon_years=req.horizon_years,
        discount_rate_pct=req.discount_rate_pct,
        elec_inflation_pct=req.elec_inflation_pct,
        price_tier=req.price_tier,
        evaluated_combinations=evaluated_count,
        pareto_count=len(pareto_frontier),
        recommendations=recommendations,
        pareto_frontier=pareto_frontier,
        all_plot_points=plot_points,
        rejected_insights=rejected_insights,
        assumptions=assumptions,
    )
