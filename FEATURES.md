# Pistes de développement

État des fonctions envisagées pour l'intégration, et des pistes écartées
avec leur raison, pour qu'elles ne soient pas reprises sans la connaître.

| | Fonction | État |
|---|---|---|
| F1 | Alarmes mémoire du module réseau (seuils de la console Zendure) | 1.5.5 |
| F2 | Redémarrages comptés, phase dans le cycle de 3 min | 1.5.5 |
| F3 | Santé du registre d'énergie (plan, arriéré, raison, reculs) | 1.5.5 |
| F4 | Cohérence du passeport batterie, bloc ticket fabricant | 1.5.5 |
| F5 | Sondage espacé au repos, lectures en échec | Codée, en attente : elle change la charge sur un serveur à deux connexions, elle ne sortira qu'une fois la cause des redémarrages de la batterie établie |
| F6 | Compteur lu par le HEMS | 1.5.5 |
| F7 | Rattrapage d'historique par `Energy.ExportJson` | **Abandonnée** |

## F7 : pourquoi elle est abandonnée

`Energy.ExportJson` ne renvoie que les créneaux en attente d'envoi au cloud,
et rien ne dit si les lire les marque comme consommés : on risquerait de
détruire des données que la batterie doit encore envoyer à Zendure.
Le gain serait cosmétique (rien à rattraper en mode cloud, les cumuls de
`Energy.GetLedger` survivent déjà aux arrêts de Home Assistant), sur une API
non documentée et un serveur à deux connexions.
