# Documentation — Tariff Optimizer

## Configuration des entités

Toutes les entités d'énergie (`kWh` ou `Wh`) doivent posséder un `state_class: total_increasing` (ce qui est standard pour les compteurs d'énergie et intégrales de Riemann sur pinces ampèremétriques dans Home Assistant) afin d'être archivées dans les **Long-Term Statistics (LTS)**.

- `grid_import_entity` *(obligatoire)* : Énergie soutirée du réseau (`kWh` / `Wh`).
- `grid_export_entity` *(optionnel)* : Énergie injectée sur le réseau par vos panneaux solaires.
- `ev_entity` *(optionnel)* : Énergie consommée par la borne / prise du véhicule électrique.
- `heating_entity` *(optionnel)* : Énergie dédiée au chauffage (PAC, radiateurs).
- `freezer_entity` *(optionnel)* : Énergie du congélateur (ou autre appareil de fond).
- `power_peak_entity` *(optionnel)* : Puissance instantanée réseau (`W` ou `kW`) pour l'analyse fine des pics kVA.

## Notes sur les tarifs

Les grilles incluses dans `tariffs/default_tariffs.yaml` sont indicatives (prix TTC). Vous pouvez ajuster n'importe quel tarif ou ajouter votre fournisseur directement depuis l'onglet **Sources HA & Tarifs YAML** de l'interface. Les modifications sont persistées dans `/data/custom_tariffs.yaml`.
