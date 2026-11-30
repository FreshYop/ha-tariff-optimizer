# Changelog

## 1.1.0
- **Sélecteurs d'entités filtrés dans l'interface Web (Ingress)** : listes déroulantes automatiques ne proposant que les capteurs Home Assistant compatibles (énergie `kWh`/`Wh` avec `state_class: total_increasing`/`total`, et puissance `W`/`kW`/`VA` avec `state_class: measurement`), avec barre de recherche en direct et chargement automatique au démarrage.
- **Traductions FR/EN** de l'onglet Configuration Home Assistant (`translations/fr.yaml` & `en.yaml`) et champs d'entités rendus optionnels dans `config.yaml` (tout se sélectionne directement dans l'interface Web).
- **Connecteur MyElectricalData / Linky (30 min)** avec cache incrémental et créneaux HC en demi-heure (`22:30-06:30`).
- **Détecteur d'anomalies de veille (talon nocturne P10)** et dérives appareils (+ `binary_sensor` HA).
- **Simulateur d'achat de batterie & amortissement (ROI / LCOS)** avec utilisation quotidienne 24 h / mensuelle / 365 jours.

## 1.0.0
- Version initiale : comparateur rétrospectif multi-offres EDF & alternatifs, simulateur What-If sous-compteurs et optimisation kVA.
