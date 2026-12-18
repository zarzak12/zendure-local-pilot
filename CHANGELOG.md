# Journal des versions

Chaque section sert aussi de notes de version pour la release GitHub
correspondante. Les versions antérieures à 1.5.5 sont décrites dans les
[releases GitHub](https://github.com/zarzak12/zendure-local-pilot/releases).

## 1.5.5 — 18 décembre 2026

### Nouveautés (diagnostic)

Aucune requête de plus vers la batterie : tout vient des réponses que
l'intégration lisait déjà. Aucun intervalle de sondage n'a changé.

- **Mémoire du module réseau** : `dma_libre` et `memoire_critique`. Les seuils sont ceux de la console Zendure, repris tels quels :
  - plus grand bloc de l'arène TLS sous 18 Ko (arène active) ;
  - un repli hors de l'arène (`arenaFallback` > 0) ;
  - mémoire DMA libre sous 16 Ko.

  L'attribut dit laquelle des trois alarmes est levée. `memoire_libre` gagne le détail DMA et arène en attributs.
- **Redémarrages** : `redemarrages_jour` compte tous les redémarrages du module réseau, repérés à chaque lecture de l'uptime, et pas seulement ceux qui rendent la batterie indisponible. Total, dernier redémarrage et écart médian sont en attributs ; les 200 derniers sont gardés.
  - Détection par l'horloge monotone du système : l'uptime a-t-il avancé autant que le temps écoulé ? Un saut de l'heure de Home Assistant (NTP, correction manuelle) ne fabrique aucun redémarrage ; il est journalisé (`sauts_horloge`).
  - Limites : deux redémarrages à moins de 30 s n'en font qu'un, et plusieurs redémarrages entre deux lectures de l'uptime (Home Assistant arrêté) n'en font qu'un aussi.
  - L'attribut `intervalles_sous_60s` rend la première limite visible si les redémarrages se resserrent.
  - Deux mesures, chacune avec ses cinq plus grandes valeurs, diront de combien la tolérance de 30 s peut être resserrée :
    - la latence des requêtes `Sys.GetStatus` ;
    - la variation de l'instant recalculé d'une lecture à l'autre sans redémarrage. Une valeur isolée loin des autres trahirait un redémarrage fusionné.
- **Phase du redémarrage** : `phase_demarrage` place le dernier redémarrage dans un cycle de 180 s.
  - L'instant est pris à l'arrivée de la réponse et figé à la première détection. L'attribut `duree_requete_s` en donne l'incertitude : le vrai démarrage est au plus cette durée (plus 1 s) avant l'instant affiché.
  - L'entité reste indisponible tant qu'aucun redémarrage n'a été vu.
  - Des redémarrages spontanés qui tomberaient régulièrement sur une même phase pointeraient vers une minuterie interne. L'attribut `ecart_a_la_mediane_s` aide à le vérifier, et `sauts_horloge_dans_la_comparaison` signale un saut d'horloge qui fausserait la comparaison.
- **Registre d'énergie** :
  - `plan_energie_actif` reprend `planRunning`. Ses attributs donnent la raison brute, la même en clair (`waiting_data` : le registre attend la carte principale…) et l'état de l'horloge.
  - `registre_en_attente` compte les lots pas encore envoyés au cloud.
  - `registre_reculs` relève chaque cumul qui recule, sans trancher entre corruption et remise à zéro : ampleur, unité comparée, retombée à zéro ou non, séquence avant et après. Les cumuls sont lus sans perte de précision, et chaque unité garde sa propre base de comparaison.
- **Passeport batterie** : l'attribut `coherence` signale un passeport *retourné mais non alimenté* : les 43 champs sont présents, mais toutes les constantes d'usine sont à 0. L'attribut `vide_depuis_min` dit depuis combien de temps. Les cas plus rares sont aussi signalés : packs annoncés mais non retournés, packs sans champ de passeport.
  - Rien n'est signalé dans les 15 minutes qui suivent un démarrage : le BMS vide alors le passeport, c'est l'état normal.
  - Un pack qui disparaît de la réponse remet sa durée à zéro : elle ne couvre jamais une absence.
- **Ticket fabricant** : *Télécharger les diagnostics* fournit un bloc `ticket_passeport` en anglais. Il contient les versions des firmwares, le dernier démarrage, depuis quand les constantes d'usine sont à 0 et les champs concernés. Il ne contient ni numéro de série ni adresse, et ne fait aucune requête.
- **Compteur lu par le HEMS** : `compteur_hems` donne la marque, avec en attributs l'IP, la période et les puissances par phase. L'entité est absente sans HEMS.

### Documentation

- README : ce que l'intégration retient de la console locale. On y trouve les limites du serveur, les seuils d'alarme mémoire (ceux de Zendure), le registre d'énergie et sa remontée toutes les 3 minutes, et la raison pour laquelle `Energy.ExportJson` n'est jamais appelée.
- README : avertissement sur la page `/energy`. Elle se rafraîchit toute seule toutes les 60 s et prive l'intégration d'une des deux connexions.
- `FEATURES.md` : état des fonctions envisagées, F7 (rattrapage d'historique) abandonnée et pourquoi.

Nécessite le firmware 3.x du module réseau (console locale). Le tableau de
bord de l'intégration affiche les nouvelles entités.
