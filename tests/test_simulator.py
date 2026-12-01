from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from app.demo_data import generate_realistic_demo_dataset
from app.ha_client import parse_enedis_csv
from app.main import app
from app.models import HourlyRecord, WhatIfParams
from app.simulator import get_hourly_rate, run_simulation
from app.tariffs import DEFAULT_TARIFFS_PATH, load_tariffs_from_yaml_text
from app.tempo import TempoCalendarService


def _default_tariffs():
    return load_tariffs_from_yaml_text(DEFAULT_TARIFFS_PATH.read_text(encoding="utf-8"))


def test_default_tariffs_load_cleanly():
    tariffs = _default_tariffs()
    ids = {t.id for t in tariffs}
    assert "edf_bleu_base" in ids
    assert "edf_bleu_hphc_nuit" in ids
    assert "edf_tempo" in ids
    assert "edf_zen_flex" in ids
    assert len(tariffs) >= 8


def test_tempo_official_6am_boundary():
    """EDF Tempo day runs 06:00 -> 06:00 next day: 03:00 on a BLUE date after a RED date is RED HC."""
    tariffs = _default_tariffs()
    tempo = next(t for t in tariffs if t.id == "edf_tempo")

    # Day 1: RED, Day 2: BLUE. Hour 03:00 on Day 2 must inherit Day 1's RED HC rate!
    records = [
        HourlyRecord(timestamp=datetime(2026, 1, 15, 12, 0), grid_import_kwh=10.0, tempo_color="RED"),
        HourlyRecord(timestamp=datetime(2026, 1, 16, 3, 0), grid_import_kwh=10.0, tempo_color="BLUE"),
    ]
    sim = run_simulation(records, [tempo], WhatIfParams(subscribed_kva=9, current_tariff_id="edf_tempo"))
    res = sim.tariffs[0]
    expected_energy = 10.0 * tempo.rates["red_hp"] + 10.0 * tempo.rates["red_hc"]
    assert abs(res.energy_cost_eur - expected_energy) < 0.02


def test_ev_shift_to_hc_reduces_tou_cost_and_conserves_energy():
    tariffs = _default_tariffs()
    base_t = next(t for t in tariffs if t.id == "edf_bleu_base")
    hphc_t = next(t for t in tariffs if t.id == "edf_bleu_hphc_nuit")

    # 24 hours where EV charges 12 kWh during HP (18h, 19h)
    records = []
    for h in range(24):
        ev = 6.0 if h in (18, 19) else 0.0
        records.append(
            HourlyRecord(
                timestamp=datetime(2026, 3, 10, h, 0),
                grid_import_kwh=0.5 + ev,
                ev_kwh=ev,
                tempo_color="BLUE",
            )
        )

    sim_no_shift = run_simulation(records, [base_t, hphc_t], WhatIfParams(ev_shift_to_hc_pct=0))
    sim_shifted = run_simulation(records, [base_t, hphc_t], WhatIfParams(ev_shift_to_hc_pct=100))

    hphc_before = next(t for t in sim_no_shift.tariffs if t.tariff_id == "edf_bleu_hphc_nuit")
    hphc_after = next(t for t in sim_shifted.tariffs if t.tariff_id == "edf_bleu_hphc_nuit")
    base_before = next(t for t in sim_no_shift.tariffs if t.tariff_id == "edf_bleu_base")
    base_after = next(t for t in sim_shifted.tariffs if t.tariff_id == "edf_bleu_base")

    # Energy conserved
    assert abs((hphc_before.hp_kwh + hphc_before.hc_kwh) - (hphc_after.hp_kwh + hphc_after.hc_kwh)) < 0.2
    # HP/HC cost drops strictly, Base cost is unchanged
    assert hphc_after.energy_cost_eur < hphc_before.energy_cost_eur
    assert abs(base_after.energy_cost_eur - base_before.energy_cost_eur) < 0.01


def test_ev_shift_to_solar_absorbs_export():
    tariffs = _default_tariffs()
    base_t = next(t for t in tariffs if t.id == "edf_bleu_base")

    records = []
    for h in range(24):
        ev = 5.0 if h in (19, 20) else 0.0
        export = 4.0 if h in (12, 13, 14) else 0.0
        imp = ev if export == 0 else 0.0
        records.append(
            HourlyRecord(
                timestamp=datetime(2026, 6, 15, h, 0),
                grid_import_kwh=imp,
                grid_export_kwh=export,
                ev_kwh=ev,
                tempo_color="BLUE",
            )
        )

    sim = run_simulation(
        records,
        [base_t],
        WhatIfParams(ev_shift_to_solar_pct=100, solar_mode="oa_sell", solar_export_price_eur=0.10),
    )
    # 10 kWh EV shifted onto 12 kWh solar export -> 10 kWh solar-charged, 2 kWh remaining exported
    assert abs(sim.solar_summary.ev_solar_charged_kwh - 10.0) < 0.1
    assert abs(sim.solar_summary.export_remaining_kwh - 2.0) < 0.1


def test_heating_red_curtailment_only_impacts_red_hp():
    tariffs = _default_tariffs()
    tempo_t = next(t for t in tariffs if t.id == "edf_tempo")

    records = [
        HourlyRecord(timestamp=datetime(2026, 1, 20, 10, 0), grid_import_kwh=4.0, heating_kwh=3.0, tempo_color="RED"),
        HourlyRecord(timestamp=datetime(2026, 1, 20, 23, 0), grid_import_kwh=4.0, heating_kwh=3.0, tempo_color="RED"),
    ]
    sim0 = run_simulation(records, [tempo_t], WhatIfParams(heating_red_curtailment_pct=0))
    sim50 = run_simulation(records, [tempo_t], WhatIfParams(heating_red_curtailment_pct=50))

    # 50% of 3 kWh at 10:00 (Red HP) = 1.5 kWh saved at red_hp price
    diff = sim0.tariffs[0].energy_cost_eur - sim50.tariffs[0].energy_cost_eur
    expected_saving = 1.5 * tempo_t.rates["red_hp"]
    assert abs(diff - expected_saving) < 0.02


def test_physical_battery_increases_self_consumption():
    tariffs = _default_tariffs()
    demo = generate_realistic_demo_dataset(days=30, seed=7)

    sim_no_bat = run_simulation(demo, tariffs, WhatIfParams(battery_capacity_kwh=0))
    sim_bat = run_simulation(demo, tariffs, WhatIfParams(battery_capacity_kwh=10))

    assert sim_bat.solar_summary.battery_self_consumed_kwh > 20.0
    assert sim_bat.tariffs[0].net_total_eur < sim_no_bat.tariffs[0].net_total_eur


def test_kva_analysis_detects_sheddable_peaks():
    tariffs = _default_tariffs()
    records = [
        HourlyRecord(
            timestamp=datetime(2026, 1, 10, 19, 0),
            grid_import_kwh=7.5,
            ev_kwh=5.0,
            heating_kwh=1.5,
            peak_power_kw=8.2,
            tempo_color="BLUE",
        ),
        HourlyRecord(
            timestamp=datetime(2026, 1, 10, 20, 0),
            grid_import_kwh=2.0,
            peak_power_kw=2.5,
            tempo_color="BLUE",
        ),
    ]
    sim = run_simulation(records, tariffs, WhatIfParams(subscribed_kva=9))
    tier6 = next(k for k in sim.kva_analysis if k.kva == 6)
    tier9 = next(k for k in sim.kva_analysis if k.kva == 9)

    assert tier6.hours_exceeded == 1
    assert tier6.sheddable_with_ev_or_heating_pct == 100.0
    assert tier9.hours_exceeded == 0


def test_enedis_csv_parser(tmp_path: Path):
    sample_csv = "\n".join(
        [
            "Identifiant PRM;12345678901234",
            "Horodate;Valeur (W)",
            "2026-01-15T10:00:00+01:00;2000",
            "2026-01-15T10:30:00+01:00;4000",
            "2026-01-15T11:00:00+01:00;1000",
            "2026-01-15T11:30:00+01:00;1000",
        ]
    )
    tempo_svc = TempoCalendarService(tmp_path)
    records = asyncio.run(parse_enedis_csv(sample_csv, tempo_svc))
    # Preserves native 30-min granularity
    assert len(records) == 4
    assert all(r.step_minutes == 30 for r in records)
    assert abs((records[0].grid_import_kwh + records[1].grid_import_kwh) - 3.0) < 0.01
    assert abs(records[1].peak_power_kw - 4.0) < 0.01
    assert abs((records[2].grid_import_kwh + records[3].grid_import_kwh) - 1.0) < 0.01


def test_half_hour_hc_windows_exact_billing():
    tariffs = _default_tariffs()
    half_h = next(t for t in tariffs if t.id == "edf_bleu_hphc_demi_heure")

    # 22:00 = HP, 22:30 = HC, 06:00 = HC, 06:30 = HP
    records = [
        HourlyRecord(timestamp=datetime(2026, 2, 10, 22, 0), grid_import_kwh=2.0, step_minutes=30),
        HourlyRecord(timestamp=datetime(2026, 2, 10, 22, 30), grid_import_kwh=2.0, step_minutes=30),
        HourlyRecord(timestamp=datetime(2026, 2, 11, 6, 0), grid_import_kwh=2.0, step_minutes=30),
        HourlyRecord(timestamp=datetime(2026, 2, 11, 6, 30), grid_import_kwh=2.0, step_minutes=30),
    ]
    sim = run_simulation(records, [half_h], WhatIfParams(subscribed_kva=9, current_tariff_id=half_h.id))
    res = sim.tariffs[0]
    assert sim.dataset.step_minutes == 30
    assert abs(res.hp_kwh - 4.0) < 0.01
    assert abs(res.hc_kwh - 4.0) < 0.01
    expected_energy = 4.0 * half_h.rates["hp"] + 4.0 * half_h.rates["hc"]
    assert abs(res.energy_cost_eur - expected_energy) < 0.02


def test_myelectricaldata_client_chunking_cache_and_ha_merge(tmp_path: Path):
    from datetime import date
    import httpx
    from app.myelectricaldata import MyElectricalDataClient, merge_enedis_with_ha_submeters

    call_log = []

    def handler(request: httpx.Request) -> httpx.Response:
        call_log.append(str(request.url))
        # Parse start/end from path: /<type>/<prm>/start/<start>/end/<end>/
        parts = [p for p in request.url.path.split("/") if p]
        kind = parts[0]
        start_d = date.fromisoformat(parts[3])
        end_d = date.fromisoformat(parts[5])
        readings = []
        cur = start_d
        while cur < end_d:
            val_w = "2000" if kind == "consumption_load_curve" else "1000"
            readings.append({"date": f"{cur.isoformat()} 12:00:00", "value": val_w})
            readings.append({"date": f"{cur.isoformat()} 12:30:00", "value": val_w})
            cur += timedelta(days=1)
        return httpx.Response(200, json={"meter_reading": {"interval_reading": readings}})

    transport = httpx.MockTransport(handler)
    tempo_svc = TempoCalendarService(tmp_path)
    med = MyElectricalDataClient(
        prm="12345678901234",
        token="secret-med-token",
        data_dir=tmp_path,
        transport=transport,
    )

    # 10 days -> must chunk into 2 x <=7-day requests for consumption + 2 for production = 4 calls
    records, stats = asyncio.run(
        med.fetch_30min_records(
            days_history=10,
            tempo_service=tempo_svc,
            include_production=True,
            end_date=date(2026, 2, 10),
        )
    )
    assert stats["api_calls"] == 4
    assert len(records) == 20
    assert all(r.step_minutes == 30 for r in records)
    assert abs(records[0].grid_import_kwh - 1.0) < 0.01  # 2000W * 0.5h = 1.0 kWh
    assert abs(records[0].grid_export_kwh - 0.5) < 0.01  # 1000W * 0.5h = 0.5 kWh

    # Second call on the exact same period must hit local cache with 0 API calls
    call_log.clear()
    records2, stats2 = asyncio.run(
        med.fetch_30min_records(
            days_history=10,
            tempo_service=tempo_svc,
            include_production=True,
            end_date=date(2026, 2, 10),
        )
    )
    assert stats2["api_calls"] == 0
    assert len(call_log) == 0
    assert len(records2) == 20

    # Merge hourly HA sub-meters onto 30-min Linky intervals (split evenly across 12:00 and 12:30)
    ha_records = [
        HourlyRecord(
            timestamp=datetime(2026, 2, 1, 12, 0),
            grid_import_kwh=2.0,
            ev_kwh=1.2,
            heating_kwh=0.6,
            freezer_kwh=0.08,
        )
    ]
    merged = merge_enedis_with_ha_submeters(records, ha_records)
    day1_slots = [r for r in merged if r.timestamp.date() == date(2026, 2, 1)]
    assert len(day1_slots) == 2
    assert abs(sum(r.ev_kwh for r in day1_slots) - 1.2) < 0.01
    assert abs(sum(r.heating_kwh for r in day1_slots) - 0.6) < 0.01
    assert abs(sum(r.freezer_kwh for r in day1_slots) - 0.08) < 0.01


def test_battery_purchase_roi_and_daily_telemetry():
    tariffs = _default_tariffs()
    demo = generate_realistic_demo_dataset(days=90, seed=11)

    sim_no_bat = run_simulation(demo, tariffs, WhatIfParams(battery_capacity_kwh=0))
    assert sim_no_bat.battery_analysis is None

    sim_bat = run_simulation(
        demo,
        tariffs,
        WhatIfParams(
            battery_capacity_kwh=10.0,
            battery_price_eur=4800.0,
            battery_lifespan_years=12,
            solar_mode="oa_sell",
            solar_export_price_eur=0.10,
        ),
    )
    bat = sim_bat.battery_analysis
    assert bat is not None
    assert bat.capacity_kwh == 10.0
    assert bat.purchase_price_eur == 4800.0
    assert bat.amortized_annual_cost_eur == 400.0
    assert len(bat.hourly_profile) == 24
    assert len(bat.daily_usage) >= 90
    assert len(bat.monthly_usage) >= 3
    assert len(bat.roi_by_tariff) == len(tariffs)
    # Net savings must properly deduct lost OA export revenue from gross import savings
    assert bat.annual_lost_export_revenue_eur > 0
    assert abs(
        (bat.annual_gross_import_savings_eur - bat.annual_lost_export_revenue_eur)
        - bat.annual_net_savings_eur
    ) < 1.0
    assert bat.payback_years is not None and bat.payback_years > 0
    assert bat.lcos_eur_per_kwh is not None and bat.lcos_eur_per_kwh > 0


def test_battery_grid_arbitrage_reduces_tempo_red_cost():
    tariffs = _default_tariffs()
    tempo = next(t for t in tariffs if t.id == "edf_tempo")

    # Winter RED day with zero solar: HC night 00h-05h (0.15€), HP day 06h-21h (0.66€)
    records = []
    for h in range(24):
        imp = 0.4 if h < 6 else 2.5
        records.append(
            HourlyRecord(
                timestamp=datetime(2026, 1, 20, h, 0),
                grid_import_kwh=imp,
                grid_export_kwh=0.0,
                tempo_color="RED",
            )
        )

    sim_solar_only = run_simulation(
        records,
        [tempo],
        WhatIfParams(
            battery_capacity_kwh=10.0,
            battery_price_eur=4000.0,
            battery_grid_arbitrage=False,
        ),
    )
    sim_arb = run_simulation(
        records,
        [tempo],
        WhatIfParams(
            battery_capacity_kwh=10.0,
            battery_price_eur=4000.0,
            battery_grid_arbitrage=True,
        ),
    )
    assert sim_arb.battery_analysis is not None
    assert sim_arb.battery_analysis.total_charged_grid_kwh > 4.0
    assert sim_arb.tariffs[0].net_total_eur < sim_solar_only.tariffs[0].net_total_eur


def test_anomaly_detector_flags_baseload_drift_and_ignores_ev_heating():
    from app.anomalies import analyze_anomalies

    records = []
    # Months 1-3: quiet 200 W standby (+ heavy EV/heating at night that MUST be ignored!)
    # Month 4: standby jumps to 300 W (+50% drift!)
    start = datetime(2026, 1, 1, 0, 0)
    for d in range(120):
        day_dt = start + timedelta(days=d)
        standby_kw = 0.30 if d >= 90 else 0.20
        for h in range(24):
            ev = 5.0 if (h in (2, 3) and d % 2 == 0) else 0.0
            heat = 1.5 if (h in (1, 4) and d < 60) else 0.0
            records.append(
                HourlyRecord(
                    timestamp=day_dt.replace(hour=h),
                    grid_import_kwh=standby_kw + ev + heat,
                    ev_kwh=ev,
                    heating_kwh=heat,
                    freezer_kwh=0.04,
                )
            )

    res = analyze_anomalies(records, avg_kwh_price_eur=0.20)
    assert abs(res.reference_baseload_watts - 200.0) < 5.0
    assert abs(res.current_baseload_watts - 300.0) < 5.0
    assert res.baseload_drift_detected is True
    assert res.baseload_drift_pct > 45.0
    assert res.extra_drift_cost_eur_per_year > 150.0
    assert res.has_active_alert is True


def test_anomaly_detector_flags_freezer_rolling_spike():
    from app.anomalies import analyze_anomalies

    records = []
    start = datetime(2026, 5, 1, 0, 0)
    for d in range(36):
        day_dt = start + timedelta(days=d)
        # Normal freezer = 0.04 kWh/h (~0.96 kWh/day); day 34 spikes to 0.11 kWh/h (~2.64 kWh/day)
        frz = 0.11 if d == 34 else 0.04
        for h in range(24):
            records.append(
                HourlyRecord(
                    timestamp=day_dt.replace(hour=h),
                    grid_import_kwh=0.22 + frz,
                    freezer_kwh=frz,
                )
            )

    res = analyze_anomalies(records, avg_kwh_price_eur=0.20)
    freezer_anoms = [a for a in res.appliance_anomalies if a.appliance_key == "freezer"]
    assert len(freezer_anoms) == 1
    assert freezer_anoms[0].date == "2026-06-04"
    assert freezer_anoms[0].z_score >= 4.0
    assert freezer_anoms[0].severity == "critical"
    assert res.recent_anomalies_count >= 1
    assert res.has_active_alert is True


def test_classify_compatible_entities_filters_strictly():
    from app.ha_client import classify_compatible_entities

    fake_states = [
        # Compatible LTS energy sensor
        {
            "entity_id": "sensor.pince_reseau_kwh",
            "state": "4128.5",
            "attributes": {
                "friendly_name": "Pince Réseau Soutirage",
                "device_class": "energy",
                "state_class": "total_increasing",
                "unit_of_measurement": "kWh",
            },
        },
        # Energy sensor WITHOUT LTS state_class
        {
            "entity_id": "sensor.custom_energy_no_lts",
            "state": "12",
            "attributes": {
                "friendly_name": "Ancien compteur énergie",
                "device_class": "energy",
                "unit_of_measurement": "kWh",
            },
        },
        # Compatible LTS power sensor
        {
            "entity_id": "sensor.pince_puissance_w",
            "state": "1250",
            "attributes": {
                "friendly_name": "Puissance Réseau",
                "device_class": "power",
                "state_class": "measurement",
                "unit_of_measurement": "W",
            },
        },
        # Incompatible sensors that MUST be excluded
        {
            "entity_id": "sensor.salon_temperature",
            "state": "20.5",
            "attributes": {"device_class": "temperature", "unit_of_measurement": "°C"},
        },
        {
            "entity_id": "input_number.fake_kwh",
            "state": "10",
            "attributes": {"unit_of_measurement": "kWh"},
        },
        {
            "entity_id": "sensor.tariff_optimizer_night_baseload",
            "state": "240",
            "attributes": {"device_class": "power", "unit_of_measurement": "W", "state_class": "measurement"},
        },
    ]

    energy, power = classify_compatible_entities(fake_states)
    assert [e["entity_id"] for e in energy] == ["sensor.pince_reseau_kwh", "sensor.custom_energy_no_lts"]
    assert energy[0]["lts_compatible"] is True
    assert energy[1]["lts_compatible"] is False
    assert [p["entity_id"] for p in power] == ["sensor.pince_puissance_w"]
    assert power[0]["lts_compatible"] is True


def test_solar_physics_orientation_peaks_and_french_yields():
    from app.solar import DEFAULT_CLEARNESS_INDEX, synthesize_added_solar_kwh

    start = datetime(2025, 1, 1, 0, 0)
    records = [
        HourlyRecord(timestamp=start + timedelta(hours=i), grid_import_kwh=0.5)
        for i in range(365 * 24)
    ]
    clearness = [DEFAULT_CLEARNESS_INDEX] * len(records)
    south, east, west = synthesize_added_solar_kwh(
        records, clearness, south_kwp=1.0, east_kwp=1.0, west_kwp=1.0, tilt_deg=30.0, latitude_deg=46.5
    )

    # Realistic metropolitan France PVGIS yields (kWh/kWp/yr)
    assert 1100.0 <= sum(south) <= 1350.0
    assert 820.0 <= sum(east) <= 1080.0
    assert 820.0 <= sum(west) <= 1080.0
    assert abs(sum(east) - sum(west)) < 5.0
    assert sum(south) > sum(east)

    # Peak hour ordering in June: East (morning) < South (solar noon) < West (afternoon)
    june_by_hour = {h: [0.0, 0.0, 0.0] for h in range(24)}
    for rec, s_v, e_v, w_v in zip(records, south, east, west):
        if rec.timestamp.month == 6:
            june_by_hour[rec.timestamp.hour][0] += s_v
            june_by_hour[rec.timestamp.hour][1] += e_v
            june_by_hour[rec.timestamp.hour][2] += w_v
    east_peak = max(june_by_hour, key=lambda h: june_by_hour[h][1])
    south_peak = max(june_by_hour, key=lambda h: june_by_hour[h][0])
    west_peak = max(june_by_hour, key=lambda h: june_by_hour[h][2])
    assert east_peak < south_peak < west_peak


def test_solar_extension_reduces_bill_and_computes_orientation_duel():
    tariffs = _default_tariffs()
    records = generate_realistic_demo_dataset(days=90, seed=7)

    base_sim = run_simulation(records, tariffs, WhatIfParams(solar_mode="none"))
    ext_sim = run_simulation(
        records,
        tariffs,
        WhatIfParams(
            solar_mode="none",
            solar_add_east_kwp=0.8,
            solar_add_west_kwp=0.8,
            solar_add_price_eur=1800.0,
            solar_add_tilt_deg=30,
            solar_add_lifespan_years=25,
        ),
    )

    sa = ext_sim.solar_analysis
    assert sa is not None
    assert sa.has_production_sensor is True
    assert sa.existing_prod_kwh > 0
    assert 0 < sa.existing_self_consumption_rate_pct <= 100
    assert sa.added_total_kwp == 1.6
    assert sa.added_prod_kwh > 500
    assert sa.added_self_consumed_kwh > 0
    assert sa.annual_net_savings_eur > 0
    assert sa.payback_years is not None and sa.payback_years > 0
    assert sa.lcoe_eur_per_kwh is not None and 0.01 < sa.lcoe_eur_per_kwh < 0.25
    assert len(sa.hourly_curve) == 24
    assert len(sa.monthly_curve) >= 3
    assert len(sa.orientation_comparison) == 5
    # Orientation duel must be sorted by annual_net_savings_eur descending
    savings_order = [s.annual_net_savings_eur for s in sa.orientation_comparison]
    assert savings_order == sorted(savings_order, reverse=True)

    # Bill on best tariff strictly decreased with added panels
    base_best = next(t for t in base_sim.tariffs if t.tariff_id == base_sim.best_tariff_id)
    ext_same = next(t for t in ext_sim.tariffs if t.tariff_id == base_sim.best_tariff_id)
    assert ext_same.net_total_eur < base_best.net_total_eur

    # Export-only fallback (no solar_production_kwh sensor, no existing panels configured)
    export_only_records = [r.model_copy(update={"solar_production_kwh": 0.0}) for r in records]
    fallback_sim = run_simulation(
        export_only_records,
        tariffs,
        WhatIfParams(solar_add_south_kwp=0.8, solar_add_price_eur=900.0),
    )
    assert fallback_sim.solar_analysis is not None
    assert fallback_sim.solar_analysis.has_production_sensor is False
    assert fallback_sim.solar_analysis.existing_prod_is_estimated is False
    assert fallback_sim.solar_analysis.added_prod_kwh > 0
    assert len(fallback_sim.solar_analysis.orientation_comparison) == 5

    # Configured existing panels (e.g. 4 South panels = 1.6 kWp) WITHOUT PV sensor reconstructs existing prod & yield
    configured_no_sensor = run_simulation(
        export_only_records,
        tariffs,
        WhatIfParams(
            existing_solar_south_kwp=1.6,
            existing_solar_tilt_deg=30,
            solar_add_east_kwp=0.8,
            solar_add_west_kwp=0.8,
            solar_add_price_eur=1800.0,
        ),
    )
    sa_est = configured_no_sensor.solar_analysis
    assert sa_est is not None
    assert sa_est.has_production_sensor is False
    assert sa_est.existing_prod_is_estimated is True
    assert sa_est.existing_configured_kwp == 1.6
    assert sa_est.existing_prod_kwh > 0
    assert sa_est.existing_specific_yield_kwh_per_kwp is not None and sa_est.existing_specific_yield_kwh_per_kwp > 400

    # Configured existing panels WITH PV sensor uses exact configured kWp for specific yield
    configured_with_sensor = run_simulation(
        records,
        tariffs,
        WhatIfParams(existing_solar_south_kwp=6.0, existing_solar_tilt_deg=30),
    )
    sa_meas = configured_with_sensor.solar_analysis
    assert sa_meas is not None
    assert sa_meas.has_production_sensor is True
    assert sa_meas.existing_prod_is_estimated is False
    assert sa_meas.existing_configured_kwp == 6.0
    assert sa_meas.existing_specific_yield_kwh_per_kwp is not None and 400 < sa_meas.existing_specific_yield_kwh_per_kwp < 1800


def test_fastapi_endpoints_end_to_end():
    client = TestClient(app)
    r_status = client.get("/api/status")
    assert r_status.status_code == 200
    assert r_status.json()["hours_loaded"] == 365 * 24

    r_ent = client.get("/api/ha/entities")
    assert r_ent.status_code == 200
    assert "energy_entities" in r_ent.json()
    assert "power_entities" in r_ent.json()

    r_sim = client.post(
        "/api/simulate",
        json={
            "subscribed_kva": 9,
            "current_tariff_id": "edf_bleu_base",
            "ev_shift_to_hc_pct": 80,
            "heating_red_curtailment_pct": 50,
            "battery_capacity_kwh": 10,
            "battery_price_eur": 4800,
            "battery_lifespan_years": 12,
            "battery_grid_arbitrage": True,
            "existing_solar_south_kwp": 1.6,
            "existing_solar_tilt_deg": 30,
            "solar_add_east_kwp": 0.8,
            "solar_add_west_kwp": 0.8,
            "solar_add_price_eur": 1800,
        },
    )
    assert r_sim.status_code == 200
    payload = r_sim.json()
    assert len(payload["tariffs"]) >= 8
    assert len(payload["hourly_profile"]) == 24
    assert len(payload["kva_analysis"]) == 4
    assert len(payload["top_expensive_days"]) == 10
    assert payload["battery_analysis"] is not None
    assert len(payload["battery_analysis"]["hourly_profile"]) == 24
    assert len(payload["battery_analysis"]["daily_usage"]) >= 365
    assert payload["solar_analysis"] is not None
    assert payload["solar_analysis"]["existing_configured_kwp"] == 1.6
    assert payload["solar_analysis"]["added_total_kwp"] == 1.6
    assert len(payload["solar_analysis"]["hourly_curve"]) == 24
    assert len(payload["solar_analysis"]["orientation_comparison"]) == 5
    assert payload["anomaly_analysis"] is not None
    assert payload["anomaly_analysis"]["baseload_drift_detected"] is True
    assert any(
        a["appliance_key"] == "freezer"
        for a in payload["anomaly_analysis"]["appliance_anomalies"]
    )


def test_frontend_html_ids_and_tooltip_bindings():
    import json
    import re
    import shutil
    import subprocess

    static_dir = Path(__file__).resolve().parent.parent / "tariff_optimizer" / "app" / "static"
    html = (static_dir / "index.html").read_text(encoding="utf-8")
    js = (static_dir / "app.js").read_text(encoding="utf-8")

    html_ids = set(re.findall(r'id="([^"]+)"', html))
    js_direct_ids = set(re.findall(r'\$\("([^"]+)"\)', js))
    js_feedback_ids = set(re.findall(r'setFeedback\("([^"]+)"', js))
    js_spec_ids = set(re.findall(r'\{\s*id:\s*"([^"]+)"', js))

    # Extract all string literals inside reactiveIds = [ ... ] and advisorReactiveIds = [ ... ]
    reactive_match = re.search(r"const\s+reactiveIds\s*=\s*\[(.*?)\];", js, re.DOTALL)
    assert reactive_match is not None
    js_reactive_ids = set(re.findall(r'"([^"]+)"', reactive_match.group(1)))

    adv_reactive_match = re.search(r"const\s+advisorReactiveIds\s*=\s*\[(.*?)\];", js, re.DOTALL)
    assert adv_reactive_match is not None
    js_adv_reactive_ids = set(re.findall(r'"([^"]+)"', adv_reactive_match.group(1)))

    all_js_ids = js_direct_ids | js_feedback_ids | js_spec_ids | js_reactive_ids | js_adv_reactive_ids
    assert all_js_ids - html_ids == set(), f"Missing HTML IDs referenced in app.js: {sorted(all_js_ids - html_ids)}"
    assert "attachTooltip(" not in js
    assert "function bindTooltips(" in js

    # Execute app.js bootstrap in Node.js against the real IDs from index.html to guarantee
    # bindEvents()/initTabs() never hit `Cannot read properties of null (reading 'addEventListener')`
    if shutil.which("node"):
        harness = f"""
const fs = require('fs');
const ids = new Set({json.dumps(sorted(html_ids))});
const makeEl = (id) => ({{
  id,
  value: '',
  checked: false,
  textContent: '',
  innerHTML: '',
  title: '',
  className: '',
  open: false,
  dataset: {{}},
  style: {{}},
  files: [],
  classList: {{ toggle() {{}}, add() {{}}, remove() {{}} }},
  setAttribute() {{}},
  addEventListener() {{}},
  querySelectorAll() {{ return []; }},
  closest() {{ return null; }},
}});
const cache = new Map();
global.document = {{
  getElementById(id) {{
    if (!ids.has(id)) return null;
    if (!cache.has(id)) cache.set(id, makeEl(id));
    return cache.get(id);
  }},
  querySelectorAll() {{ return []; }},
  createElement() {{ return makeEl(''); }},
}};
global.window = {{ innerWidth: 1440, innerHeight: 900 }};
global.fetch = () => new Promise(() => {{}});
const origErr = console.error;
console.error = (...args) => {{ origErr(...args); process.exitCode = 1; }};
const code = fs.readFileSync({json.dumps(str(static_dir / "app.js"))}, 'utf8');
eval(code);
"""
        proc = subprocess.run(
            ["node", "-e", harness],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert proc.returncode == 0 and proc.stderr == "", f"app.js bootstrap failed in DOM harness:\n{proc.stderr}"


def test_index_html_cache_busting_and_static_headers():
    import re

    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200
    assert "no-store" in r.headers.get("cache-control", "")
    m_js = re.search(r'\./static/app\.js\?v=([0-9a-f]{10})', r.text)
    m_css = re.search(r'\./static/styles\.css\?v=([0-9a-f]{10})', r.text)
    assert m_js is not None, "index.html must inject content-hash ?v= on app.js"
    assert m_css is not None, "index.html must inject content-hash ?v= on styles.css"

    r_js = client.get(f"/static/app.js?v={m_js.group(1)}")
    assert r_js.status_code == 200
    assert "immutable" in r_js.headers.get("cache-control", "")

    r_js_unversioned = client.get("/static/app.js")
    assert r_js_unversioned.status_code == 200
    assert "no-cache" in r_js_unversioned.headers.get("cache-control", "")


def test_myelectricaldata_test_access_and_bearer_strip(tmp_path: Path):
    import httpx
    from app.myelectricaldata import MyElectricalDataClient

    seen_auth: list[str] = []
    seen_paths: list[str] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("Authorization", ""))
        seen_paths.append(request.url.path)
        return httpx.Response(200, json={"consent_expiration_date": "2027-06-01"})

    med_ok = MyElectricalDataClient(
        prm="12345678901234",
        token="Bearer my-raw-token-54",
        data_dir=tmp_path,
        transport=httpx.MockTransport(ok_handler),
    )
    res_ok = asyncio.run(med_ok.test_access())
    assert res_ok["valid"] is True
    assert "2027-06-01" in res_ok["message"]
    assert seen_auth == ["my-raw-token-54"]
    assert seen_paths == ["/valid_access/12345678901234/"]

    def err_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"description": "Token expired"})

    med_err = MyElectricalDataClient(
        prm="12345678901234",
        token="expired-token",
        data_dir=tmp_path,
        transport=httpx.MockTransport(err_handler),
    )
    res_err = asyncio.run(med_err.test_access())
    assert res_err["valid"] is False
    assert res_err["status_code"] == 403
    assert "Token expired" in res_err["message"]
    assert "myelectricaldata.fr" in res_err["message"]


def test_battery_solar_surplus_capture_and_combined_pv_roi():
    tariffs = _default_tariffs()
    records = generate_realistic_demo_dataset(days=90, seed=19)

    # 1. Battery alone on existing solar surplus boosts global self-consumption & autoproduction
    no_bat = run_simulation(records, tariffs, WhatIfParams(solar_mode="none", battery_capacity_kwh=0))
    bat_only = run_simulation(
        records,
        tariffs,
        WhatIfParams(
            solar_mode="none",
            battery_capacity_kwh=5.0,
            battery_price_eur=2800.0,
            battery_max_power_kw=2.5,
            battery_grid_arbitrage=False,
        ),
    )
    assert bat_only.battery_analysis is not None
    assert bat_only.solar_analysis is not None
    assert bat_only.battery_analysis.available_solar_surplus_kwh > 0
    assert 0 < bat_only.battery_analysis.solar_surplus_capture_pct <= 100.0
    assert bat_only.battery_analysis.total_charged_grid_kwh == 0.0
    assert bat_only.solar_analysis.new_self_consumption_rate_pct > no_bat.solar_analysis.existing_self_consumption_rate_pct
    assert bat_only.solar_analysis.new_autoproduction_rate_pct > no_bat.solar_analysis.existing_autoproduction_rate_pct

    # Hourly 24h solar curve must reflect battery flows only when a battery is active
    assert no_bat.solar_analysis is not None
    assert all(
        p.battery_charge_solar_kwh == 0.0 and p.battery_discharge_kwh == 0.0
        for p in no_bat.solar_analysis.hourly_curve
    )
    assert len(bat_only.solar_analysis.hourly_curve) == 24
    assert sum(p.battery_charge_solar_kwh for p in bat_only.solar_analysis.hourly_curve) > 0.0
    assert sum(p.battery_discharge_kwh for p in bat_only.solar_analysis.hourly_curve) > 0.0
    assert max(p.battery_soc_pct for p in bat_only.solar_analysis.hourly_curve) > 0.0

    # 2. Combined PV extension + Battery computes exact combined investment & ROI without double counting
    combined = run_simulation(
        records,
        tariffs,
        WhatIfParams(
            solar_mode="none",
            solar_add_east_kwp=0.8,
            solar_add_west_kwp=0.8,
            solar_add_price_eur=1800.0,
            battery_capacity_kwh=5.0,
            battery_price_eur=2800.0,
            battery_max_power_kw=2.5,
        ),
    )
    assert combined.solar_analysis is not None
    assert combined.solar_analysis.combined_investment_eur == 4600.0
    assert combined.solar_analysis.combined_annual_net_savings_eur > bat_only.battery_analysis.annual_net_savings_eur
    assert combined.solar_analysis.combined_payback_years is not None
    assert combined.solar_analysis.combined_payback_years > 0


def test_advisor_exact_billing_parity_with_simulator():
    from app.advisor import run_smart_advisor
    from app.market_catalog import BATTERY_MARKET_OFFERS
    from app.models import AdvisorRequest

    tariffs = _default_tariffs()
    records = generate_realistic_demo_dataset(days=90, seed=11)
    unique_days = len({r.timestamp.date().isoformat() for r in records})
    annual_scale = 365.0 / unique_days
    bat_eff_by_kwh = {b.capacity_kwh: b.roundtrip_eff for b in BATTERY_MARKET_OFFERS}

    for solar_mode, arb in (("none", False), ("oa_sell", False), ("virtual_battery", False), ("none", True)):
        req = AdvisorRequest(
            allow_tariff_change=True,
            allow_solar_addition=True,
            allow_battery_purchase=True,
            allow_battery_grid_arbitrage=arb,
            max_solar_kwp=2.0,
            price_tier="bons_plans",
            base_params=WhatIfParams(solar_mode=solar_mode),
        )
        res = run_smart_advisor(records, tariffs, req)
        assert res.evaluated_combinations > 20

        # Check exact billing parity against run_simulation on every recommended scenario
        for rec in res.recommendations:
            sc = rec.scenario
            sim = run_simulation(
                records,
                tariffs,
                WhatIfParams(
                    current_tariff_id=sc.tariff_id,
                    solar_mode=solar_mode,
                    solar_add_south_kwp=sc.solar_south_kwp,
                    solar_add_east_kwp=sc.solar_east_kwp,
                    solar_add_west_kwp=sc.solar_west_kwp,
                    battery_capacity_kwh=sc.battery_kwh,
                    battery_max_power_kw=sc.battery_max_power_kw or 2.5,
                    battery_roundtrip_eff=bat_eff_by_kwh.get(sc.battery_kwh, 0.89),
                    battery_grid_arbitrage=sc.battery_grid_arbitrage,
                ),
            )
            sim_bill_annual = next(
                t.net_total_eur for t in sim.tariffs if t.tariff_id == sc.tariff_id
            ) * annual_scale
            assert abs(sc.annual_bill_eur - sim_bill_annual) < 0.05, (
                f"Parity mismatch for mode={solar_mode}, arb={arb}, sc={sc.label}: "
                f"advisor={sc.annual_bill_eur} vs sim={sim_bill_annual}"
            )


def test_advisor_respects_user_constraints_and_budget():
    from app.advisor import run_smart_advisor
    from app.models import AdvisorRequest

    tariffs = _default_tariffs()
    records = generate_realistic_demo_dataset(days=60, seed=7)

    # 1. No tariff change allowed
    r_no_tf = run_smart_advisor(
        records,
        tariffs,
        AdvisorRequest(
            allow_tariff_change=False,
            allow_solar_addition=True,
            allow_battery_purchase=True,
            max_solar_kwp=2.0,
            base_params=WhatIfParams(current_tariff_id="edf_bleu_base", solar_mode="none"),
        ),
    )
    assert all(sc.tariff_id == "edf_bleu_base" for sc in r_no_tf.pareto_frontier)
    assert all(rec.scenario.tariff_id == "edf_bleu_base" for rec in r_no_tf.recommendations)

    # 2. No solar & no battery -> pure tariff optimization at 0 EUR
    r_tf_only = run_smart_advisor(
        records,
        tariffs,
        AdvisorRequest(
            allow_tariff_change=True,
            allow_solar_addition=False,
            allow_battery_purchase=False,
            base_params=WhatIfParams(current_tariff_id="edf_bleu_base"),
        ),
    )
    assert all(sc.capex_eur == 0.0 for sc in r_tf_only.pareto_frontier)
    assert all(rec.scenario.solar_total_kwp == 0.0 and rec.scenario.battery_kwh == 0.0 for rec in r_tf_only.recommendations)

    # 3. Strict budget cap of 1 100 EUR
    r_budget = run_smart_advisor(
        records,
        tariffs,
        AdvisorRequest(
            allow_tariff_change=True,
            allow_solar_addition=True,
            allow_battery_purchase=True,
            max_solar_kwp=6.0,
            max_budget_eur=1100.0,
            price_tier="bons_plans",
            base_params=WhatIfParams(solar_mode="none"),
        ),
    )
    assert all(sc.capex_eur <= 1100.0 for sc in r_budget.pareto_frontier)
    assert all(p.capex_eur <= 1100.0 for p in r_budget.all_plot_points)


def test_advisor_waterfall_decomposition_exact_and_pareto_nondominated():
    from app.advisor import run_smart_advisor
    from app.models import AdvisorRequest

    tariffs = _default_tariffs()
    records = generate_realistic_demo_dataset(days=90, seed=19)
    res = run_smart_advisor(
        records,
        tariffs,
        AdvisorRequest(
            allow_tariff_change=True,
            allow_solar_addition=True,
            allow_battery_purchase=True,
            max_solar_kwp=3.0,
            price_tier="bons_plans",
            base_params=WhatIfParams(solar_mode="none"),
        ),
    )

    # Exact algebraic waterfall sum on every Pareto & recommended scenario
    checked = list(res.pareto_frontier) + [r.scenario for r in res.recommendations]
    for sc in checked:
        d = sc.decomposition
        reconstructed = d.tariff_effect_eur + d.solar_effect_eur + d.battery_effect_eur + d.synergy_effect_eur
        assert abs(reconstructed - sc.annual_savings_eur) <= 0.02
        assert abs(d.total_annual_savings_eur - sc.annual_savings_eur) <= 0.01

    # Pareto frontier must be strictly increasing in both capex_eur and npv_eur
    assert len(res.pareto_frontier) >= 1
    for i in range(1, len(res.pareto_frontier)):
        prev = res.pareto_frontier[i - 1]
        curr = res.pareto_frontier[i]
        assert curr.capex_eur > prev.capex_eur
        assert curr.npv_eur > prev.npv_eur

    # No plot point may strictly dominate any Pareto frontier scenario on (capex, npv)
    for pf in res.pareto_frontier:
        for pt in res.all_plot_points:
            dominates = (
                pt.capex_eur <= pf.capex_eur
                and pt.npv_eur >= pf.npv_eur
                and (pt.capex_eur < pf.capex_eur or pt.npv_eur > pf.npv_eur + 1e-6)
            )
            assert not dominates, f"Plot point {pt.label} dominates Pareto point {pf.label}"


def test_advisor_never_smuggles_unprofitable_battery_behind_tariff_gain():
    from app.advisor import run_smart_advisor
    from app.models import AdvisorRequest

    tariffs = _default_tariffs()
    # Household with ZERO solar surplus, evening/night consumption on expensive Base tariff
    records = []
    start = datetime(2026, 1, 1, 0, 0)
    for d in range(60):
        day_dt = start + timedelta(days=d)
        for h in range(24):
            imp = 1.5 if h in (1, 2, 3, 4, 23) else 0.35
            records.append(
                HourlyRecord(
                    timestamp=day_dt.replace(hour=h),
                    grid_import_kwh=imp,
                    grid_export_kwh=0.0,
                    tempo_color="BLUE",
                )
            )

    res = run_smart_advisor(
        records,
        tariffs,
        AdvisorRequest(
            allow_tariff_change=True,
            allow_solar_addition=False,
            allow_battery_purchase=True,
            allow_battery_grid_arbitrage=False,
            price_tier="bons_plans",
            horizon_years=10,
            base_params=WhatIfParams(current_tariff_id="edf_bleu_base", solar_mode="none"),
        ),
    )
    # With zero solar surplus and no arbitrage, NO battery can be profitable despite huge tariff savings
    for rec in res.recommendations:
        assert rec.scenario.battery_kwh == 0.0
    assert any("Batterie écartée" in msg for msg in res.rejected_insights)


def test_advisor_recommends_battery_when_surplus_and_deal_price_justify_it():
    from app.advisor import run_smart_advisor
    from app.models import AdvisorRequest

    tariffs = _default_tariffs()
    # Household with strong existing solar surplus (8 kWh/day) & heavy evening load (6 kWh/evening), no OA sale
    records = []
    start = datetime(2026, 3, 1, 0, 0)
    for d in range(90):
        day_dt = start + timedelta(days=d)
        for h in range(24):
            exp = 1.6 if 11 <= h <= 15 else 0.0
            imp = 1.2 if 18 <= h <= 22 else (0.2 if (h < 8 or h == 23) else 0.0)
            records.append(
                HourlyRecord(
                    timestamp=day_dt.replace(hour=h),
                    grid_import_kwh=imp,
                    grid_export_kwh=exp,
                    solar_production_kwh=exp + (0.4 if 10 <= h <= 16 else 0.0),
                    tempo_color="BLUE",
                )
            )

    res_deal = run_smart_advisor(
        records,
        tariffs,
        AdvisorRequest(
            allow_tariff_change=False,
            allow_solar_addition=False,
            allow_battery_purchase=True,
            price_tier="bons_plans",
            horizon_years=10,
            discount_rate_pct=3.0,
            base_params=WhatIfParams(current_tariff_id="edf_bleu_base", solar_mode="none"),
        ),
    )
    best_deal = res_deal.recommendations[0].scenario
    assert best_deal.battery_kwh > 0.0
    assert best_deal.hardware_npv_eur > 0.0
    assert best_deal.irr_pct is not None and best_deal.irr_pct > 3.0

    # Comparing against pose_pro pricing must yield strictly lower NPV
    res_pro = run_smart_advisor(
        records,
        tariffs,
        AdvisorRequest(
            allow_tariff_change=False,
            allow_solar_addition=False,
            allow_battery_purchase=True,
            price_tier="pose_pro",
            horizon_years=10,
            discount_rate_pct=3.0,
            base_params=WhatIfParams(current_tariff_id="edf_bleu_base", solar_mode="none"),
        ),
    )
    best_pro = res_pro.recommendations[0].scenario
    assert best_deal.npv_eur > best_pro.npv_eur


def test_advisor_and_market_catalog_api_endpoints():
    client = TestClient(app)

    r_cat = client.get("/api/market-catalog")
    assert r_cat.status_code == 200
    cat = r_cat.json()
    assert len(cat["solar_offers"]) >= 5
    assert len(cat["battery_offers"]) >= 4
    assert any("solarchoc" in lnk["url"] for lnk in cat["watch_links"])
    assert any("materfrance" in lnk["url"] for lnk in cat["watch_links"])
    assert any("upwatt" in lnk["url"] for lnk in cat["watch_links"])
    assert any("dealabs" in lnk["url"] for lnk in cat["watch_links"])

    r_adv = client.post(
        "/api/advisor",
        json={
            "allow_tariff_change": True,
            "allow_solar_addition": True,
            "allow_battery_purchase": True,
            "max_solar_kwp": 2.0,
            "price_tier": "bons_plans",
            "horizon_years": 10,
        },
    )
    assert r_adv.status_code == 200
    adv = r_adv.json()
    assert adv["evaluated_combinations"] > 20
    assert len(adv["recommendations"]) >= 1
    assert len(adv["pareto_frontier"]) >= 1
    assert len(adv["assumptions"]) >= 4







