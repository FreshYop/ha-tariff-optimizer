from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, Iterable
import httpx

from app.models import TempoColor

logger = logging.getLogger(__name__)

# Official public community API for French EDF Tempo historical calendar
TEMPO_API_BASE = "https://www.api-couleur-tempo.fr/api/jourTempo"
CODE_TO_COLOR: Dict[int, TempoColor] = {
    1: "BLUE",
    2: "WHITE",
    3: "RED",
}


def tempo_season_for_date(d: date) -> str:
    """EDF Tempo season runs from Sept 1st to Aug 31st (e.g. '2025-2026')."""
    if d.month >= 9:
        return f"{d.year}-{d.year + 1}"
    return f"{d.year - 1}-{d.year}"


def build_realistic_tempo_fallback(start_date: date, end_date: date) -> Dict[str, TempoColor]:
    """
    Deterministic, realistic French Tempo calendar fallback when offline.
    Follows official EDF rules:
      - Red days (22/season): weekdays Mon-Fri only, Nov 1 -> Mar 31, clustered in cold waves.
      - White days (43/season): Mon-Sat only (never Sunday), mostly Oct -> Apr.
      - Blue days: all remaining days (all Sundays are Blue).
    """
    calendar: Dict[str, TempoColor] = {}
    seasons: set[str] = set()
    cur = start_date
    while cur <= end_date:
        seasons.add(tempo_season_for_date(cur))
        cur += timedelta(days=1)

    for season in sorted(seasons):
        start_year = int(season.split("-")[0])
        season_start = date(start_year, 9, 1)
        season_end = date(start_year + 1, 8, 31)

        # Typical French winter cold-wave windows for Red days (22 weekdays)
        red_windows = [
            (date(start_year, 11, 24), 2),
            (date(start_year, 12, 8), 3),
            (date(start_year, 12, 18), 2),
            (date(start_year + 1, 1, 6), 5),
            (date(start_year + 1, 1, 19), 5),
            (date(start_year + 1, 2, 2), 3),
            (date(start_year + 1, 2, 16), 2),
        ]
        red_dates: set[date] = set()
        for win_start, count in red_windows:
            d = win_start
            added = 0
            while added < count and d <= date(start_year + 1, 3, 31):
                if d.weekday() < 5 and not (d.month == 12 and d.day == 25) and not (d.month == 1 and d.day == 1):
                    red_dates.add(d)
                    added += 1
                d += timedelta(days=1)

        # Fill 43 White days across Nov-Mar weekdays/Saturdays surrounding cold spells
        white_dates: set[date] = set()
        candidate = date(start_year, 11, 3)
        step_pattern = [2, 3, 2, 4, 2, 3, 2, 3]
        idx = 0
        while len(white_dates) < 43 and candidate <= date(start_year + 1, 4, 20):
            if candidate.weekday() < 6 and candidate not in red_dates:
                white_dates.add(candidate)
            candidate += timedelta(days=step_pattern[idx % len(step_pattern)])
            idx += 1

        d = season_start
        while d <= season_end:
            key = d.isoformat()
            if d in red_dates:
                calendar[key] = "RED"
            elif d in white_dates:
                calendar[key] = "WHITE"
            else:
                calendar[key] = "BLUE"
            d += timedelta(days=1)

    return calendar


class TempoCalendarService:
    """Fetches and caches real EDF Tempo historical colors with clean offline fallback."""

    def __init__(self, data_dir: Path) -> None:
        self.cache_path = data_dir / "tempo_calendar_cache.json"
        self._cache: Dict[str, TempoColor] = {}
        self._load_cache()

    def _load_cache(self) -> None:
        if self.cache_path.exists():
            try:
                raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._cache = {
                        k: v for k, v in raw.items() if v in ("BLUE", "WHITE", "RED")
                    }
            except Exception as exc:
                logger.warning("Failed to load Tempo cache: %s", exc)

    def _save_cache(self) -> None:
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(json.dumps(self._cache, sort_keys=True), encoding="utf-8")
        except Exception as exc:
            logger.warning("Failed to save Tempo cache: %s", exc)

    async def get_calendar(
        self,
        dates: Iterable[date],
        allow_remote: bool = True,
    ) -> Dict[str, TempoColor]:
        date_list = sorted(set(dates))
        if not date_list:
            return {}

        missing = [d for d in date_list if d.isoformat() not in self._cache]
        if missing and allow_remote:
            await self._fetch_missing_seasons(missing)

        # Fallback for any date still missing (e.g. offline or future/unannounced days)
        still_missing = [d for d in date_list if d.isoformat() not in self._cache]
        fallback: Dict[str, TempoColor] = {}
        if still_missing:
            fallback = build_realistic_tempo_fallback(min(still_missing), max(still_missing))

        result: Dict[str, TempoColor] = {}
        for d in date_list:
            iso = d.isoformat()
            result[iso] = self._cache.get(iso, fallback.get(iso, "BLUE"))
        return result

    async def _fetch_missing_seasons(self, missing_dates: list[date]) -> None:
        # api-couleur-tempo.fr supports /api/jourTempo/{date} or querying seasons via /api/joursTempo?periode=...
        seasons = sorted({tempo_season_for_date(d) for d in missing_dates})
        updated = False
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                for season in seasons:
                    url = f"https://www.api-couleur-tempo.fr/api/joursTempo?periode={season}"
                    resp = await client.get(url)
                    if resp.status_code == 200:
                        payload = resp.json()
                        if isinstance(payload, list):
                            for entry in payload:
                                d_str = entry.get("dateJour")
                                code = entry.get("codeJour")
                                if d_str and code in CODE_TO_COLOR:
                                    self._cache[d_str] = CODE_TO_COLOR[code]
                                    updated = True
        except Exception as exc:
            logger.info("Tempo remote API unreachable, using local cache/fallback: %s", exc)

        if updated:
            self._save_cache()
