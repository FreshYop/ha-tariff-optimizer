from __future__ import annotations

import csv
import io
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
import websockets

from app.models import HAConfig, HourlyRecord, SimulationResponse
from app.tempo import TempoCalendarService

logger = logging.getLogger(__name__)


def is_running_in_ha_addon() -> bool:
    return bool(os.environ.get("SUPERVISOR_TOKEN"))


def get_effective_ha_credentials(config: HAConfig) -> Tuple[str, str]:
    supervisor_token = os.environ.get("SUPERVISOR_TOKEN", "")
    if supervisor_token and not config.ha_url:
        return "http://supervisor/core", supervisor_token
    url = config.ha_url.rstrip("/")
    token = config.ha_token or supervisor_token
    return url, token


def load_ha_config(data_dir: Path) -> HAConfig:
    """Loads config from HA add-on /data/options.json or standalone /data/config.json."""
    config_file = data_dir / "config.json"
    addon_options = Path("/data/options.json")

    base_data: Dict[str, Any] = {}
    if addon_options.exists():
        try:
            base_data.update(json.loads(addon_options.read_text(encoding="utf-8")))
        except Exception as exc:
            logger.warning("Failed to read /data/options.json: %s", exc)

    if config_file.exists():
        try:
            base_data.update(json.loads(config_file.read_text(encoding="utf-8")))
        except Exception as exc:
            logger.warning("Failed to read %s: %s", config_file, exc)

    # Filter unknown keys gracefully
    valid_fields = set(HAConfig.model_fields.keys())
    filtered = {k: v for k, v in base_data.items() if k in valid_fields and v is not None}
    return HAConfig(**filtered)


def save_ha_config(data_dir: Path, config: HAConfig) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    config_file = data_dir / "config.json"
    config_file.write_text(config.model_dump_json(indent=2), encoding="utf-8")


ENERGY_UNITS = {"kWh", "Wh", "MWh"}
POWER_UNITS = {"W", "kW", "VA", "kVA"}
ENERGY_LTS_STATE_CLASSES = {"total_increasing", "total"}
POWER_LTS_STATE_CLASSES = {"measurement"}


def classify_compatible_entities(
    states: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Filters Home Assistant states down to strictly compatible energy and power sensors:
      - Only `sensor.*` entities (excludes helpers/binary_sensors/automations and our own sensors).
      - Energy: device_class == 'energy' or unit in {kWh, Wh, MWh}; flags LTS compatibility
        (state_class in {'total_increasing', 'total'}).
      - Power: device_class in {'power', 'apparent_power'} or unit in {W, kW, VA, kVA};
        flags LTS compatibility (state_class == 'measurement').
    Sorted with LTS-compatible sensors first, then alphabetically by friendly name.
    """
    energy_entities: List[Dict[str, Any]] = []
    power_entities: List[Dict[str, Any]] = []

    for st in states:
        eid = str(st.get("entity_id") or "")
        if not eid.startswith("sensor.") or eid.startswith("sensor.tariff_optimizer_"):
            continue
        attrs = st.get("attributes") or {}
        dc = attrs.get("device_class") or ""
        unit = str(attrs.get("unit_of_measurement") or "")
        state_class = str(attrs.get("state_class") or "")
        friendly = str(attrs.get("friendly_name") or eid)
        raw_state = str(st.get("state") or "")

        is_energy = dc == "energy" or unit in ENERGY_UNITS
        is_power = (not is_energy) and (dc in ("power", "apparent_power") or unit in POWER_UNITS)

        if is_energy:
            energy_entities.append(
                {
                    "entity_id": eid,
                    "name": friendly,
                    "unit": unit,
                    "state": raw_state,
                    "state_class": state_class,
                    "device_class": dc,
                    "lts_compatible": state_class in ENERGY_LTS_STATE_CLASSES,
                }
            )
        elif is_power:
            power_entities.append(
                {
                    "entity_id": eid,
                    "name": friendly,
                    "unit": unit,
                    "state": raw_state,
                    "state_class": state_class,
                    "device_class": dc,
                    "lts_compatible": state_class in POWER_LTS_STATE_CLASSES,
                }
            )

    sort_key = lambda x: (not x["lts_compatible"], x["name"].lower(), x["entity_id"])
    energy_entities.sort(key=sort_key)
    power_entities.sort(key=sort_key)
    return energy_entities, power_entities


class HomeAssistantClient:
    """Connects to Home Assistant REST & WebSocket APIs for Long-Term Statistics and sensor publishing."""

    def __init__(self, config: HAConfig) -> None:
        self.config = config
        self.base_url, self.token = get_effective_ha_credentials(config)

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.token)

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }

    def _ws_url(self) -> str:
        if self.base_url.startswith("https://"):
            return "wss://" + self.base_url[len("https://") :] + "/api/websocket"
        if self.base_url.startswith("http://"):
            return "ws://" + self.base_url[len("http://") :] + "/api/websocket"
        return self.base_url + "/api/websocket"

    async def test_connection(self) -> Dict[str, Any]:
        if not self.configured:
            return {
                "connected": False,
                "message": "URL ou jeton d'accès Home Assistant manquant.",
                "energy_entities": [],
                "power_entities": [],
            }
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.get(f"{self.base_url}/api/", headers=self._headers())
                resp.raise_for_status()
                states_resp = await client.get(f"{self.base_url}/api/states", headers=self._headers())
                states_resp.raise_for_status()
                states = states_resp.json()

            energy_entities, power_entities = classify_compatible_entities(states)
            lts_energy_count = sum(1 for e in energy_entities if e["lts_compatible"])
            lts_power_count = sum(1 for e in power_entities if e["lts_compatible"])
            return {
                "connected": True,
                "message": (
                    f"Connecté à Home Assistant : {lts_energy_count} capteurs énergie LTS "
                    f"({len(energy_entities)} au total) et {lts_power_count} capteurs puissance."
                ),
                "energy_entities": energy_entities,
                "power_entities": power_entities,
            }
        except Exception as exc:
            return {
                "connected": False,
                "message": f"Erreur de connexion Home Assistant : {exc}",
                "energy_entities": [],
                "power_entities": [],
            }

    async def fetch_hourly_statistics(
        self, tempo_service: TempoCalendarService
    ) -> List[HourlyRecord]:
        if not self.configured:
            raise ValueError("Home Assistant n'est pas configuré (URL/Token manquant).")

        entity_map: Dict[str, str] = {}
        if self.config.grid_import_entity:
            entity_map["grid_import"] = self.config.grid_import_entity.strip()
        if self.config.grid_export_entity:
            entity_map["grid_export"] = self.config.grid_export_entity.strip()
        if self.config.solar_production_entity:
            entity_map["solar_production"] = self.config.solar_production_entity.strip()
        if self.config.ev_entity:
            entity_map["ev"] = self.config.ev_entity.strip()
        if self.config.heating_entity:
            entity_map["heating"] = self.config.heating_entity.strip()
        if self.config.freezer_entity:
            entity_map["freezer"] = self.config.freezer_entity.strip()
        if self.config.power_peak_entity:
            entity_map["power_peak"] = self.config.power_peak_entity.strip()

        if "grid_import" not in entity_map:
            raise ValueError("L'entité de soutirage global (grid_import_entity) est obligatoire.")

        # Fetch unit metadata via REST to handle Wh -> kWh and W -> kW seamlessly
        units: Dict[str, str] = {}
        async with httpx.AsyncClient(timeout=8.0) as client:
            for eid in set(entity_map.values()):
                try:
                    r = await client.get(f"{self.base_url}/api/states/{eid}", headers=self._headers())
                    if r.status_code == 200:
                        units[eid] = r.json().get("attributes", {}).get("unit_of_measurement", "")
                except Exception:
                    pass

        end_time = datetime.now(timezone.utc)
        start_time = end_time - timedelta(days=self.config.days_history)
        stat_ids = list(set(entity_map.values()))

        ws_url = self._ws_url()
        # Note: Supervisor WS endpoint is ws://supervisor/core/websocket
        if self.base_url == "http://supervisor/core":
            ws_url = "ws://supervisor/core/websocket"

        async with websockets.connect(ws_url, max_size=64 * 1024 * 1024) as ws:
            hello = json.loads(await ws.recv())
            if hello.get("type") == "auth_required":
                await ws.send(json.dumps({"type": "auth", "access_token": self.token}))
                auth_res = json.loads(await ws.recv())
                if auth_res.get("type") != "auth_ok":
                    raise RuntimeError(f"Échec authentification WebSocket HA : {auth_res}")

            req = {
                "id": 1,
                "type": "recorder/statistics_during_period",
                "start_time": start_time.isoformat(),
                "end_time": end_time.isoformat(),
                "statistic_ids": stat_ids,
                "period": "hour",
                "types": ["change", "max", "mean"],
            }
            await ws.send(json.dumps(req))
            raw_res = json.loads(await ws.recv())
            if not raw_res.get("success"):
                raise RuntimeError(f"Erreur HA statistics_during_period : {raw_res.get('error')}")
            stats_by_entity: Dict[str, List[Dict[str, Any]]] = raw_res.get("result") or {}

        # Merge hourly buckets keyed by naive local hour
        buckets: Dict[datetime, Dict[str, float]] = {}
        for role, eid in entity_map.items():
            unit = units.get(eid, "")
            is_wh = unit == "Wh"
            is_mwh = unit == "MWh"
            is_w = unit in ("W", "VA")
            for pt in stats_by_entity.get(eid, []):
                start_val = pt.get("start")
                if start_val is None:
                    continue
                if isinstance(start_val, (int, float)):
                    # HA returns milliseconds since epoch in newer versions, seconds in older ones
                    ts_sec = start_val / 1000.0 if start_val > 1e11 else float(start_val)
                    dt = datetime.fromtimestamp(ts_sec).replace(minute=0, second=0, microsecond=0)
                else:
                    dt = datetime.fromisoformat(str(start_val).replace("Z", "+00:00")).astimezone().replace(
                        tzinfo=None, minute=0, second=0, microsecond=0
                    )

                bucket = buckets.setdefault(dt, {})
                if role == "power_peak":
                    val = pt.get("max") if pt.get("max") is not None else pt.get("mean")
                    if val is not None:
                        kw = float(val) / 1000.0 if is_w else float(val)
                        bucket["peak_power_kw"] = max(0.0, kw)
                else:
                    val = pt.get("change")
                    if val is not None:
                        raw_f = float(val)
                        kwh = raw_f / 1000.0 if is_wh else (raw_f * 1000.0 if is_mwh else raw_f)
                        bucket[role] = max(0.0, kwh)

        if not buckets:
            raise ValueError(
                "Aucune statistique horaire trouvée dans Home Assistant pour ces entités. "
                "Vérifiez que l'entité a bien un state_class 'total_increasing' ou 'measurement'."
            )

        sorted_hours = sorted(buckets.keys())
        tempo_cal = await tempo_service.get_calendar([dt.date() for dt in sorted_hours], allow_remote=True)

        records: List[HourlyRecord] = []
        for dt in sorted_hours:
            b = buckets[dt]
            records.append(
                HourlyRecord(
                    timestamp=dt,
                    grid_import_kwh=round(b.get("grid_import", 0.0), 4),
                    grid_export_kwh=round(b.get("grid_export", 0.0), 4),
                    solar_production_kwh=round(b.get("solar_production", 0.0), 4),
                    ev_kwh=round(b.get("ev", 0.0), 4),
                    heating_kwh=round(b.get("heating", 0.0), 4),
                    freezer_kwh=round(b.get("freezer", 0.0), 4),
                    peak_power_kw=round(b["peak_power_kw"], 3) if "peak_power_kw" in b else None,
                    tempo_color=tempo_cal.get(dt.date().isoformat(), "BLUE"),
                )
            )
        return records

    async def publish_summary_sensors(self, sim: SimulationResponse) -> Dict[str, Any]:
        """Publishes key optimization KPIs back to Home Assistant as native sensor entities."""
        if not self.configured:
            raise ValueError("Home Assistant n'est pas configuré.")

        best = next(t for t in sim.tariffs if t.tariff_id == sim.best_tariff_id)
        current = next(
            (t for t in sim.tariffs if t.tariff_id == sim.current_tariff_id),
            best,
        )
        optimal_kva = min(
            (k for k in sim.kva_analysis if k.hours_exceeded <= 15),
            key=lambda k: k.kva,
            default=sim.kva_analysis[-1],
        )

        payloads = [
            (
                "sensor.tariff_optimizer_best_offer",
                {
                    "state": best.name,
                    "attributes": {
                        "friendly_name": "Tariff Optimizer — Meilleure offre",
                        "icon": "mdi:trophy-outline",
                        "tariff_id": best.tariff_id,
                        "provider": best.provider,
                        "net_total_eur": best.net_total_eur,
                        "annual_savings_eur": sim.annual_savings_eur,
                        "current_offer": current.name,
                        "current_total_eur": current.net_total_eur,
                        "period_days": sim.dataset.days_count,
                    },
                },
            ),
            (
                "sensor.tariff_optimizer_annual_savings",
                {
                    "state": round(sim.annual_savings_eur, 2),
                    "attributes": {
                        "friendly_name": "Tariff Optimizer — Économie annuelle potentielle",
                        "unit_of_measurement": "€",
                        "device_class": "monetary",
                        "icon": "mdi:piggy-bank-outline",
                        "best_offer": best.name,
                        "current_offer": current.name,
                    },
                },
            ),
            (
                "sensor.tariff_optimizer_optimal_kva",
                {
                    "state": optimal_kva.kva,
                    "attributes": {
                        "friendly_name": "Tariff Optimizer — Puissance kVA recommandée",
                        "unit_of_measurement": "kVA",
                        "icon": "mdi:gauge",
                        "hours_exceeded": optimal_kva.hours_exceeded,
                        "recommendation": optimal_kva.recommendation,
                    },
                },
            ),
        ]

        if sim.anomaly_analysis is not None:
            anom = sim.anomaly_analysis
            latest = anom.appliance_anomalies[0].message if anom.appliance_anomalies else None
            payloads.extend(
                [
                    (
                        "binary_sensor.tariff_optimizer_consumption_anomaly",
                        {
                            "state": "on" if anom.has_active_alert else "off",
                            "attributes": {
                                "friendly_name": "Tariff Optimizer — Anomalie de consommation",
                                "device_class": "problem",
                                "icon": "mdi:alert-circle-outline" if anom.has_active_alert else "mdi:check-circle-outline",
                                "baseload_watts": anom.current_baseload_watts,
                                "reference_baseload_watts": anom.reference_baseload_watts,
                                "baseload_drift_pct": anom.baseload_drift_pct,
                                "baseload_drift_detected": anom.baseload_drift_detected,
                                "extra_drift_cost_eur_per_year": anom.extra_drift_cost_eur_per_year,
                                "recent_anomalies_count": anom.recent_anomalies_count,
                                "total_anomalies_count": anom.total_anomalies_count,
                                "latest_anomaly": latest,
                            },
                        },
                    ),
                    (
                        "sensor.tariff_optimizer_night_baseload",
                        {
                            "state": anom.current_baseload_watts,
                            "attributes": {
                                "friendly_name": "Tariff Optimizer — Talon nocturne (P10)",
                                "unit_of_measurement": "W",
                                "device_class": "power",
                                "icon": "mdi:weather-night",
                                "reference_watts": anom.reference_baseload_watts,
                                "drift_pct": anom.baseload_drift_pct,
                                "estimated_annual_cost_eur": anom.estimated_annual_baseload_cost_eur,
                            },
                        },
                    ),
                ]
            )

        published = []
        async with httpx.AsyncClient(timeout=8.0) as client:
            for eid, body in payloads:
                resp = await client.post(
                    f"{self.base_url}/api/states/{eid}",
                    headers=self._headers(),
                    json=body,
                )
                resp.raise_for_status()
                published.append(eid)

        return {"published": published, "count": len(published)}


async def parse_enedis_csv(
    csv_text: str, tempo_service: TempoCalendarService
) -> List[HourlyRecord]:
    """
    Parses an Enedis Linky CSV export (30-min load curve or hourly kWh) into HourlyRecords.
    Supports French semicolon-separated files (Horodate;Valeur) and comma-separated variants.
    """
    lines = [ln for ln in csv_text.splitlines() if ln.strip()]
    if not lines:
        raise ValueError("Fichier CSV vide.")

    # Locate the header line (Enedis files often include metadata lines before the table)
    header_idx = 0
    delimiter = ";"
    for idx, ln in enumerate(lines[:25]):
        low = ln.lower()
        if ("horodate" in low or "date" in low) and (";" in ln or "," in ln):
            header_idx = idx
            delimiter = ";" if ln.count(";") >= ln.count(",") else ","
            break

    reader = csv.DictReader(io.StringIO("\n".join(lines[header_idx:])), delimiter=delimiter)
    if not reader.fieldnames:
        raise ValueError("Impossible de lire les colonnes du CSV Enedis.")

    field_map = {f.strip().lower(): f for f in reader.fieldnames if f}
    date_col = next(
        (field_map[k] for k in field_map if "horodate" in k or "date" in k or "timestamp" in k),
        None,
    )
    val_col = next(
        (
            field_map[k]
            for k in field_map
            if any(tok in k for tok in ("valeur", "value", "conso", "import", "kwh", "puissance"))
        ),
        None,
    )
    export_col = next(
        (field_map[k] for k in field_map if any(tok in k for tok in ("inject", "export", "surplus"))),
        None,
    )

    if not date_col or not val_col:
        raise ValueError(
            f"Colonnes date/valeur non détectées. Colonnes trouvées : {list(reader.fieldnames)}"
        )

    is_watts = "w" in val_col.lower() and "kwh" not in val_col.lower()

    parsed_rows: List[Tuple[datetime, float, float]] = []
    has_half_hours = False

    for row in reader:
        raw_dt = (row.get(date_col) or "").strip()
        raw_val = (row.get(val_col) or "").strip().replace(",", ".")
        if not raw_dt or not raw_val:
            continue
        try:
            val = float(raw_val)
        except ValueError:
            continue

        dt = _parse_flexible_datetime(raw_dt)
        if dt is None:
            continue

        if dt.minute == 30:
            has_half_hours = True

        exp_raw = 0.0
        if export_col and row.get(export_col):
            try:
                exp_raw = max(0.0, float(row[export_col].strip().replace(",", ".")))
            except ValueError:
                exp_raw = 0.0

        parsed_rows.append((dt, max(0.0, val), exp_raw))

    if not parsed_rows:
        raise ValueError("Aucune donnée valide extraite du fichier CSV.")

    step_minutes = 30 if has_half_hours else 60
    dt_hours = step_minutes / 60.0

    slot_import: Dict[datetime, float] = {}
    slot_export: Dict[datetime, float] = {}
    slot_peak_kw: Dict[datetime, float] = {}

    for dt, val, exp_raw in parsed_rows:
        bucket_min = 30 if (has_half_hours and dt.minute >= 30) else 0
        slot_dt = dt.replace(minute=bucket_min, second=0, microsecond=0)

        if is_watts or val > 50.0:
            kw = val / 1000.0
            kwh = kw * dt_hours
        else:
            kwh = val
            kw = val / dt_hours

        slot_import[slot_dt] = slot_import.get(slot_dt, 0.0) + kwh
        slot_peak_kw[slot_dt] = max(slot_peak_kw.get(slot_dt, 0.0), kw)

        if exp_raw > 0.0:
            exp_kwh = (exp_raw / 1000.0) * dt_hours if (is_watts or exp_raw > 50.0) else exp_raw
            slot_export[slot_dt] = slot_export.get(slot_dt, 0.0) + exp_kwh

    sorted_slots = sorted(slot_import.keys())
    tempo_cal = await tempo_service.get_calendar([dt.date() for dt in sorted_slots], allow_remote=True)

    records: List[HourlyRecord] = []
    for dt in sorted_slots:
        kwh = slot_import[dt]
        records.append(
            HourlyRecord(
                timestamp=dt,
                grid_import_kwh=round(max(0.0, kwh), 4),
                grid_export_kwh=round(slot_export.get(dt, 0.0), 4),
                peak_power_kw=round(slot_peak_kw.get(dt, kwh / dt_hours), 3),
                tempo_color=tempo_cal.get(dt.date().isoformat(), "BLUE"),
                step_minutes=step_minutes,
            )
        )
    return records


def _parse_flexible_datetime(raw: str) -> Optional[datetime]:
    cleaned = raw.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(cleaned)
        return dt.replace(tzinfo=None)
    except ValueError:
        pass
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
    return None
