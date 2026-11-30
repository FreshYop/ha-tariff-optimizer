# Home Assistant Tariff Optimizer

[![CI](https://github.com/FreshYop/ha-tariff-optimizer/actions/workflows/ci.yml/badge.svg)](https://github.com/FreshYop/ha-tariff-optimizer/actions/workflows/ci.yml)

Simulateur et comparateur rétrospectif d'abonnements électriques (**EDF Base, HP/HC, HP/HC Méridiennes, Tempo, Zen Week-End, Zen Flex, Octopus, TotalEnergies, offres VE Super HC…**) conçu comme **Add-on Home Assistant (Ingress)** ou application Docker/Python autonome.

Pensé pour les installations équipées de **pinces ampèremétriques** avec suivi global (soutirage + injection solaire) et **sous-comptage par poste** (VE, chauffage, congélateur, etc.).

## Fonctionnalités clés

- **Lecture directe des Long-Term Statistics (LTS) Home Assistant** via WebSocket (`recorder/statistics_during_period`) au pas horaire sur 1 à 3 ans (conversion automatique `Wh → kWh` et `W → kW`).
- **Fallback CSV Enedis** (courbe de charge 30 min) pour compléter un historique HA récent.
- **Calendrier EDF Tempo historique réel** (via `api-couleur-tempo.fr` avec cache local, respect de la bascule officielle **06h00 → 06h00**, et fallback hors-ligne).
- **Simulateur What-If piloté par sous-compteurs :**
  - Décalage de la recharge **VE** vers les **Heures Creuses / Super HC**.
  - Redirection de la recharge **VE** sur le **surplus solaire** du jour (simulation borne pilotée type EVCC / HA).
  - Effacement du **chauffage** en HP Jours Rouges (Tempo) ou Jours Sobriété (Zen Flex).
  - Décalage des usages flexibles HP → HC.
  - **Simulateur d'achat de batterie domestique & amortissement :** capacité (kWh), prix d'achat TTC (€), durée de vie, arbitrage optionnel réseau HC → HP / Jours Rouges (avec réserve solaire 20 h), suivi quotidien (cycle moyen 24 h + SOC %, utilisation mois par mois, timeline 365 jours), calcul du ROI réel (manque à gagner revente OA déduit), coût du kWh stocké (LCOS) et rentabilité comparée offre par offre, plus comparaison **Revente surplus OA vs Batterie virtuelle**.
- **Optimisation de la puissance souscrite (6 / 9 / 12 / 15 kVA) :** compte les heures de dépassement réelles et le pourcentage de pics écrêtables par délestage VE/chauffage dans HA.
- **Publication des résultats dans Home Assistant :** crée des entités natives (`sensor.tariff_optimizer_best_offer`, `sensor.tariff_optimizer_annual_savings`, `sensor.tariff_optimizer_optimal_kva`) exploitables sur Lovelace ou en automatisation.
- **Catalogue tarifaire déclaratif en YAML** éditable en direct depuis l'interface.

## Architecture

```mermaid
flowchart LR
    HA["Home Assistant LTS<br/>(WebSocket API)"] --> Client["ha_client.py"]
    CSV["Export CSV Enedis<br/>(30 min fallback)"] --> Client
    Tempo["api-couleur-tempo.fr<br/>(+ cache local)"] --> Client
    YAML["tariffs/*.yaml"] --> Engine["simulator.py<br/>(Tarifs + What-If + Batterie + kVA)"]
    Client --> Engine
    Engine --> API["FastAPI (main.py)"]
    API --> UI["SPA Ingress<br/>(HTML/CSS/JS + SVG hors-ligne)"]
    API --> Sensors["Capteurs synthèse HA<br/>(REST API)"]
```

```text
ha-tariff-optimizer/
├── config.yaml                  # Manifeste Add-on Home Assistant (Ingress 8099)
├── Dockerfile / build.yaml      # Image Docker multi-arch (HA Add-on & standalone)
├── tariffs/default_tariffs.yaml # Grilles tarifaires TTC éditables
├── app/
│   ├── main.py                  # API FastAPI + service SPA (compatible Ingress)
│   ├── simulator.py             # Moteur tarifaire, What-If, batterie/ROI, kVA, postes
│   ├── ha_client.py             # Client WebSocket LTS HA, publication capteurs, CSV Enedis
│   ├── tempo.py                 # Calendrier Tempo historique + cache
│   ├── tariffs.py               # Parseur & validateur YAML
│   ├── demo_data.py             # Jeu de données synthétique 8760h (6 kWc + VE + Chauffage)
│   └── static/                  # Frontend Vanilla HTML/CSS/JS + graphiques SVG hors-ligne
└── tests/test_simulator.py      # Suite de tests pytest
```

## Démarrage rapide (développement / test local)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8099
```

L'application démarre immédiatement avec un jeu de données réaliste de 365 jours (solaire 6 kWc + VE + chauffage + congélateur). Vous pouvez ensuite renseigner l'URL et un jeton longue durée de votre Home Assistant dans l'onglet **Sources HA & Tarifs YAML**.

## Déploiement en Add-on local Home Assistant

1. Copiez ce dépôt dans `/addons/ha-tariff-optimizer` sur votre instance Home Assistant OS / Supervised.
2. Dans Home Assistant : **Paramètres → Modules complémentaires → Boutique → ⋮ → Rechercher des mises à jour**.
3. Installez **Tariff Optimizer**, configurez vos entités dans l'onglet *Configuration*, puis activez **Afficher dans la barre latérale** (Ingress natif, aucun port à exposer).

## Tests & Roadmap

```bash
pytest -v
```

Consultez l'onglet **Issues** et les **Milestones** (`v1.1`, `v1.2`, `v2.0`) pour suivre la roadmap et proposer de nouvelles grilles tarifaires ou évolutions (voir [`CONTRIBUTING.md`](CONTRIBUTING.md)).
