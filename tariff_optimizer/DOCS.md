# Documentation — Tariff Optimizer

## Configuration des entités

Toutes les entités d'énergie (`kWh` ou `Wh`) doivent posséder un `state_class: total_increasing` (ce qui est standard pour les compteurs d'énergie et intégrales de Riemann sur pinces ampèremétriques dans Home Assistant) afin d'être archivées dans les **Long-Term Statistics (LTS)**.

- `grid_import_entity` *(obligatoire)* : Énergie soutirée du réseau (`kWh` / `Wh`).
- `grid_export_entity` *(optionnel)* : Énergie injectée sur le réseau par vos panneaux solaires.
- `solar_production_entity` *(optionnel)* : Production brute totale de votre onduleur / micro-onduleurs (`kWh`, compteur cumulé `total_increasing` recommandé — ne jamais sélectionner une puissance instantanée en `W`).
- `ev_entity` *(optionnel)* : Énergie consommée par la borne / prise du véhicule électrique.
- `heating_entity` *(optionnel)* : Énergie dédiée au chauffage (PAC, radiateurs).
- `freezer_entity` *(optionnel)* : Énergie du congélateur (ou autre appareil de fond).
- `power_peak_entity` *(optionnel)* : Puissance instantanée réseau (`W` ou `kW`) pour l'analyse fine des pics kVA.

## Comprendre les indicateurs financiers (VAN, TRI, ROI, Pareto)

L'onglet **Suggestions intelligentes** utilise des indicateurs standards d'analyse financière pour démontrer mathématiquement chaque recommandation :

### VAN — Valeur Actuelle Nette (en €)
La **VAN** (*NPV — Net Present Value* en anglais) mesure **l'enrichissement réel net** d'un projet sur l'horizon choisi (5, 10 ou 15 ans), exprimé en **euros d'aujourd'hui**, après avoir déduit l'investissement initial et tenu compte du **coût d'opportunité de l'argent** (taux d'actualisation, ex. 3 %/an comme un placement type Livret A) :

$$\text{VAN} = -I_0 + \sum_{t=1}^{H} \frac{G_t}{(1 + r)^t}$$

- $I_0$ : investissement initial (panneaux + batterie).
- $G_t$ : économie réelle de l'année $t$ (intégrant l'inflation de l'électricité +2 %/an, la dégradation des panneaux −0,5 %/an et celle de la batterie −1,5 %/an sur sa durée de vie utile de 10–12 ans).
- $r$ : taux d'actualisation (par défaut `3 %/an`), car 100 € économisés dans 10 ans valent moins que 100 € disponibles aujourd'hui.

**Comment lire la VAN ?**
- **VAN > 0 €** : le projet crée réellement de la richesse *au-delà* d'un placement sans risque à $r\,\%$ par an. Plus la VAN est élevée, meilleur est le gain global.
- **VAN = 0 €** : le projet rapporte exactement autant que si l'argent était resté placé à $r\,\%$.
- **VAN < 0 €** : le projet détruit de la valeur sur l'horizon choisi (même s'il réduit votre facture chaque année, il ne rembourse pas son coût d'achat + le rendement perdu du capital).

### TRI — Taux de Rentabilité Interne (en %/an)
Le **TRI** (*IRR* en anglais) correspond au **taux d'intérêt annuel équivalent** de votre investissement matériel (panneaux / batterie), directement comparable à un placement bancaire :
- Un **TRI de 12 %/an** signifie que votre matériel vous rapporte l'équivalent d'un livret net d'impôt à 12 % par an.
- Si **TRI > taux d'actualisation** (ex. > 3 %), la VAN matérielle est automatiquement positive.

### ROI matériel (marginal) vs Option 0 €
Si changer d'abonnement (ex. passer en Tempo ou Zen Flex) vous fait déjà économiser **300 €/an pour 0 €**, l'optimiseur évalue toujours le matériel **en gain marginal** par rapport à cette option gratuite :
- Exemple : si une batterie à 1 100 € ne rajoute que +50 €/an au-delà du changement de forfait, son **ROI matériel** est de `1 100 / 50 = 22 ans` (et non `1 100 / 350 = 3,1 ans`).
- Ainsi, un changement de forfait gratuit ou des panneaux très rentables ne peuvent **jamais** masquer une batterie déficitaire.

### Frontière de Pareto
Une solution est **Pareto-optimale** lorsqu'il n'existe aucune autre combinaison qui soit **à la fois moins chère à l'achat ET plus rentable (VAN plus élevée)**. Tous les points situés sous la courbe verte sont mathématiquement dominés et peuvent être éliminés sans regret.

### LCOE & LCOS (€/kWh)
- **LCOE** (*Levelized Cost of Energy*) : coût de revient réel de chaque kWh produit par vos panneaux sur 25 ans (`Prix / kWh produits sur 25 ans`).
- **LCOS** (*Levelized Cost of Storage*) : coût de revient réel de chaque kWh stocké puis restitué par la batterie sur sa durée de vie.

## Notes sur les tarifs

Les grilles incluses dans `tariffs/default_tariffs.yaml` sont indicatives (prix TTC). Vous pouvez ajuster n'importe quel tarif ou ajouter votre fournisseur directement depuis l'onglet **Sources HA & Tarifs YAML** de l'interface. Les modifications sont persistées dans `/data/custom_tariffs.yaml`.
