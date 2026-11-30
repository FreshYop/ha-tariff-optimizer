# Contribuer à Tariff Optimizer

Merci de contribuer à **Tariff Optimizer** !

## Ajouter ou mettre à jour une offre tarifaire

Les grilles tarifaires sont définies de manière déclarative dans [`tariffs/default_tariffs.yaml`](tariffs/default_tariffs.yaml).

Types supportés :
- `base` : tarif unique (`rates.base`)
- `tou` : Heures Pleines / Heures Creuses, option Super HC (`super_hc_hours`) et tarif week-end (`weekend_as_hc: true`)
- `tempo` : 3 couleurs (`blue_*`, `white_*`, `red_*`) avec bascule officielle 06h00 → 06h00
- `peak_days` : jours Éco vs jours Sobriété (`eco_*`, `peak_*`)

Après modification, vérifiez la validation du YAML et l'ensemble des tests :

```bash
pytest -v
```

## Développement local

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt pytest
uvicorn app.main:app --reload --port 8099
```

## Workflow GitHub

- Utilisez les modèles d'issues dans `.github/ISSUE_TEMPLATE/` pour proposer une offre tarifaire, une évolution ou signaler un bug.
- Chaque Pull Request exécute automatiquement la CI (`.github/workflows/ci.yml`) : suite `pytest` + vérification du build Docker.
