# Tariff Optimizer (Home Assistant App)

Simulateur rétrospectif d'abonnements EDF et fournisseurs alternatifs sur vos données réelles Home Assistant / Linky :

- Comparaison **EDF Base, HP/HC, HP/HC Demi-heure (22h30–06h30), HP/HC Méridiennes, Tempo, Zen Week-End, Zen Flex, Octopus, TotalEnergies, VE Super HC**.
- Simulateur **What-If** piloté par sous-compteurs (décalage VE en HC ou sur surplus solaire, effacement chauffage Jours Rouges).
- **Simulateur d'achat batterie & amortissement (ROI / LCOS)** avec arbitrage solaire + HC et suivi quotidien 24 h / mensuel / 365 jours.
- **Connecteur MyElectricalData / Linky (30 min)** avec cache incrémental et fusion sous-compteurs HA.
- **Détecteur d'anomalies de veille (talon nocturne P10)** et dérives appareils (+ publication `binary_sensor` dans HA).
- **Optimisation puissance kVA** (6 / 9 / 12 / 15 kVA) avec potentiel de délestage VE / chauffage.
