from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path
from typing import List, Optional

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.advisor import run_smart_advisor
from app.demo_data import generate_realistic_demo_dataset
from app.ha_client import (
    HomeAssistantClient,
    is_running_in_ha_addon,
    load_ha_config,
    parse_enedis_csv,
    save_ha_config,
)
from app.market_catalog import MarketCatalogResponse, get_market_catalog
from app.models import (
    AdvisorRequest,
    AdvisorResponse,
    HAConfig,
    HourlyRecord,
    SimulationResponse,
    WhatIfParams,
)
from app.myelectricaldata import MyElectricalDataClient, merge_enedis_with_ha_submeters
from app.simulator import run_simulation
from app.tariffs import load_tariffs, reset_custom_tariffs, save_custom_tariffs
from app.tempo import TempoCalendarService

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger(__name__)

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
DATA_DIR = Path(os.environ.get("DATA_DIR", str(APP_DIR.parent / ".data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)


def _asset_hash(filename: str) -> str:
    path = STATIC_DIR / filename
    if not path.exists():
        return "0"
    return hashlib.sha256(path.read_bytes()).hexdigest()[:10]


class AppState:
    def __init__(self) -> None:
        self.config: HAConfig = load_ha_config(DATA_DIR)
        self.tempo_service = TempoCalendarService(DATA_DIR)
        self.tariffs, self.tariffs_yaml = load_tariffs(DATA_DIR)
        self.records: List[HourlyRecord] = generate_realistic_demo_dataset(days=365)
        self.source_name: str = "Jeu de données réaliste (Démo 6 kWc + VE + Chauffage)"
        self.last_simulation: Optional[SimulationResponse] = None


state = AppState()

app = FastAPI(
    title="Home Assistant Tariff Optimizer",
    version="1.4.1",
    description="Comparateur rétrospectif d'abonnements électriques & simulateur What-If pour Home Assistant.",
)


@app.middleware("http")
async def static_cache_control(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        if "v" in request.query_params:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class TariffsUpdateRequest(BaseModel):
    yaml_text: str


@app.get("/", include_in_schema=False)
async def index() -> HTMLResponse:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    css_v = _asset_hash("styles.css")
    js_v = _asset_hash("app.js")
    html = html.replace("./static/styles.css", f"./static/styles.css?v={css_v}")
    html = html.replace("./static/app.js", f"./static/app.js?v={js_v}")
    return HTMLResponse(
        content=html,
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


@app.get("/api/status")
async def get_status():
    return {
        "in_ha_addon": is_running_in_ha_addon(),
        "source_name": state.source_name,
        "hours_loaded": len(state.records),
        "tariffs_count": len(state.tariffs),
        "config": state.config.model_dump(exclude={"ha_token"}),
        "has_token": bool(state.config.ha_token or os.environ.get("SUPERVISOR_TOKEN")),
    }


@app.post("/api/simulate", response_model=SimulationResponse)
async def simulate(params: WhatIfParams) -> SimulationResponse:
    try:
        res = run_simulation(
            records=state.records,
            tariffs=state.tariffs,
            params=params,
            source_name=state.source_name,
        )
        state.last_simulation = res
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/market-catalog", response_model=MarketCatalogResponse)
async def market_catalog() -> MarketCatalogResponse:
    return get_market_catalog()


@app.post("/api/advisor", response_model=AdvisorResponse)
async def smart_advisor(req: AdvisorRequest) -> AdvisorResponse:
    try:
        return run_smart_advisor(
            records=state.records,
            tariffs=state.tariffs,
            req=req,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/tariffs")
async def get_tariffs():
    return {
        "yaml_text": state.tariffs_yaml,
        "tariffs": [t.model_dump() for t in state.tariffs],
    }


@app.put("/api/tariffs")
async def update_tariffs(req: TariffsUpdateRequest):
    try:
        tariffs = save_custom_tariffs(DATA_DIR, req.yaml_text)
        state.tariffs = tariffs
        state.tariffs_yaml = req.yaml_text
        return {"status": "ok", "count": len(tariffs), "tariffs": [t.model_dump() for t in tariffs]}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"YAML invalide : {exc}") from exc


@app.post("/api/tariffs/reset")
async def reset_tariffs():
    tariffs, yaml_text = reset_custom_tariffs(DATA_DIR)
    state.tariffs = tariffs
    state.tariffs_yaml = yaml_text
    return {"status": "ok", "yaml_text": yaml_text, "count": len(tariffs)}


@app.get("/api/config")
async def get_config():
    data = state.config.model_dump()
    if data.get("ha_token"):
        data["ha_token"] = "••••••••"
    if data.get("med_token"):
        data["med_token"] = "••••••••"
    return data


@app.put("/api/config")
async def update_config(new_cfg: HAConfig):
    # Preserve existing tokens if user sent masked placeholders
    if new_cfg.ha_token == "••••••••":
        new_cfg.ha_token = state.config.ha_token
    if new_cfg.med_token == "••••••••":
        new_cfg.med_token = state.config.med_token
    state.config = new_cfg
    save_ha_config(DATA_DIR, new_cfg)
    return {"status": "ok"}


@app.get("/api/ha/entities")
async def list_ha_entities():
    client = HomeAssistantClient(state.config)
    return await client.test_connection()


@app.post("/api/ha/test")
async def test_ha_connection(cfg: Optional[HAConfig] = None):
    effective = cfg or state.config
    if effective.ha_token == "••••••••":
        effective.ha_token = state.config.ha_token
    client = HomeAssistantClient(effective)
    return await client.test_connection()


@app.post("/api/ha/sync")
async def sync_from_ha(cfg: Optional[HAConfig] = None):
    effective = cfg or state.config
    if effective.ha_token == "••••••••":
        effective.ha_token = state.config.ha_token
    client = HomeAssistantClient(effective)
    try:
        records = await client.fetch_hourly_statistics(state.tempo_service)
        state.records = records
        state.source_name = f"Home Assistant ({effective.grid_import_entity})"
        return {
            "status": "ok",
            "hours_loaded": len(records),
            "source_name": state.source_name,
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/med/test")
async def test_myelectricaldata_access(cfg: Optional[HAConfig] = None):
    effective = cfg or state.config
    if effective.med_token == "••••••••":
        effective.med_token = state.config.med_token
    med_client = MyElectricalDataClient(
        prm=effective.med_prm,
        token=effective.med_token,
        data_dir=DATA_DIR,
        base_url=effective.med_base_url or "https://www.myelectricaldata.fr",
    )
    try:
        return await med_client.test_access()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/med/sync")
async def sync_from_myelectricaldata(cfg: Optional[HAConfig] = None):
    effective = cfg or state.config
    if effective.ha_token == "••••••••":
        effective.ha_token = state.config.ha_token
    if effective.med_token == "••••••••":
        effective.med_token = state.config.med_token

    med_client = MyElectricalDataClient(
        prm=effective.med_prm,
        token=effective.med_token,
        data_dir=DATA_DIR,
        base_url=effective.med_base_url or "https://www.myelectricaldata.fr",
    )
    try:
        records, sync_stats = await med_client.fetch_30min_records(
            days_history=effective.days_history,
            tempo_service=state.tempo_service,
            include_production=effective.med_include_production,
            use_gateway_cache=effective.med_use_gateway_cache,
        )
        merged_ha = False
        if effective.med_merge_ha_submeters:
            ha_client = HomeAssistantClient(effective)
            if ha_client.configured:
                try:
                    ha_records = await ha_client.fetch_hourly_statistics(state.tempo_service)
                    records = merge_enedis_with_ha_submeters(records, ha_records)
                    merged_ha = True
                except Exception as exc:
                    logger.warning("HA sub-meter merge skipped during MED sync: %s", exc)

        state.records = records
        suffix = " + sous-compteurs HA" if merged_ha else ""
        state.source_name = f"Linky / MyElectricalData 30 min ({med_client.prm[-4:]}){suffix}"
        return {
            "status": "ok",
            "source_name": state.source_name,
            "merged_ha_submeters": merged_ha,
            **sync_stats,
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/med/cache")
async def clear_med_cache():
    med_client = MyElectricalDataClient(
        prm=state.config.med_prm,
        token=state.config.med_token,
        data_dir=DATA_DIR,
    )
    cleared = med_client.clear_cache()
    return {"status": "ok", "cleared": cleared}


@app.post("/api/ha/publish-sensors")
async def publish_sensors():
    if not state.last_simulation:
        state.last_simulation = run_simulation(
            state.records,
            state.tariffs,
            WhatIfParams(
                subscribed_kva=state.config.subscribed_kva,
                current_tariff_id=state.config.current_tariff_id,
                solar_export_price_eur=state.config.solar_export_price_eur,
            ),
            source_name=state.source_name,
        )
    client = HomeAssistantClient(state.config)
    try:
        return await client.publish_summary_sensors(state.last_simulation)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/data/demo")
async def load_demo_data():
    state.records = generate_realistic_demo_dataset(days=365)
    state.source_name = "Jeu de données réaliste (Démo 6 kWc + VE + Chauffage)"
    return {"status": "ok", "hours_loaded": len(state.records), "source_name": state.source_name}


@app.post("/api/data/import-enedis")
async def import_enedis_csv(file: UploadFile = File(...)):
    try:
        raw_bytes = await file.read()
        try:
            text = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw_bytes.decode("latin-1")
        records = await parse_enedis_csv(text, state.tempo_service)
        state.records = records
        step = records[0].step_minutes if records else 60
        state.source_name = f"Import CSV Enedis {step} min ({file.filename or 'export.csv'})"
        return {
            "status": "ok",
            "hours_loaded": len(records),
            "step_minutes": step,
            "source_name": state.source_name,
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Erreur import CSV : {exc}") from exc


@app.exception_handler(Exception)
async def unhandled_exception_handler(_, exc: Exception):
    logger.exception("Unhandled error: %s", exc)
    return JSONResponse(status_code=500, content={"detail": str(exc)})
