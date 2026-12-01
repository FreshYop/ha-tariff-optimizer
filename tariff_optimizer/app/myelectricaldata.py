from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app.models import HourlyRecord
from app.tempo import TempoCalendarService

logger = logging.getLogger(__name__)

# Official Enedis / MyElectricalData API allows max 7 days per load_curve request
MAX_CHUNK_DAYS = 7


class MyElectricalDataClient:
    """
    Native client for MyElectricalData / Linky 30-minute load curve API.

    Features:
      - Automatic 7-day chunking compliant with Enedis API limits.
      - Incremental local JSON cache per PRM so previously fetched dates are never re-downloaded.
      - Optional solar production/injection curve fetch.
      - Fusion with hourly Home Assistant sub-meter records (VE, heating, freezer).
    """

    def __init__(
        self,
        prm: str,
        token: str,
        data_dir: Path,
        base_url: str = "https://www.myelectricaldata.fr",
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.prm = "".join(ch for ch in prm.strip() if ch.isdigit())
        cleaned_token = token.strip()
        # MyElectricalData expects the raw token in Authorization (no "Bearer " prefix)
        if cleaned_token.lower().startswith("bearer "):
            cleaned_token = cleaned_token[7:].strip()
        self.token = cleaned_token
        self.base_url = base_url.rstrip("/")
        self.data_dir = data_dir
        self.transport = transport
        self.cache_path = data_dir / f"med_cache_{self.prm or 'unknown'}.json"

    def _validate(self) -> None:
        if len(self.prm) != 14:
            raise ValueError(
                f"PRM/PDL invalide ('{self.prm}') : un identifiant Linky doit contenir exactement 14 chiffres."
            )
        if not self.token:
            raise ValueError("Token d'authentification MyElectricalData manquant.")

    @staticmethod
    def _extract_error_detail(resp: httpx.Response) -> str:
        try:
            payload = resp.json()
            if isinstance(payload, dict):
                for key in ("description", "detail", "message", "error", "tag"):
                    val = payload.get(key)
                    if val:
                        return str(val)
        except Exception:
            pass
        text = (resp.text or "").strip()
        return text[:180] if text and not text.startswith("<") else ""

    async def test_access(self) -> Dict[str, Any]:
        """
        Tests PRM + token + Enedis consent against MyElectricalData's official /valid_access/<prm>/ endpoint.
        """
        self._validate()
        client_kwargs: Dict[str, Any] = {"timeout": 15.0, "follow_redirects": True}
        if self.transport is not None:
            client_kwargs["transport"] = self.transport

        url = f"{self.base_url}/valid_access/{self.prm}/"
        async with httpx.AsyncClient(**client_kwargs) as client:
            resp = await client.get(url, headers={"Authorization": self.token})

        if resp.status_code == 200:
            detail_msg = "Accès MyElectricalData valide !"
            try:
                data = resp.json()
                if isinstance(data, dict):
                    exp = data.get("consent_expiration_date") or data.get("expiration_date")
                    if exp:
                        detail_msg = f"Accès MyElectricalData valide (consentement jusqu'au {exp})."
            except Exception:
                pass
            return {"valid": True, "status_code": 200, "message": detail_msg}

        api_detail = self._extract_error_detail(resp)
        suffix = f" ({api_detail})" if api_detail else ""
        if resp.status_code in (401, 403):
            return {
                "valid": False,
                "status_code": resp.status_code,
                "message": (
                    f"Accès refusé (HTTP {resp.status_code}){suffix}. "
                    "Un token MyElectricalData expire au bout d'1 an : renouvelez votre consentement Enedis sur https://www.myelectricaldata.fr/ pour générer un nouveau token."
                ),
            }
        if resp.status_code == 429:
            return {
                "valid": False,
                "status_code": 429,
                "message": (
                    f"Quota journalier MyElectricalData atteint (HTTP 429){suffix}. "
                    "Activez le cache passerelle (/cache/, 500 appels/jour) ou réessayez demain."
                ),
            }
        return {
            "valid": False,
            "status_code": resp.status_code,
            "message": f"Réponse inattendue de MyElectricalData (HTTP {resp.status_code}){suffix}.",
        }

    def _load_cache(self) -> Dict[str, Dict[str, Dict[str, float]]]:
        """
        Cache format:
          {
            "consumption": {"YYYY-MM-DD": {"YYYY-MM-DDTHH:MM:SS": watts, ...}},
            "production":  {"YYYY-MM-DD": {"YYYY-MM-DDTHH:MM:SS": watts, ...}}
          }
        """
        if self.cache_path.exists():
            try:
                raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return {
                        "consumption": raw.get("consumption", {}) if isinstance(raw.get("consumption"), dict) else {},
                        "production": raw.get("production", {}) if isinstance(raw.get("production"), dict) else {},
                    }
            except Exception as exc:
                logger.warning("Failed to read MED cache %s: %s", self.cache_path, exc)
        return {"consumption": {}, "production": {}}

    def _save_cache(self, cache: Dict[str, Dict[str, Dict[str, float]]]) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(json.dumps(cache, sort_keys=True), encoding="utf-8")

    def clear_cache(self) -> bool:
        if self.cache_path.exists():
            self.cache_path.unlink()
            return True
        return False

    async def fetch_30min_records(
        self,
        days_history: int,
        tempo_service: TempoCalendarService,
        include_production: bool = True,
        end_date: Optional[date] = None,
        use_gateway_cache: bool = True,
    ) -> Tuple[List[HourlyRecord], Dict[str, int]]:
        """
        Fetches 30-min Linky load curve for the requested window using incremental caching.
        Returns (records, sync_stats).
        """
        self._validate()
        # Linky load curve is normally available up to yesterday
        effective_end = end_date or (date.today() - timedelta(days=1))
        effective_start = effective_end - timedelta(days=max(1, days_history) - 1)

        cache = self._load_cache()
        api_calls = 0
        days_fetched = 0

        missing_cons_dates = self._missing_dates(cache["consumption"], effective_start, effective_end)
        missing_prod_dates = (
            self._missing_dates(cache["production"], effective_start, effective_end)
            if include_production
            else []
        )

        # /cache/ raises MyElectricalData daily quota from 50 to 500 calls/day (essential for 365d sync)
        cache_suffix = "/cache/" if use_gateway_cache else ""

        client_kwargs: Dict[str, Any] = {"timeout": 20.0, "follow_redirects": True}
        if self.transport is not None:
            client_kwargs["transport"] = self.transport

        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                if missing_cons_dates:
                    chunks = _group_dates_into_chunks(missing_cons_dates, MAX_CHUNK_DAYS)
                    for c_start, c_end in chunks:
                        # Enedis end parameter is exclusive -> pass c_end + 1 day
                        api_end = c_end + timedelta(days=1)
                        url = (
                            f"{self.base_url}/consumption_load_curve/{self.prm}"
                            f"/start/{c_start.isoformat()}/end/{api_end.isoformat()}{cache_suffix}"
                        )
                        resp = await client.get(url, headers={"Authorization": self.token})
                        api_calls += 1
                        if resp.status_code in (401, 403):
                            detail = self._extract_error_detail(resp)
                            extra = f" — {detail}" if detail else ""
                            raise ValueError(
                                f"Accès refusé par MyElectricalData (HTTP {resp.status_code}{extra}). "
                                "Votre token a probablement expiré (validité 1 an) ou le consentement Enedis est à renouveler sur https://www.myelectricaldata.fr/."
                            )
                        if resp.status_code == 429:
                            raise ValueError(
                                "Quota journalier MyElectricalData atteint (HTTP 429). "
                                "Les jours déjà récupérés ont été mis en cache localement : réessayez avec le cache passerelle (/cache/, 500 appels/jour) ou demain."
                            )
                        if resp.status_code == 200:
                            parsed = _parse_med_interval_reading(resp.json())
                            self._merge_into_cache(cache["consumption"], parsed, c_start, c_end)
                            days_fetched += (c_end - c_start).days + 1
                        elif resp.status_code != 404:
                            resp.raise_for_status()

                if include_production and missing_prod_dates:
                    chunks = _group_dates_into_chunks(missing_prod_dates, MAX_CHUNK_DAYS)
                    for c_start, c_end in chunks:
                        api_end = c_end + timedelta(days=1)
                        url = (
                            f"{self.base_url}/production_load_curve/{self.prm}"
                            f"/start/{c_start.isoformat()}/end/{api_end.isoformat()}{cache_suffix}"
                        )
                        resp = await client.get(url, headers={"Authorization": self.token})
                        api_calls += 1
                        if resp.status_code == 200:
                            parsed = _parse_med_interval_reading(resp.json())
                            self._merge_into_cache(cache["production"], parsed, c_start, c_end)
                        elif resp.status_code in (400, 403, 404, 429):
                            # Production contract not enabled on this PRM (or quota hit) -> stop querying production
                            logger.info("Production load curve unavailable on MED (HTTP %s); skipping.", resp.status_code)
                            break
        finally:
            if days_fetched > 0 or api_calls > 0:
                self._save_cache(cache)

        # Build sorted 30-min interval map over [effective_start, effective_end]
        cons_by_ts: Dict[datetime, float] = {}
        prod_by_ts: Dict[datetime, float] = {}

        cur = effective_start
        while cur <= effective_end:
            d_iso = cur.isoformat()
            for ts_iso, watts in cache["consumption"].get(d_iso, {}).items():
                dt = _parse_iso_naive(ts_iso)
                if dt is not None:
                    cons_by_ts[dt] = max(0.0, float(watts))
            if include_production:
                for ts_iso, watts in cache["production"].get(d_iso, {}).items():
                    dt = _parse_iso_naive(ts_iso)
                    if dt is not None:
                        prod_by_ts[dt] = max(0.0, float(watts))
            cur += timedelta(days=1)

        all_ts = sorted(set(cons_by_ts.keys()) | set(prod_by_ts.keys()))
        if not all_ts:
            raise ValueError(
                "Aucune donnée 30 min retournée par MyElectricalData sur cette période. "
                "Vérifiez que la collecte horaire/demi-horaire est activée sur votre compte Enedis."
            )

        tempo_cal = await tempo_service.get_calendar([dt.date() for dt in all_ts], allow_remote=True)

        records: List[HourlyRecord] = []
        for dt in all_ts:
            w_imp = cons_by_ts.get(dt, 0.0)
            w_exp = prod_by_ts.get(dt, 0.0)
            # 30-min average power in W -> energy kWh = (W / 1000) * 0.5h
            records.append(
                HourlyRecord(
                    timestamp=dt,
                    grid_import_kwh=round((w_imp / 1000.0) * 0.5, 4),
                    grid_export_kwh=round((w_exp / 1000.0) * 0.5, 4),
                    peak_power_kw=round(w_imp / 1000.0, 3),
                    tempo_color=tempo_cal.get(dt.date().isoformat(), "BLUE"),
                    step_minutes=30,
                )
            )

        stats = {
            "intervals_loaded": len(records),
            "api_calls": api_calls,
            "days_fetched": days_fetched,
            "days_cached": max(0, (effective_end - effective_start).days + 1 - days_fetched),
        }
        return records, stats

    @staticmethod
    def _missing_dates(
        bucket_by_day: Dict[str, Dict[str, float]],
        start: date,
        end: date,
    ) -> List[date]:
        missing: List[date] = []
        cur = start
        while cur <= end:
            if cur.isoformat() not in bucket_by_day:
                missing.append(cur)
            cur += timedelta(days=1)
        return missing

    @staticmethod
    def _merge_into_cache(
        bucket_by_day: Dict[str, Dict[str, float]],
        readings: List[Tuple[datetime, float]],
        c_start: date,
        c_end: date,
    ) -> None:
        # Mark queried days in cache (even if empty) to prevent re-querying historical gaps
        cur = c_start
        while cur <= c_end:
            bucket_by_day.setdefault(cur.isoformat(), {})
            cur += timedelta(days=1)
        for dt, watts in readings:
            d_iso = dt.date().isoformat()
            bucket_by_day.setdefault(d_iso, {})[dt.isoformat(timespec="seconds")] = watts


def merge_enedis_with_ha_submeters(
    med_records: List[HourlyRecord],
    ha_hourly_records: List[HourlyRecord],
) -> List[HourlyRecord]:
    """
    Merges 30-min Linky grid import/export records with hourly Home Assistant sub-meters
    (ev, heating, freezer). Each hourly sub-meter reading is split across the matching
    30-min slots of that hour (or kept intact if a single slot exists in that hour).
    """
    ha_by_hour: Dict[datetime, HourlyRecord] = {
        r.timestamp.replace(minute=0, second=0, microsecond=0): r for r in ha_hourly_records
    }
    slots_per_hour: Dict[datetime, int] = {}
    for rec in med_records:
        hr_key = rec.timestamp.replace(minute=0, second=0, microsecond=0)
        slots_per_hour[hr_key] = slots_per_hour.get(hr_key, 0) + 1

    merged: List[HourlyRecord] = []
    for rec in med_records:
        hr_key = rec.timestamp.replace(minute=0, second=0, microsecond=0)
        ha_rec = ha_by_hour.get(hr_key)
        if ha_rec is None:
            merged.append(rec)
            continue

        divisor = float(max(1, slots_per_hour.get(hr_key, 2)))
        merged.append(
            rec.model_copy(
                update={
                    "solar_production_kwh": round(ha_rec.solar_production_kwh / divisor, 4),
                    "ev_kwh": round(ha_rec.ev_kwh / divisor, 4),
                    "heating_kwh": round(ha_rec.heating_kwh / divisor, 4),
                    "freezer_kwh": round(ha_rec.freezer_kwh / divisor, 4),
                    "peak_power_kw": (
                        max(rec.peak_power_kw or 0.0, ha_rec.peak_power_kw or 0.0)
                        if ha_rec.peak_power_kw is not None
                        else rec.peak_power_kw
                    ),
                }
            )
        )
    return merged


def _group_dates_into_chunks(dates: List[date], max_days: int) -> List[Tuple[date, date]]:
    if not dates:
        return []
    ordered = sorted(set(dates))
    chunks: List[Tuple[date, date]] = []
    chunk_start = ordered[0]
    chunk_end = ordered[0]

    for d in ordered[1:]:
        contiguous = (d - chunk_end).days <= 1
        within_limit = (d - chunk_start).days < max_days
        if contiguous and within_limit:
            chunk_end = d
        else:
            chunks.append((chunk_start, chunk_end))
            chunk_start = d
            chunk_end = d
    chunks.append((chunk_start, chunk_end))
    return chunks


def _parse_med_interval_reading(payload: Any) -> List[Tuple[datetime, float]]:
    """
    Parses MyElectricalData / Enedis meter_reading.interval_reading JSON structure:
      {"meter_reading": {"interval_reading": [{"value": "1240", "date": "2026-01-10 00:30:00", ...}]}}
    """
    if not isinstance(payload, dict):
        return []
    mr = payload.get("meter_reading", payload)
    if not isinstance(mr, dict):
        return []
    readings = mr.get("interval_reading", [])
    if not isinstance(readings, list):
        return []

    out: List[Tuple[datetime, float]] = []
    for item in readings:
        if not isinstance(item, dict):
            continue
        raw_date = item.get("date")
        raw_val = item.get("value")
        if raw_date is None or raw_val is None:
            continue
        dt = _parse_iso_naive(str(raw_date))
        if dt is None:
            continue
        try:
            watts = float(str(raw_val).replace(",", "."))
        except ValueError:
            continue
        out.append((dt, max(0.0, watts)))
    return out


def _parse_iso_naive(raw: str) -> Optional[datetime]:
    cleaned = raw.strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(cleaned).replace(tzinfo=None)
    except ValueError:
        return None
