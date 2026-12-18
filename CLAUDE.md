# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Projet en français : code, commentaires, documentation, messages de commit et
réponses à l'utilisateur. Dépôt **public** (licence MIT).

## Ce que fait le projet

Pilotage 100 % local d'une Zendure SolarFlow 4000 MIX PRO :

- un **script mJS** tourne dans un Shelly Pro 3EM et régule la batterie d'après
  la pince réseau, une mesure par seconde ;
- **Home Assistant n'est pas dans la boucle de régulation** : il règle,
  affiche et met la batterie à 0 W si le script s'arrête.

Côté Home Assistant, deux installations coexistent :

- l'intégration HACS `custom_components/zendure_local_pilot/` (recommandée) ;
- l'ancienne option B, les packages YAML de `packages/`.

## Commandes

Pas de pytest. Chaque fichier de test est un script autonome qui remplace
Home Assistant par des doublures minimales :

```
python tests/test_calculs.py
python tests/test_memoire.py
python tests/test_capteurs.py
python tests/test_services.py
python tests/test_regulation.py      # demande Node.js (ignoré sans)
python -m compileall -q custom_components tests tools
```

Pour lancer un seul test, importer le module : l'import installe les doublures.

```
python -c "import sys; sys.path.insert(0, 'tests'); import test_memoire as t; t.test_nom_du_test()"
```

Bancs Node.js du script du Shelly :

- `node tests/simulation/pannes.js` : scénarios de panne ;
- `node tests/simulation/rejouer.js` : rejeu des relevés réels.

La CI (`.github/workflows/validation.yml`) lance aussi hassfest et la
validation HACS.

### Outils à lancer après certaines modifications

| Modification | Outil |
|---|---|
| `scripts/zendure_solarflow_4000_mix_pro.js` | `python tools/verrouiller_script.py`, après avoir monté `SCRIPT_VERSION` |
| Entités de l'intégration (ajout, renommage) | `python tools/generer_dashboard_integration.py`, qui régénère `dashboard/dashboard_integration.yaml` (ne pas éditer à la main) |

Le premier outil :

- recopie le script dans `custom_components/zendure_local_pilot/script/zendure.js` ;
- met à jour le verrou `scripts/zendure_solarflow_4000_mix_pro.version` (version et empreinte) ;
- refuse un code modifié sans nouvelle `SCRIPT_VERSION`. Les tests échouent si le verrou ne correspond pas.

La version du script est indépendante de celle de l'intégration
(`manifest.json`) : l'intégration ne redéploie le script dans le Shelly que si
la version embarquée change.

## Architecture de l'intégration

**`coordinator.py`** porte le `DataUpdateCoordinator` et produit à chaque
relevé un objet `Donnees`, lu par toutes les entités. Il lit :

- **le Shelly** : état, KVS, statut du script. Une panne du Shelly lève
  `UpdateFailed`. L'adresse de la batterie se trouve dans le KVS du Shelly.
- **la batterie**, par `GET /properties/report`. Une panne ne fait pas échouer
  le relevé : `erreur_batterie` est renseigné et seules les entités de la
  batterie deviennent indisponibles.
  - `EntiteZendure` : indisponible quand la batterie ne répond pas.
  - `EntiteShelly` : reste disponible.
  - Voir `entity.py`.
- **la console locale de la batterie** (`POST /rpc`), méthode par méthode,
  selon les intervalles du dictionnaire `CONSOLE_A_LIRE`. Les réponses sont
  accessibles par `Donnees.rpc("Méthode")`.

**Clients HTTP** : `shelly.py` et `zendure.py`. Toute réponse de la console
passe par `masquer_secrets` : certaines méthodes renvoient des mots de passe
en clair.

**Logique pure, sans Home Assistant** (c'est ce que les bancs testent) :

- `calculs.py` : formules ;
- `memoire.py` : compteurs, statistiques et historique persistés (`Store`) ;
- `diagnostic.py` : interprétation des réponses de la console.

**Entités** (`sensor.py`, `binary_sensor.py`, `number.py`, `select.py`,
`switch.py`, `button.py`, `update.py`) :

- elles sont déclarées par des descriptions (`DescriptionCapteur`…) ;
- chaque description porte des lambdas `valeur`, `present` et `attributs`
  appliquées à `Donnees` ;
- ajouter un capteur revient en général à ajouter une description.

**Identifiants d'entités figés** : `PREFIXE = "zendure_solarflow4000mix"`
(`const.py`) reprend les noms des packages YAML. Ne pas le changer, sinon
l'historique, les statistiques, les automatisations et les dashboards des
utilisateurs sont perdus. `migration.py` gère le passage des packages vers
l'intégration.

**Autres modules** :

- `services.py` et `services.yaml` : services de l'intégration ;
- `diagnostics.py` : export des diagnostics de Home Assistant.

## Contraintes du matériel, non évidentes

- Le serveur HTTP de la batterie cesse de répondre de 7 à 15 s au-delà
  d'environ 2 requêtes par seconde.
- Ajouter une méthode à `CONSOLE_A_LIRE`, ou raccourcir un intervalle, charge
  la batterie : c'est un **changement de comportement**, à signaler, pas à
  glisser dans un correctif.
- Ne jamais appeler `Energy.ExportJson` : rien ne dit que la lecture ne marque
  pas comme consommées des données pas encore reçues par le cloud de Zendure.
- D'après le code de la console, `Wifi.SetConfig`, `Mqtt.SetConfig`,
  `HA.Mqtt.SetConfig` et `HEMS.SetLocal` (pour un nouveau mode) redémarrent la
  batterie.

## Règles du dépôt

**Fichiers locaux, jamais commités ni liés depuis la documentation publique**
(ils sont dans `.gitignore`) :

- `tests/releves/` : relevés réels de l'installation, rejoués par les tests
  s'ils sont présents ;
- `docs/CONSOLE_LOCALE.md` : notes personnelles ;
- `docs/reference_console/` : pages web de la batterie, code de Zendure sans
  licence.

Les faits tirés de ces pages peuvent figurer dans le README, reformulés.

**Données personnelles** : aucun numéro de série réel, aucune adresse IP
locale, aucun identifiant ni mot de passe dans un fichier versionné, tests
compris. Avant chaque commit :

- relire le diff indexé ;
- vérifier qu'aucun `.pyc` ni `.html` n'est indexé.

**Matériel réel** :

- aucune écriture sans l'accord explicite de l'utilisateur ;
- validation en lecture seule avant chaque release ;
- jamais plus de 2 minutes de test ou d'observation.

**Release** :

- version dans `custom_components/zendure_local_pilot/manifest.json` ;
- notes dans `CHANGELOG.md` ;
- état des fonctionnalités prévues dans `FEATURES.md` ;
- publication par `gh release create vX.Y.Z --target main --latest`, une fois
  la CI verte et avec l'accord de l'utilisateur.
