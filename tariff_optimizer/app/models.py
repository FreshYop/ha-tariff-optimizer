from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field


TempoColor = Literal["BLUE", "WHITE", "RED"]
TariffType = Literal["base", "tou", "tempo", "peak_days"]
SolarMode = Literal["oa_sell", "virtual_battery", "none"]


class TariffDefinition(BaseModel):
    id: str
    name: str
    provider: str
    type: TariffType
    description: str = ""
    subscriptions_annual: Dict[int, float]
    hc_hours: List[int] = Field(default_factory=list)
    super_hc_hours: List[int] = Field(default_factory=list)
    hc_windows: List[str] = Field(default_factory=list)
    super_hc_windows: List[str] = Field(default_factory=list)
    weekend_as_hc: bool = False
    rates: Dict[str, float]


class HourlyRecord(BaseModel):
    timestamp: datetime
    grid_import_kwh: float = 0.0
    grid_export_kwh: float = 0.0
    solar_production_kwh: float = 0.0
    ev_kwh: float = 0.0
    heating_kwh: float = 0.0
    freezer_kwh: float = 0.0
    peak_power_kw: Optional[float] = None
    tempo_color: TempoColor = "BLUE"
    step_minutes: int = Field(default=60, ge=5, le=60)


class WhatIfParams(BaseModel):
    subscribed_kva: int = Field(default=9, ge=3, le=36)
    current_tariff_id: str = "edf_bleu_base"
    ev_shift_to_hc_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    ev_shift_to_solar_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    heating_red_curtailment_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    generic_hp_to_hc_pct: float = Field(default=0.0, ge=0.0, le=60.0)
    battery_capacity_kwh: float = Field(default=0.0, ge=0.0, le=30.0)
    battery_price_eur: float = Field(default=4500.0, ge=0.0, le=50000.0)
    battery_lifespan_years: int = Field(default=12, ge=3, le=25)
    battery_roundtrip_eff: float = Field(default=0.90, ge=0.5, le=1.0)
    battery_max_power_kw: float = Field(default=3.0, ge=0.5, le=15.0)
    battery_grid_arbitrage: bool = False
    solar_mode: SolarMode = "oa_sell"
    solar_export_price_eur: float = Field(default=0.10, ge=0.0, le=0.50)
    virtual_battery_monthly_eur: float = Field(default=12.0, ge=0.0, le=100.0)
    virtual_battery_turpe_eur: float = Field(default=0.055, ge=0.0, le=0.30)
    existing_solar_south_kwp: float = Field(default=0.0, ge=0.0, le=50.0)
    existing_solar_east_kwp: float = Field(default=0.0, ge=0.0, le=50.0)
    existing_solar_west_kwp: float = Field(default=0.0, ge=0.0, le=50.0)
    existing_solar_tilt_deg: int = Field(default=30, ge=0, le=90)
    solar_add_south_kwp: float = Field(default=0.0, ge=0.0, le=30.0)
    solar_add_east_kwp: float = Field(default=0.0, ge=0.0, le=30.0)
    solar_add_west_kwp: float = Field(default=0.0, ge=0.0, le=30.0)
    solar_add_price_eur: float = Field(default=1800.0, ge=0.0, le=50000.0)
    solar_add_tilt_deg: int = Field(default=30, ge=0, le=90)
    solar_add_lifespan_years: int = Field(default=25, ge=5, le=40)
    solar_latitude: float = Field(default=46.5, ge=41.0, le=51.5)


class HAConfig(BaseModel):
    ha_url: str = ""
    ha_token: str = ""
    grid_import_entity: str = ""
    grid_export_entity: str = ""
    solar_production_entity: str = ""
    ev_entity: str = ""
    heating_entity: str = ""
    freezer_entity: str = ""
    power_peak_entity: str = ""
    current_tariff_id: str = "edf_bleu_base"
    subscribed_kva: int = 9
    solar_export_price_eur: float = 0.10
    existing_solar_south_kwp: float = 0.0
    existing_solar_east_kwp: float = 0.0
    existing_solar_west_kwp: float = 0.0
    existing_solar_tilt_deg: int = 30
    days_history: int = 365
    publish_ha_sensors: bool = False
    med_prm: str = ""
    med_token: str = ""
    med_base_url: str = "https://www.myelectricaldata.fr"
    med_include_production: bool = True
    med_merge_ha_submeters: bool = True
    med_use_gateway_cache: bool = True


class ApplianceBreakdown(BaseModel):
    key: str
    label: str
    kwh: float
    cost_eur: float
    share_kwh_pct: float
    share_cost_pct: float


class TariffResult(BaseModel):
    tariff_id: str
    name: str
    provider: str
    type: TariffType
    description: str
    subscription_eur: float
    energy_cost_eur: float
    solar_revenue_eur: float
    virtual_battery_cost_eur: float
    net_total_eur: float
    delta_vs_current_eur: float
    delta_vs_best_eur: float
    avg_kwh_price_eur: float
    hp_kwh: float
    hc_kwh: float
    super_hc_kwh: float
    red_hp_kwh: float
    monthly_totals: Dict[str, float]
    appliance_breakdown: List[ApplianceBreakdown]


class KvaTierAnalysis(BaseModel):
    kva: int
    annual_subscription_eur: float
    delta_subscription_vs_current_eur: float
    hours_exceeded: int
    days_exceeded: int
    max_excess_kw: float
    max_recorded_kw: float
    sheddable_with_ev_or_heating_pct: float
    recommendation: str


class ExpensiveDay(BaseModel):
    date: str
    tempo_color: TempoColor
    total_kwh: float
    ev_kwh: float
    heating_kwh: float
    export_kwh: float
    cost_current_eur: float
    cost_best_eur: float
    cost_tempo_eur: float


class HourlyProfilePoint(BaseModel):
    hour: int
    grid_import_kwh: float
    grid_export_kwh: float
    ev_kwh: float
    heating_kwh: float
    freezer_kwh: float
    other_kwh: float


class BreakEvenAnalysis(BaseModel):
    current_hc_share_pct: float
    hphc_breakeven_pct: float
    is_hphc_profitable: bool
    tempo_red_hp_share_pct: float
    tempo_red_hp_kwh: float


class SolarSummary(BaseModel):
    total_import_kwh: float
    total_export_kwh: float
    battery_self_consumed_kwh: float
    ev_solar_charged_kwh: float
    virtual_battery_stored_kwh: float
    virtual_battery_drawn_kwh: float
    export_remaining_kwh: float
    solar_revenue_eur: float


class DatasetSummary(BaseModel):
    source: str
    hours_count: int
    days_count: int
    step_minutes: int = 60
    start_date: str
    end_date: str
    total_import_kwh: float
    total_export_kwh: float
    total_solar_prod_kwh: float = 0.0
    total_ev_kwh: float
    total_heating_kwh: float
    total_freezer_kwh: float
    tempo_days_blue: int
    tempo_days_white: int
    tempo_days_red: int


class BatteryHourlyPoint(BaseModel):
    hour: int
    avg_soc_pct: float
    avg_charge_solar_kwh: float
    avg_charge_grid_kwh: float
    avg_discharge_kwh: float


class BatteryMonthlyPoint(BaseModel):
    month: str
    charged_solar_kwh: float
    charged_grid_kwh: float
    discharged_kwh: float
    avg_max_soc_pct: float
    cycles: float
    net_savings_eur: float


class BatteryDailyPoint(BaseModel):
    date: str
    tempo_color: TempoColor
    soc_min_pct: float
    soc_max_pct: float
    charged_solar_kwh: float
    charged_grid_kwh: float
    discharged_kwh: float
    cycles: float


class BatteryTariffRoi(BaseModel):
    tariff_id: str
    tariff_name: str
    cost_without_battery_eur: float
    cost_with_battery_eur: float
    annual_net_savings_eur: float
    lost_export_revenue_eur: float
    gross_import_savings_eur: float
    payback_years: Optional[float] = None
    net_profit_over_lifespan_eur: float
    equivalent_cycles_per_year: float
    lcos_eur_per_kwh: Optional[float] = None


class BatteryAnalysis(BaseModel):
    reference_tariff_id: str
    reference_tariff_name: str
    capacity_kwh: float
    purchase_price_eur: float
    lifespan_years: int
    roundtrip_eff: float
    max_power_kw: float = 3.0
    grid_arbitrage_enabled: bool
    available_solar_surplus_kwh: float = 0.0
    solar_surplus_capture_pct: float = 0.0
    total_charged_solar_kwh: float
    total_charged_grid_kwh: float
    total_discharged_kwh: float
    annual_gross_import_savings_eur: float
    annual_lost_export_revenue_eur: float
    annual_net_savings_eur: float
    amortized_annual_cost_eur: float
    payback_years: Optional[float] = None
    net_profit_over_lifespan_eur: float
    lcos_eur_per_kwh: Optional[float] = None
    equivalent_full_cycles_per_year: float
    projected_lifetime_cycles: float
    days_used: int
    days_full_charge: int
    avg_daily_discharged_kwh: float
    avg_daily_peak_soc_pct: float
    hourly_profile: List[BatteryHourlyPoint]
    monthly_usage: List[BatteryMonthlyPoint]
    daily_usage: List[BatteryDailyPoint]
    roi_by_tariff: List[BatteryTariffRoi]


class MonthlyBaseloadPoint(BaseModel):
    month: str
    p10_watts: float
    p50_watts: float
    is_drift: bool


class ApplianceAnomaly(BaseModel):
    date: str
    appliance_key: str
    appliance_label: str
    daily_kwh: float
    rolling_mean_kwh: float
    z_score: float
    excess_kwh: float
    severity: Literal["warning", "critical"]
    message: str


class AnomalyAnalysis(BaseModel):
    current_baseload_watts: float
    reference_baseload_watts: float
    baseload_drift_pct: float
    baseload_drift_detected: bool
    estimated_annual_baseload_kwh: float
    estimated_annual_baseload_cost_eur: float
    extra_drift_cost_eur_per_year: float
    monthly_baseload: List[MonthlyBaseloadPoint]
    appliance_anomalies: List[ApplianceAnomaly]
    recent_anomalies_count: int
    total_anomalies_count: int
    has_active_alert: bool


class SolarHourlyCurvePoint(BaseModel):
    hour: int
    existing_prod_kwh: float
    added_south_kwh: float
    added_east_kwh: float
    added_west_kwh: float
    total_prod_kwh: float
    gross_load_kwh: float
    battery_charge_solar_kwh: float = 0.0
    battery_charge_grid_kwh: float = 0.0
    battery_discharge_kwh: float = 0.0
    battery_soc_pct: float = 0.0


class SolarMonthlyCurvePoint(BaseModel):
    month: str
    existing_prod_kwh: float
    added_prod_kwh: float
    self_consumed_kwh: float
    exported_kwh: float
    added_net_savings_eur: float


class SolarOrientationScenario(BaseModel):
    id: str
    label: str
    south_kwp: float
    east_kwp: float
    west_kwp: float
    added_prod_kwh: float
    added_self_consumed_kwh: float
    added_export_kwh: float
    self_consumption_rate_pct: float
    annual_net_savings_eur: float
    payback_years: Optional[float] = None
    net_profit_lifespan_eur: float


class SolarProductionAnalysis(BaseModel):
    reference_tariff_id: str
    reference_tariff_name: str
    has_production_sensor: bool
    existing_prod_is_estimated: bool = False
    existing_configured_kwp: float = 0.0
    existing_south_kwp: float = 0.0
    existing_east_kwp: float = 0.0
    existing_west_kwp: float = 0.0
    existing_tilt_deg: int = 30
    estimated_existing_kwp: float
    existing_specific_yield_kwh_per_kwp: Optional[float] = None
    existing_prod_kwh: float
    existing_self_consumed_kwh: float
    existing_export_kwh: float
    existing_self_consumption_rate_pct: float
    existing_autoproduction_rate_pct: float
    existing_annual_savings_eur: float
    added_total_kwp: float
    added_south_kwp: float
    added_east_kwp: float
    added_west_kwp: float
    purchase_price_eur: float
    lifespan_years: int
    tilt_deg: int
    added_prod_kwh: float
    added_self_consumed_kwh: float
    added_export_kwh: float
    new_total_prod_kwh: float
    new_self_consumption_rate_pct: float
    new_autoproduction_rate_pct: float
    annual_import_savings_eur: float
    annual_export_revenue_eur: float
    annual_net_savings_eur: float
    amortized_annual_cost_eur: float
    payback_years: Optional[float] = None
    lcoe_eur_per_kwh: Optional[float] = None
    net_profit_over_lifespan_eur: float
    battery_solar_charged_kwh: float = 0.0
    battery_discharged_kwh: float = 0.0
    combined_investment_eur: float = 0.0
    combined_annual_net_savings_eur: float = 0.0
    combined_payback_years: Optional[float] = None
    hourly_curve: List[SolarHourlyCurvePoint]
    monthly_curve: List[SolarMonthlyCurvePoint]
    orientation_comparison: List[SolarOrientationScenario]


class SimulationResponse(BaseModel):
    dataset: DatasetSummary
    params: WhatIfParams
    best_tariff_id: str
    current_tariff_id: str
    annual_savings_eur: float
    tariffs: List[TariffResult]
    months: List[str]
    kva_analysis: List[KvaTierAnalysis]
    breakeven: BreakEvenAnalysis
    solar_summary: SolarSummary
    hourly_profile: List[HourlyProfilePoint]
    top_expensive_days: List[ExpensiveDay]
    battery_analysis: Optional[BatteryAnalysis] = None
    anomaly_analysis: Optional[AnomalyAnalysis] = None
    solar_analysis: Optional[SolarProductionAnalysis] = None


class AdvisorRequest(BaseModel):
    allow_tariff_change: bool = True
    allow_solar_addition: bool = True
    allow_battery_purchase: bool = True
    allow_battery_grid_arbitrage: bool = False
    max_solar_kwp: float = Field(default=3.0, ge=0.0, le=6.0)
    max_budget_eur: float = Field(default=0.0, ge=0.0, le=50000.0)
    price_tier: Literal["bons_plans", "marche_fr", "pose_pro"] = "bons_plans"
    horizon_years: int = Field(default=10, ge=5, le=25)
    discount_rate_pct: float = Field(default=3.0, ge=0.0, le=12.0)
    elec_inflation_pct: float = Field(default=2.0, ge=0.0, le=8.0)
    base_params: WhatIfParams = Field(default_factory=WhatIfParams)


class SavingsDecomposition(BaseModel):
    tariff_effect_eur: float
    solar_effect_eur: float
    battery_effect_eur: float
    synergy_effect_eur: float
    total_annual_savings_eur: float


class AdvisorScenario(BaseModel):
    id: str
    label: str
    tariff_id: str
    tariff_name: str
    tariff_provider: str
    tariff_changed: bool
    solar_south_kwp: float = 0.0
    solar_east_kwp: float = 0.0
    solar_west_kwp: float = 0.0
    solar_total_kwp: float = 0.0
    solar_orientation_label: str = "Aucun ajout"
    solar_offer_label: Optional[str] = None
    solar_price_eur: float = 0.0
    battery_kwh: float = 0.0
    battery_max_power_kw: float = 0.0
    battery_grid_arbitrage: bool = False
    battery_offer_label: Optional[str] = None
    battery_price_eur: float = 0.0
    capex_eur: float
    annual_bill_eur: float
    annual_savings_eur: float
    marginal_savings_vs_zero_capex_eur: float
    payback_years: Optional[float] = None
    hardware_payback_years: Optional[float] = None
    npv_eur: float
    hardware_npv_eur: float
    cumulative_net_cash_eur: float
    irr_pct: Optional[float] = None
    self_consumption_pct: float
    autoproduction_pct: float
    battery_surplus_capture_pct: float = 0.0
    annual_co2_avoided_kg: float = 0.0
    is_pareto_optimal: bool = False
    decomposition: SavingsDecomposition
    math_proof: List[str]


class AdvisorRecommendation(BaseModel):
    strategy_key: Literal["zero_capex", "best_npv", "fastest_roi", "max_autonomy_profitable"]
    badge: str
    title: str
    subtitle: str
    why_chosen: str
    scenario: AdvisorScenario


class AdvisorPlotPoint(BaseModel):
    id: str
    label: str
    capex_eur: float
    npv_eur: float
    annual_savings_eur: float
    autoproduction_pct: float
    irr_pct: Optional[float] = None
    is_pareto: bool
    category: Literal["baseline", "tariff_only", "solar_only", "battery_only", "solar_battery"]
    strategy_key: Optional[str] = None


class AdvisorResponse(BaseModel):
    baseline_tariff_id: str
    baseline_tariff_name: str
    baseline_annual_bill_eur: float
    baseline_autoproduction_pct: float
    baseline_self_consumption_pct: float
    horizon_years: int
    discount_rate_pct: float
    elec_inflation_pct: float
    price_tier: str
    evaluated_combinations: int
    pareto_count: int
    recommendations: List[AdvisorRecommendation]
    pareto_frontier: List[AdvisorScenario]
    all_plot_points: List[AdvisorPlotPoint]
    rejected_insights: List[str]
    assumptions: List[str]

