from __future__ import annotations

from typing import List, Literal
from pydantic import BaseModel, Field

PriceTier = Literal["bons_plans", "marche_fr", "pose_pro"]


class SolarMarketOffer(BaseModel):
    id: str
    label: str
    kwp: float
    panel_count: int
    kit_type: Literal["plug_and_play", "autoconsommation"]
    deal_price_eur: float = Field(description="Meilleur tarif constaté (bons plans Dealabs / promos)")
    market_price_eur: float = Field(description="Tarif standard distributeurs FR (Solarchoc / MaterFrance / UpWatt + fixations)")
    pro_price_eur: float = Field(description="Estimation pose clé en main par installateur RGE")
    lifespan_years: int = 25
    source_name: str
    source_url: str
    reference_products: str
    notes: str = ""

    def price_for_tier(self, tier: PriceTier) -> float:
        if tier == "bons_plans":
            return self.deal_price_eur
        if tier == "pose_pro":
            return self.pro_price_eur
        return self.market_price_eur


class BatteryMarketOffer(BaseModel):
    id: str
    label: str
    capacity_kwh: float
    max_power_kw: float
    roundtrip_eff: float = 0.89
    lifespan_years: int = 12
    cycle_life: int = 6000
    deal_price_eur: float = Field(description="Meilleur tarif constaté (bons plans Dealabs / promos)")
    market_price_eur: float = Field(description="Tarif standard distributeurs FR avec compteur CT / accessoires")
    pro_price_eur: float = Field(description="Estimation batterie + pose / raccordement pro")
    source_name: str
    source_url: str
    reference_products: str
    notes: str = ""

    def price_for_tier(self, tier: PriceTier) -> float:
        if tier == "bons_plans":
            return self.deal_price_eur
        if tier == "pose_pro":
            return self.pro_price_eur
        return self.market_price_eur


class MarketSourceLink(BaseModel):
    name: str
    category: str
    url: str
    description: str


class MarketCatalogResponse(BaseModel):
    updated_at: str
    currency: str = "EUR"
    tier_descriptions: dict[str, str]
    solar_offers: List[SolarMarketOffer]
    battery_offers: List[BatteryMarketOffer]
    watch_links: List[MarketSourceLink]


# Verified French market reference prices (December 2026)
# Sources: Solarchoc.com, MaterFrance.fr, UpWatt.com, Marstek.fr, Zendure.fr, Dealabs.com
SOLAR_MARKET_OFFERS: List[SolarMarketOffer] = [
    SolarMarketOffer(
        id="pv_1000",
        label="Kit 1,0 kWc (2 panneaux 500 Wc + micro-onduleur)",
        kwp=1.0,
        panel_count=2,
        kit_type="plug_and_play",
        deal_price_eur=430.0,
        market_price_eur=560.0,
        pro_price_eur=2600.0,
        lifespan_years=25,
        source_name="MaterFrance / Solarchoc / UpWatt",
        source_url="https://www.materfrance.fr/kits-plug-and-play",
        reference_products="MaterFrance Plug&Play 1000W (429 € promo) · Solarchoc 1040W DMEGC + Hoymiles HMS1000 (529 €)",
        notes="Idéal pour effacer le talon de consommation sans travaux au tableau (prise dédiée).",
    ),
    SolarMarketOffer(
        id="pv_1600",
        label="Kit 1,6 kWc (3–4 panneaux bifaciaux + micro-onduleurs)",
        kwp=1.6,
        panel_count=4,
        kit_type="plug_and_play",
        deal_price_eur=640.0,
        market_price_eur=840.0,
        pro_price_eur=3600.0,
        lifespan_years=25,
        source_name="UpWatt / MaterFrance / Dealabs",
        source_url="https://www.upwatt.com/nos-produits/kits.html",
        reference_products="UpWatt 2×800Wc bifacial (~540–650 €) · MaterFrance 1500W Plug&Play (~650–780 € avec fixations)",
        notes="Très bon compromis en extension Est/Ouest (2 panneaux Est + 2 panneaux Ouest).",
    ),
    SolarMarketOffer(
        id="pv_2000",
        label="Kit 2,0 kWc (4 panneaux 500 Wc + micro-onduleurs)",
        kwp=2.0,
        panel_count=4,
        kit_type="autoconsommation",
        deal_price_eur=799.0,
        market_price_eur=1050.0,
        pro_price_eur=4500.0,
        lifespan_years=25,
        source_name="MaterFrance / UpWatt / Solarchoc",
        source_url="https://www.materfrance.fr/kits-autoconsommation",
        reference_products="MaterFrance Kit 2 kWc (799 € promo / 899 € std) · UpWatt 3×800Wc 2,4 kWc (699–869 €)",
        notes="Format polyvalent : 4 panneaux 500 Wc bifaciaux (possible en 100 % Sud ou 2 Est + 2 Ouest).",
    ),
    SolarMarketOffer(
        id="pv_3000",
        label="Kit 3,0 kWc (6 panneaux 500–520 Wc + micro-onduleurs)",
        kwp=3.0,
        panel_count=6,
        kit_type="autoconsommation",
        deal_price_eur=1099.0,
        market_price_eur=1650.0,
        pro_price_eur=6500.0,
        lifespan_years=25,
        source_name="MaterFrance / UpWatt / Solarchoc",
        source_url="https://www.solarchoc.com/31-kit-solaire-autoconsommation-3000w",
        reference_products="MaterFrance 3000W 6×500W (1 099 € promo) · UpWatt 4×800W 3,2 kWc (919–1 159 €) · Solarchoc 3120W DMEGC + Hoymiles (1 649 €)",
        notes="Seuil fiscal avantageux (≤ 3 kWc exonéré d'impôt sur le revenu en vente surplus). Raccordement coffret AC recommandé.",
    ),
    SolarMarketOffer(
        id="pv_4000",
        label="Kit 4,0 kWc (8 panneaux 500–520 Wc + micro-onduleurs)",
        kwp=4.0,
        panel_count=8,
        kit_type="autoconsommation",
        deal_price_eur=1550.0,
        market_price_eur=2100.0,
        pro_price_eur=8200.0,
        lifespan_years=25,
        source_name="Solarchoc / MaterFrance",
        source_url="https://www.solarchoc.com/38-kit-solaire-autoconsommation-4000w",
        reference_products="Solarchoc 4160W 8×520W DMEGC + 2×Hoymiles HMS2000 (~1 650–2 100 € avec coffret/fixations)",
        notes="Pertinent pour foyers > 6 000 kWh/an, PAC, piscine ou charge VE en journée.",
    ),
    SolarMarketOffer(
        id="pv_6000",
        label="Kit 6,0 kWc (12 panneaux 520 Wc + micro-onduleurs)",
        kwp=6.0,
        panel_count=12,
        kit_type="autoconsommation",
        deal_price_eur=2350.0,
        market_price_eur=2850.0,
        pro_price_eur=11500.0,
        lifespan_years=25,
        source_name="Solarchoc / MaterFrance",
        source_url="https://www.solarchoc.com/32-kit-solaire-autoconsommation-6000w",
        reference_products="Solarchoc 6240W 12×520W DMEGC + 3×Hoymiles HMS2000 (2 579 €) · Solarchoc 5200W (2 039 €)",
        notes="Grande installation monophasée (max 6 kVA en monophasé). Souvent optimal couplé à une batterie 5–10 kWh.",
    ),
]


BATTERY_MARKET_OFFERS: List[BatteryMarketOffer] = [
    BatteryMarketOffer(
        id="bat_2000",
        label="Batterie Plug&Play ~2,0 kWh (0,8 kW AC)",
        capacity_kwh=2.0,
        max_power_kw=0.8,
        roundtrip_eff=0.88,
        lifespan_years=10,
        cycle_life=6000,
        deal_price_eur=599.0,
        market_price_eur=859.0,
        pro_price_eur=1450.0,
        source_name="Zendure / UpWatt / MaterFrance / Dealabs",
        source_url="https://www.upwatt.com/nos-produits/stockage-d-energie/batteries-solaires-plug-and-play.html",
        reference_products="Zendure SolarFlow 800 Pro 2 1,92 kWh (479–599 € promo) · MaterFrance Izypower Titan 2400 2,01 kWh (859 €) · Hoymiles MS-A2 2,24 kWh",
        notes="Efface le talon nocturne (~150–300 W) sur prise standard avec Smart Meter (Shelly EM / CT).",
    ),
    BatteryMarketOffer(
        id="bat_5120",
        label="Batterie AC Plug&Play 5,12 kWh (2,5 kW)",
        capacity_kwh=5.12,
        max_power_kw=2.5,
        roundtrip_eff=0.89,
        lifespan_years=12,
        cycle_life=10000,
        deal_price_eur=1089.0,
        market_price_eur=1390.0,
        pro_price_eur=2900.0,
        source_name="Marstek France / Dealabs / Solarchoc",
        source_url="https://marstek.fr/products/marstek-venus-e-3-0-5120wh-2500w",
        reference_products="Marstek Venus E 3.0 5,12 kWh / 2,5 kW AC (950–1 089 € promo, ~1 250–1 390 € avec Smart Meter CT)",
        notes="Meilleur rapport €/kWh Plug&Play AC du marché (~213–271 €/kWh). Compatible toute installation PV existante sans toucher aux micro-onduleurs.",
    ),
    BatteryMarketOffer(
        id="bat_8000",
        label="Batterie AC Plug&Play 8,0 kWh (2,5 kW)",
        capacity_kwh=8.0,
        max_power_kw=2.5,
        roundtrip_eff=0.89,
        lifespan_years=12,
        cycle_life=6000,
        deal_price_eur=1790.0,
        market_price_eur=2050.0,
        pro_price_eur=4400.0,
        source_name="Solarchoc / MaterFrance",
        source_url="https://www.solarchoc.com/27-batteries",
        reference_products="Solarchoc Zendure 3000 Mix AC+ 8 kWh (1 899 €) · MaterFrance Titan 2400 + Link 4000 6,04 kWh (~1 650–1 850 €)",
        notes="Couvre soirée + nuit complète sur une maison bien équipée avec ≥ 3 kWc de panneaux.",
    ),
    BatteryMarketOffer(
        id="bat_10240",
        label="Stockage 10,2 kWh (3,6 kW · 2×AC ou 48V Hybride)",
        capacity_kwh=10.24,
        max_power_kw=3.6,
        roundtrip_eff=0.90,
        lifespan_years=12,
        cycle_life=8000,
        deal_price_eur=2150.0,
        market_price_eur=2650.0,
        pro_price_eur=5600.0,
        source_name="Marstek / Solarchoc / Dealabs",
        source_url="https://www.solarchoc.com/27-batteries",
        reference_products="2× Marstek Venus E 3.0 10,24 kWh (~2 150 €) · Solarchoc Deye SE-F12 12 kWh (1 789 € hors onduleur) / Growatt 10 kWh (2 499 €)",
        notes="Dimensionné pour gros surplus solaire (> 4 kWc) ou arbitrage Tempo jours Rouges.",
    ),
    BatteryMarketOffer(
        id="bat_15000",
        label="Stockage 15,0 kWh (5,0 kW · 48V LFP ou 3×AC)",
        capacity_kwh=15.0,
        max_power_kw=5.0,
        roundtrip_eff=0.90,
        lifespan_years=12,
        cycle_life=6000,
        deal_price_eur=3050.0,
        market_price_eur=3600.0,
        pro_price_eur=7800.0,
        source_name="Solarchoc / Marstek",
        source_url="https://www.solarchoc.com/27-batteries",
        reference_products="Solarchoc Hoymiles LB-15D-G3 15 kWh 48V (2 097 € + onduleur hybride) · 3× Marstek Venus E 15,36 kWh (~3 250 €)",
        notes="Autonomie maximale pour grandes maisons électriques avec ≥ 6 kWc solaires ou gros arbitrage Tempo.",
    ),
]


MARKET_WATCH_LINKS: List[MarketSourceLink] = [
    MarketSourceLink(
        name="Dealabs — Batteries solaires",
        category="Bons plans",
        url="https://www.dealabs.com/search?q=batterie+solaire",
        description="Alertes promos communautaires (Marstek Venus, Zendure SolarFlow, Anker SOLIX, Hoymiles MS-A2, EcoFlow).",
    ),
    MarketSourceLink(
        name="Dealabs — Kits solaires",
        category="Bons plans",
        url="https://www.dealabs.com/search?q=kit+solaire+autoconsommation",
        description="Bons plans panneaux bifaciaux 500 Wc, micro-onduleurs Hoymiles/APSystems et kits Plug & Play.",
    ),
    MarketSourceLink(
        name="Solarchoc — Kits & Batteries",
        category="Distributeur FR",
        url="https://www.solarchoc.com/24-kits-solaires-autoconsommation",
        description="Spécialiste français reconnu : kits DMEGC + Hoymiles, batteries 48V (Hoymiles, Deye, SolaX) et Zendure.",
    ),
    MarketSourceLink(
        name="MaterFrance — Plug & Play & Batteries",
        category="Distributeur FR",
        url="https://www.materfrance.fr/kits-plug-and-play",
        description="Kits Plug & Play bifaciaux 1 à 6 kWc (Isypower) et batteries Titan / Link avec promos fréquentes.",
    ),
    MarketSourceLink(
        name="UpWatt — Kits & Stockage",
        category="Distributeur FR",
        url="https://www.upwatt.com/nos-produits/kits.html",
        description="Distributeur français (Haute-Savoie) : kits Plug & Play 800 Wc à 10 kWc et batteries Plug & Play dès 479 €.",
    ),
]


TIER_DESCRIPTIONS: dict[str, str] = {
    "bons_plans": "Bons plans & promos vérifiées (Dealabs, Cyber Week, ventes flash MaterFrance / UpWatt / Marstek / Zendure) — pose DIY.",
    "marche_fr": "Prix catalogue distributeurs français (Solarchoc, MaterFrance, UpWatt) incluant fixations, câblage et Smart Meter CT — pose DIY.",
    "pose_pro": "Tarif moyen clé en main par installateur RGE en France (main-d'œuvre, démarches Enedis/Consuel, garantie décennale).",
}


def get_market_catalog() -> MarketCatalogResponse:
    return MarketCatalogResponse(
        updated_at="2026-12",
        tier_descriptions=TIER_DESCRIPTIONS,
        solar_offers=SOLAR_MARKET_OFFERS,
        battery_offers=BATTERY_MARKET_OFFERS,
        watch_links=MARKET_WATCH_LINKS,
    )
