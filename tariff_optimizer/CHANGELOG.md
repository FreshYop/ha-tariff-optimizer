# Changelog

## 1.4.1
- **Documentation & lexique financier intégrés (VAN, TRI, ROI matériel, Pareto, LCOE/LCOS)** : ajout d'une explication détaillée avec formule et exemples dans la documentation Home Assistant (`DOCS.md`), dans le `README.md` et directement dans un lexique dépliable au sein de l'onglet **Suggestions intelligentes**.

## 1.4.0
- **Onglet « Suggestions intelligentes » (Optimiseur mathématique Pareto)** :
  - **Base de référence des prix France vérifiés** (`GET /api/market-catalog`) issue des distributeurs français (**Solarchoc**, **MaterFrance**, **UpWatt**, **Marstek France**, **Zendure**) et des bons plans (**Dealabs**), déclinée en 3 grilles : **Bons plans / Promos**, **Marché France (DIY + fixations/CT)** et **Pose Pro RGE**.
  - **Contraintes utilisateur Oui/Non** : changer d'abonnement, ajouter des panneaux solaires (puissance max 1,6 à 6 kWc, test automatique 100 % Sud / 50-50 Est-Ouest / 100 % Ouest / Hybride), acheter une batterie (2 à 15 kWh, avec ou sans arbitrage HC), budget max (€), horizon (5 / 10 / 15 ans) et taux d'actualisation.
  - **Démonstration mathématique & frontière de Pareto** (`POST /api/advisor`) : simulation exacte heure par heure de l'ensemble des combinaisons, décomposition algébrique exacte (`Forfait + Panneaux + Batterie + Synergie = Gain total`), calcul de la **VAN actualisée** (avec dégradation physique PV −0,5 %/an et batterie −1,5 %/an), du **TRI matériel (%)** et du **ROI marginal** (interdisant à un changement de forfait gratuit ou à du PV de masquer une batterie déficitaire), graphique SVG de la **frontière de Pareto** et bouton **Appliquer →** en 1 clic.

## 1.3.2
- **Charge & décharge batterie sur la courbe solaire 24 h** : la courbe « Courbe solaire & batterie 24 h vs Consommation foyer » affiche désormais directement les flux horaires de la batterie lorsqu'une batterie est simulée :
  - **Décharge batterie** empilée au-dessus de l'axe 0 (en vert) avec la production solaire pour visualiser la couverture réelle de la courbe noire `Conso maison` le soir et la nuit.
  - **Charge batterie sur surplus solaire** (en cyan, + éventuelle charge réseau HC en bleu si arbitrage actif) tracée sous l'axe 0 aux heures de surplus, avec infobulles détaillées incluant le niveau de charge moyen (SOC %).

## 1.3.1
- **Cache-busting automatique des assets statiques (`app.js` / `styles.css`)** : injection d'un hash SHA-256 (`?v=<hash>`) dans `index.html` et en-tête `Cache-Control: no-store` sur `/` pour éviter qu'une ancienne version d'`app.js` en cache navigateur (ex. sous Home Assistant Ingress après mise à jour) ne s'exécute sur le nouveau HTML (`Cannot read properties of null (reading 'addEventListener')`).
- **Tests d'intégrité frontend renforcés** : vérification de tous les IDs dynamiques (`reactiveIds`, `ENERGY_SELECT_SPECS`, `setFeedback`), test HTTP du cache-busting, et exécution réelle de l'initialisation `app.js` contre le DOM d'`index.html`.

## 1.3.0
- **Onglet unifié « Solaire & Batterie »** : la simulation de batterie est désormais intégrée dans le panneau solaire (Étape 1 : panneaux existants → Étape 2 : extension +Sud/+Est/+Ouest → Étape 3 : batterie sur surplus solaire), allégeant la navigation à 5 onglets et le panneau What-If.
- **Calcul exact sur le surplus solaire & bilan combiné** :
  - Affichage du **taux de capture du surplus solaire (`%`)** par la batterie (`kWh chargés solaire / kWh de surplus dispo`).
  - Prise en compte réelle de la batterie dans les taux globaux d'**autoconsommation** et d'**autoproduction** (Avant → Après).
  - Réglage de la **puissance max charge/décharge (kW)** et ajout d'un preset **2 kWh Plug&Play (1 100 € · 0,8 kW)**.
  - **Bandeau Bilan combiné Panneaux + Batterie** (investissement total, gain net combiné sans double comptage et ROI global).

## 1.2.3
- **MyElectricalData / Linky fiabilisé** : support du cache passerelle `/cache/` activé par défaut (quota porté de 50 à 500 appels/jour, indispensable pour synchroniser 365 jours), suivi des redirections HTTP, nettoyage automatique d'un préfixe `Bearer `, sauvegarde incrémentale du cache même en cas d'interruption, et remontée du détail d'erreur exact renvoyé par l'API.
- **Guide & testeur de token intégré** : ajout du bouton **Tester le token** (`/valid_access/{prm}/`) et d'un guide pas-à-pas avec les liens officiels (`myelectricaldata.fr`, espace client Enedis, documentation et codes d'erreur).

## 1.2.2
- **Correctif onglet Solaire & Extension** : correction d'un appel `attachTooltip` → `bindTooltips` dans `renderSolarHourlyChart` / `renderSolarMonthlyChart` qui interrompait le rendu du graphique solaire mensuel, du duel des orientations et des infobulles interactives.

## 1.2.1
- **Configuration des panneaux solaires déjà installés** : nouvelle étape dédiée dans l'onglet **Solaire & Extension** (`Sud / Est / Ouest kWc` + `Inclinaison °`, persistée dans la config) pour calibrer exactement la météo sur votre installation réelle, afficher le **rendement spécifique (`kWh/kWc/an`)**, et même estimer l'autoconsommation directe existante si aucun capteur onduleur n'est relié.
- **Clarification du choix de capteurs dans Sources HA** : guide explicite précisant quel type de capteur énergie sélectionner (`total cumulé à vie` recommandé, `journalier`/`annuel` `total_increasing` acceptés, jamais de puissance temps réel `W`) + badges `[cumul]` / `[total]` / `[instantané]` dans les listes déroulantes.

## 1.2.0
- **Onglet Production Solaire & Simulateur d'Extension PV** : constat de votre installation existante (production brute, autoconsommation directe %, autoproduction %, économie annuelle) grâce au nouveau capteur optionnel `solar_production_entity` (sélectionnable via liste déroulante filtrée).
- **Simulation d'ajout de panneaux par orientation (+Sud, +Est, +Ouest)** : calibrée heure par heure sur votre historique météo réel, couplée au comparateur de tarifs, à la charge solaire VE et à la simulation de batterie.
- **Calcul d'amortissement & rentabilité PV** : gain net annuel (import évité + revente OA), temps de retour sur investissement (ROI), coût du kWh produit (LCOE) et gain net sur 25 ans.
- **Duel automatique des orientations** à puissance et prix identiques (`100 % Sud` vs `50 % Est / 50 % Ouest` vs `100 % Est` vs `100 % Ouest` vs `50 % Sud / 25 % Est / 25 % Ouest`) + courbe solaire 24 h empilée face à votre courbe de charge.

## 1.1.0
- **Sélecteurs d'entités filtrés dans l'interface Web (Ingress)** : listes déroulantes automatiques ne proposant que les capteurs Home Assistant compatibles (énergie `kWh`/`Wh` avec `state_class: total_increasing`/`total`, et puissance `W`/`kW`/`VA` avec `state_class: measurement`), avec barre de recherche en direct et chargement automatique au démarrage.
- **Traductions FR/EN** de l'onglet Configuration Home Assistant (`translations/fr.yaml` & `en.yaml`) et champs d'entités rendus optionnels dans `config.yaml` (tout se sélectionne directement dans l'interface Web).
- **Connecteur MyElectricalData / Linky (30 min)** avec cache incrémental et créneaux HC en demi-heure (`22:30-06:30`).
- **Détecteur d'anomalies de veille (talon nocturne P10)** et dérives appareils (+ `binary_sensor` HA).
- **Simulateur d'achat de batterie & amortissement (ROI / LCOS)** avec utilisation quotidienne 24 h / mensuelle / 365 jours.

## 1.0.0
- Version initiale : comparateur rétrospectif multi-offres EDF & alternatifs, simulateur What-If sous-compteurs et optimisation kVA.
