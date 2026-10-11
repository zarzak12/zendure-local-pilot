# Relevés réels (banc d'essai personnel)

Mesures faites sur ta propre installation, en lecture seule, pendant que le
script de régulation tourne. Elles servent de base de test :
`tests/test_regulation.py` rejoue la consommation réelle de ta maison face au
script, dans le banc de simulation (`tests/simulation/`).

**Ce dossier reste privé.** Les relevés contiennent la consommation de ta
maison et tes réglages : git les ignore (`.gitignore`), seule cette notice est
publiée. Sans relevés, les tests de rejeu sont simplement ignorés.

## Enregistrer un relevé

```
powershell -ExecutionPolicy Bypass -File tools\mesure_reseau.ps1 -Shelly IP_DU_SHELLY -Zendure IP_DE_LA_ZENDURE -Duree 900
```

Rien n'est écrit sur les appareils. Les fichiers sont écrits au fil de l'eau :
un relevé interrompu reste exploitable. Pour le regarder :
`python tools/analyser_releve.py <nom>`.

## L'ajouter aux tests

1. Le décrire dans `releves.json` (à créer au premier relevé) :

   ```json
   {
     "releves": [
       {
         "nom": "2026-10-09_22h34_script-1.4.1",
         "script": "1.4.1",
         "description": "Nuit, décharge d'environ 800 W, un appareil bref à 373 s.",
         "reglages": { "kvs": { "zendure_gain": 0.8, "zendure_hyst": 50 },
                       "composants": { "number:203": 0, "number:205": -15 } }
       }
     ]
   }
   ```

   Les réglages sont ceux du fichier `_reglages.json` enregistré avec le
   relevé. Ajoute `"batterie": { "socLimit": 2 }` si la batterie était au SOC
   minimal pendant le relevé.
2. Si le script qui tournait n'est pas dans `tests/simulation/versions/`, l'y
   copier sous le nom `zendure_<version>.js`.
3. `python tests/test_regulation.py`.

Les références (`references.json`) sont les indicateurs du script validé sur
chaque relevé. Ne les régénère (`node tests/simulation/rejouer.js --references`)
qu'après une amélioration du script vérifiée sur ton installation.

## Format

`<début>_script-<version>_pince.csv` : la pince du Shelly, relevée 4 fois par
seconde (elle ne publie qu'une mesure par seconde).

| colonne | unité | |
|---|---|---|
| `t` | s | depuis le début du relevé |
| `reseau` | W | + = soutirage, − = injection |

`<début>_script-<version>_batterie.csv` : le rapport de la Zendure, toutes les
1,5 s.

| colonne | unité | |
|---|---|---|
| `t` | s | même horloge que la pince |
| `consigne` | W | `outputLimit − inputLimit` (+ = décharge) |
| `reelle` | W | `outputHomePower − gridInputPower` |
| `reponse_ms` | ms | temps de réponse ; `-1` = pas de réponse (consigne et puissance vides) |

## Ce que des relevés réels ont appris

Rejoués avec la version qui tournait, des relevés faits sur une 4000 MIX PRO
en RJ45 ont permis de caler le modèle de la Zendure du banc
(`MODELE_ZENDURE` dans `tests/simulation/banc.js`) :

- la batterie commence à suivre une consigne **1,5 s** après l'écriture ;
- son rapport n'affiche la nouvelle consigne qu'au bout de **2 à 2,5 s**, et sa
  puissance réelle avec **1,25 s** de retard ;
- elle monte d'environ **400 W par seconde** ;
- la pince publie une valeur **instantanée**, pas une moyenne sur la seconde.

Avec ce modèle, le banc retrouve sur ces relevés le calme de la 1.4.1,
l'oscillation de la 1.4.0 et la saturation de la 1.3.1
(`node tests/simulation/rejouer.js --fidelite`).
