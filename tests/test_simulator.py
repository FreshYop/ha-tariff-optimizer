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
    assert len(records) == 2
    assert abs(records[0].grid_import_kwh - 3.0) < 0.01
    assert abs(records[0].peak_power_kw - 4.0) < 0.01
    assert abs(records[1].grid_import_kwh - 1.0) < 0.01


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


def test_fastapi_endpoints_end_to_end():
    client = TestClient(app)
    r_status = client.get("/api/status")
    assert r_status.status_code == 200
    assert r_status.json()["hours_loaded"] == 365 * 24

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

