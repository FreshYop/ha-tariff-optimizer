from __future__ import annotations

from pathlib import Path
from typing import List, Tuple
import yaml

from app.models import TariffDefinition

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TARIFFS_PATH = PROJECT_ROOT / "tariffs" / "default_tariffs.yaml"


def load_tariffs_from_yaml_text(yaml_text: str) -> List[TariffDefinition]:
    data = yaml.safe_load(yaml_text)
    if not isinstance(data, dict) or "tariffs" not in data or not isinstance(data["tariffs"], list):
        raise ValueError("Le YAML doit contenir une clé racine 'tariffs' avec une liste d'offres.")

    tariffs: List[TariffDefinition] = []
    seen_ids: set[str] = set()
    for raw in data["tariffs"]:
        # Normalize integer keys for subscriptions_annual
        if isinstance(raw, dict) and isinstance(raw.get("subscriptions_annual"), dict):
            raw = dict(raw)
            raw["subscriptions_annual"] = {
                int(k): float(v) for k, v in raw["subscriptions_annual"].items()
            }
        tariff = TariffDefinition.model_validate(raw)
        if tariff.id in seen_ids:
            raise ValueError(f"Identifiant de tarif en doublon : '{tariff.id}'")
        seen_ids.add(tariff.id)
        _validate_tariff_rates(tariff)
        tariffs.append(tariff)

    if not tariffs:
        raise ValueError("Au moins une offre tarifaire doit être définie.")
    return tariffs


def _validate_tariff_rates(tariff: TariffDefinition) -> None:
    if tariff.type == "base" and "base" not in tariff.rates:
        raise ValueError(f"Tarif '{tariff.id}' (base) doit définir rates.base")
    if tariff.type == "tou":
        if "hp" not in tariff.rates or "hc" not in tariff.rates:
            raise ValueError(f"Tarif '{tariff.id}' (tou) doit définir rates.hp et rates.hc")
    if tariff.type == "tempo":
        required = {"blue_hc", "blue_hp", "white_hc", "white_hp", "red_hc", "red_hp"}
        missing = required - set(tariff.rates.keys())
        if missing:
            raise ValueError(f"Tarif '{tariff.id}' (tempo) manque les clés : {sorted(missing)}")
    if tariff.type == "peak_days":
        required = {"eco_hc", "eco_hp", "peak_hc", "peak_hp"}
        missing = required - set(tariff.rates.keys())
        if missing:
            raise ValueError(f"Tarif '{tariff.id}' (peak_days) manque les clés : {sorted(missing)}")


def load_tariffs(data_dir: Path) -> Tuple[List[TariffDefinition], str]:
    custom_path = data_dir / "custom_tariffs.yaml"
    source_path = custom_path if custom_path.exists() else DEFAULT_TARIFFS_PATH
    yaml_text = source_path.read_text(encoding="utf-8")
    return load_tariffs_from_yaml_text(yaml_text), yaml_text


def save_custom_tariffs(data_dir: Path, yaml_text: str) -> List[TariffDefinition]:
    tariffs = load_tariffs_from_yaml_text(yaml_text)
    data_dir.mkdir(parents=True, exist_ok=True)
    custom_path = data_dir / "custom_tariffs.yaml"
    custom_path.write_text(yaml_text, encoding="utf-8")
    return tariffs


def reset_custom_tariffs(data_dir: Path) -> Tuple[List[TariffDefinition], str]:
    custom_path = data_dir / "custom_tariffs.yaml"
    if custom_path.exists():
        custom_path.unlink()
    return load_tariffs(data_dir)
