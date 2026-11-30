# Home Assistant Tariff Optimizer

[![CI](https://github.com/FreshYop/ha-tariff-optimizer/actions/workflows/ci.yml/badge.svg)](https://github.com/FreshYop/ha-tariff-optimizer/actions/workflows/ci.yml)
[![Ouvrir dans Home Assistant — Ajouter le dépôt d'applications](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FFreshYop%2Fha-tariff-optimizer)

Simulateur et comparateur rétrospectif d'abonnements électriques (**EDF Base, HP/HC, HP/HC Demi-heure, HP/HC Méridiennes, Tempo, Zen Week-End, Zen Flex, Octopus, TotalEnergies, offres VE Super HC…**) conçu comme **Application Home Assistant (ex-Add-on, Ingress natif)** ou conteneur Docker autonome.

Pensé pour les installations équipées de **pinces ampèremétriques** avec suivi global (soutirage + injection solaire) et **sous-comptage par poste** (VE, chauffage, congélateur, etc.).

---

## Installation dans Home Assistant (2026.11+)

> [!IMPORTANT]
> **Applications (Apps) vs Marketplace (ex-HACS) :**
> **Tariff Optimizer** est une **Application** (conteneur Docker avec interface Web Ingress, anciennement *Add-on*), et **non** une intégration `custom_components` ou une carte Lovelace.
>
> Depuis Home Assistant **2026.11**, **Paramètres → Marketplace** remplace HACS et ne gère que les intégrations, cartes, thèmes et templates : y coller ce lien affichera *« Impossible de distinguer ce qui sera ajouté à Home Assistant »*.
> Pour installer Tariff Optimizer, utilisez **Paramètres → Applications (Apps)** ci-dessous.

### Option 1 — Installation en 1 clic (Home Assistant OS / Supervised)

1. Cliquez sur le badge ci-dessous (ou ajoutez manuellement le dépôt dans **Paramètres → Applications → Installer une application → ⋮ → Dépôts** avec l'URL `https://github.com/FreshYop/ha-tariff-optimizer`) :

   [![Ajouter le dépôt d'applications dans Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FFreshYop%2Fha-tariff-optimizer)

2. Rechargez la boutique, sélectionnez **Tariff Optimizer** puis cliquez sur **Installer**.
3. Configurez vos entités dans l'onglet **Configuration**, démarrez l'application et activez **Afficher dans la barre latérale** (Ingress natif, aucun port à exposer).

> [!NOTE]
> Le Supervisor Home Assistant clone les dépôts Git sans authentification : pour utiliser l'installation par URL GitHub, le dépôt doit être **Public**. Si vous conservez le dépôt en **Privé**, utilisez l'Option 2 ou 3 ci-dessous.

### Option 2 — Dépôt privé / local sur Home Assistant OS

Copiez le dossier `tariff_optimizer/` dans `/addons/tariff_optimizer` sur votre instance Home Assistant, puis rechargez **Paramètres → Applications → Installer une application → ⋮ → Rechercher des mises à jour**.

### Option 3 — Docker autonome (Home Assistant Container / sans Supervisor)

```bash
docker build -t ha-tariff-optimizer ./tariff_optimizer
docker run -d --name tariff-optimizer \
  -p 8099:8099 \
  -v tariff_optimizer_data:/data \
  ha-tariff-optimizer
```

Ouvrez ensuite `http://<IP_SERVEUR>:8099` et renseignez l'URL + un jeton longue durée Home Assistant dans l'onglet **Sources HA & Tarifs YAML**.

---

## Fonctionnalités clés

- **Lecture directe des Long-Term Statistics (LTS) Home Assistant** via WebSocket (`recorder/statistics_during_period`) au pas horaire sur 1 à 3 ans (conversion automatique `Wh → kWh` et `W → kW`).
- **Connecteur natif MyElectricalData / Linky (30 min)** avec découpage par blocs de 7 jours, cache local incrémental, support des créneaux HC en demi-heure (`22:30-06:30`) et fusion avec vos sous-compteurs HA.
- **Fallback CSV Enedis** (courbe de charge 30 min native).
- **Calendrier EDF Tempo historique réel** (`api-couleur-tempo.fr` + cache local, bascule officielle **06h00 → 06h00**).
- **Simulateur What-If piloté par sous-compteurs :**
  - Décalage de la recharge **VE** vers les **Heures Creuses / Super HC** ou sur le **surplus solaire**.
  - Effacement du **chauffage** en HP Jours Rouges (Tempo) ou Jours Sobriété (Zen Flex).
  - **Simulateur d'achat de batterie domestique & amortissement :** capacité (kWh), prix d'achat TTC (€), durée de vie, arbitrage optionnel réseau HC → HP / Jours Rouges (réserve solaire 20 h), cycle 24 h + SOC %, utilisation mensuelle, timeline 365 jours, ROI net (manque à gagner OA déduit) et LCOS (€/kWh).
  - **Production solaire & Simulateur d'extension PV (+Sud / +Est / +Ouest) :** constat de l'existant via capteur PV optionnel (`solar_production_entity`, autoconsommation & autoproduction réelles), simulation d'ajout de panneaux par orientation calibrée heure par heure sur votre historique météo, calcul de ROI / LCOE, courbe solaire 24 h vs charge foyer, et duel automatique des orientations (`100 % Sud` vs `50/50 Est-Ouest` vs `100 % Est` vs `100 % Ouest`).
- **Détecteur d'anomalies de veille & appareils :** suivi mensuel du **talon nocturne (P10 01h–05h)**, alerte si dérive > +15 %, détection 30 j glissants (+2,5σ) par poste et publication `binary_sensor.tariff_optimizer_consumption_anomaly` dans HA.
- **Optimisation de la puissance souscrite (6 / 9 / 12 / 15 kVA)** avec % de pics écrêtables par délestage VE / chauffage.
- **Catalogue tarifaire déclaratif en YAML** éditable en direct depuis l'interface.

## Architecture

```mermaid
flowchart LR
    HA["Home Assistant LTS<br/>(WebSocket API)"] --> Client["ha_client.py"]
    MED["MyElectricalData / Linky<br/>(30 min + cache)"] --> Client
    CSV["Export CSV Enedis<br/>(30 min)"] --> Client
    Tempo["api-couleur-tempo.fr<br/>(+ cache local)"] --> Client
    YAML["tariffs/*.yaml"] --> Engine["simulator.py + anomalies.py<br/>(Tarifs · What-If · Batterie · kVA · Veilles)"]
    Client --> Engine
    Engine --> API["FastAPI (main.py)"]
    API --> UI["SPA Ingress<br/>(HTML/CSS/JS + SVG hors-ligne)"]
    API --> Sensors["Capteurs & Binary Sensor HA<br/>(REST API)"]
```

```text
ha-tariff-optimizer/
├── repository.yaml                       # Manifeste dépôt d'applications Home Assistant
├── tariff_optimizer/                     # Dossier de l'application (slug = tariff_optimizer)
│   ├── config.yaml                       # Manifeste App HA (Ingress 8099, options, schema)
│   ├── build.yaml / Dockerfile / run.sh  # Conteneur multi-arch (amd64, aarch64, armv7)
│   ├── DOCS.md / README.md               # Documentation intégrée HA
│   ├── requirements.txt
│   ├── tariffs/default_tariffs.yaml      # Grilles tarifaires TTC éditables
│   └── app/                              # Backend FastAPI + Frontend SPA hors-ligne
└── tests/test_simulator.py               # Suite de tests pytest (15 tests)
```

## Développement local & Tests

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r tariff_optimizer/requirements.txt pytest
pytest -v
uvicorn app.main:app --app-dir tariff_optimizer --reload --port 8099
```

Consultez les **Issues** et **Milestones** pour la roadmap et [`CONTRIBUTING.md`](CONTRIBUTING.md) pour ajouter une grille tarifaire ou contribuer.
