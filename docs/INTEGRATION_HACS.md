# Intégration HACS — Zendure Local Pilot

> **État : bêta.** En service sur une SolarFlow 4000 MIX PRO avec un Shelly
> Pro 3EM en firmware 2.0.1. Les packages YAML restent pleinement pris en
> charge.
>
> **Pour installer, mettre à jour ou migrer, suis le guide pas à pas du
> README : [Option A — Intégration HACS](../README.md#option-a--intégration-hacs-recommandée).**
> Ce document en est la référence : ce que l'intégration expose, comment elle
> se comporte, et pourquoi.

## Pourquoi une intégration ?

Les packages YAML fonctionnent, mais ils demandent de copier des fichiers à la
main, de redémarrer Home Assistant, puis de personnaliser le tableau de bord
parce que les entités du Shelly portent un identifiant propre à chaque
appareil (`shellypro3em_a1b2c3…`).

L'intégration supprime ces trois corvées :

- installation et mise à jour par HACS ;
- configuration par formulaire, sans toucher à `configuration.yaml` ;
- **identifiants d'entités stables**, identiques chez tout le monde, donc un
  tableau de bord qui se colle tel quel. Le script `personnaliser.ps1`
  devient inutile.

Ce qui **ne change pas** : la régulation continue de tourner **dans le
Shelly**. L'intégration ne régule pas. Si Home Assistant s'arrête, ou si tu
désinstalles l'intégration, l'autoconsommation continue.

## Installation

Le guide pas à pas est dans le README :
[Option A — Intégration HACS](../README.md#option-a--intégration-hacs-recommandée)
(prérequis, HACS, formulaire, vérifications, tableau de bord, réglages, mises
à jour), avec la [migration depuis les packages YAML](../README.md#migrer-depuis-les-packages-yaml)
et le [dépannage](../README.md#dépannage-de-lintégration).

**Sans HACS** : copie `custom_components/zendure_local_pilot/` dans le dossier
`custom_components/` de ta configuration, redémarre, puis reprends le guide à
l'étape A4.

**L'intégration Shelly officielle** n'est pas nécessaire à la régulation :
l'intégration parle directement au Shelly. Si tu l'as déjà, garde-la : tes
compteurs d'énergie basés sur la pince (`…_em0_total_active_energy`, Tempo,
cumuls…) en dépendent. Les deux cohabitent ; certains réglages apparaissent
simplement en double (`select.shellypro3em_…_zendure_mode` et
`select.zendure_solarflow4000mix_mode` pilotent le même composant du Shelly).

### Tableau de bord généré

[`dashboard/dashboard_integration.yaml`](../dashboard/dashboard_integration.yaml)
est **généré** à partir du tableau de bord de la version YAML par
`tools/generer_dashboard_integration.py` : les deux restent identiques, aux
identifiants près, plus un bloc *Script du Shelly* propre à l'intégration. Ne
le modifie pas à la main : modifie la source puis relance le générateur. Les
tests vérifient qu'il est à jour et qu'il ne cite que des entités existantes.

## Mise à jour du script du Shelly

Le script de régulation est **embarqué dans l'intégration**. Une mise à jour
par HACS apporte donc aussi le nouveau script, et l'intégration le pousse sur
le Shelly :

- **automatiquement** (par défaut) : dès que l'intégration constate que le
  Shelly a une version plus ancienne. Une seule tentative par version : en
  cas d'échec, une alerte apparaît dans **Paramètres → Système →
  Réparations**, sans nouvelle tentative en boucle. Un script plus récent
  que celui de l'intégration n'est jamais rétrogradé ;
- **ou d'un clic** : l'entité `update.zendure_solarflow4000mix_script_shelly`
  apparaît dans **Paramètres → Mises à jour** avec un bouton *Installer*.

L'écriture est vérifiée par relecture complète. Tes réglages sont conservés :
ils vivent dans le KVS et les composants virtuels du Shelly, pas dans le code.
La régulation s'interrompt quelques secondes pendant l'écriture ; si elle
échouait, le script resterait arrêté et le repli à 0 W prendrait le relais.

⚠️ **Tu as modifié le script à la main** (profil triphasé, par exemple) ?
Désactive la mise à jour automatique dans les options de l'intégration
(**Configurer**), sinon ta modification sera remplacée.

Le **premier** déploiement du script reste à faire comme indiqué dans le
README (étape 3) : l'intégration a besoin d'un script existant pour savoir
où écrire.

## Surveiller et piloter le script du Shelly

Sans ouvrir l'interface du Shelly, l'intégration montre :

| Entité | Ce qu'elle dit |
|---|---|
| `sensor.…_script_etat` | *En marche*, *Arrêté* ou *En erreur* ; le message d'erreur du Shelly est en attribut |
| `binary_sensor.…_script_erreur` | problème signalé par le Shelly (plantage, mémoire, syntaxe…) |
| `binary_sensor.…_script_shelly` | script en marche |
| `sensor.…_script_cpu` | charge du script. **0 % alors que le script tourne en mode régulé = script tronqué** |
| `sensor.…_script_memoire`, `…_script_memoire_pic`, `…_script_memoire_libre` | mémoire du script |
| `sensor.…_script_version`, `update.…_script_shelly` | version installée, et mise à jour disponible |
| `sensor.…_shelly_demarrage`, `sensor.…_shelly_wifi_rssi` | dernier démarrage du Shelly, qualité de sa liaison |

Et deux boutons :

- **Relancer le script** : arrêt puis redémarrage, sans toucher au code.
  L'interruption est brève, la batterie garde sa consigne.
- **Redéployer le script** : réécrit le script embarqué, vérifié par
  relecture. À utiliser si le code du Shelly a été abîmé (collage tronqué
  dans l'éditeur web, par exemple).

Le tableau de bord les réunit dans l'onglet **Réglages**, bloc *Script du
Shelly*, avec une alerte rouge quand le script est en erreur.

## Automatisations

**Il n'y en a aucune à créer.** Celles de la version YAML sont intégrées au
code de l'intégration :

| Automatisation YAML | Dans l'intégration |
|---|---|
| Script du Shelly arrêté 30 s → batterie à 0 W | repli automatique du coordinateur |
| Bornes SOC : curseurs ↔ Zendure, dans les deux sens | les curseurs lisent et écrivent directement la batterie |
| Réglages avancés : HA ↔ KVS du Shelly | les entités lisent et écrivent directement le KVS |
| IP découverte par le script → HA | relue dans le KVS à chaque relevé |
| Capacité posée à la première installation | déduite des packs présents, en permanence |
| Estimation de la santé des packs | calculée à chaque relevé et sauvegardée |

Tes **propres** automatisations, elles, restent les tiennes. Si elles visent
des entités de la version YAML qui changent de domaine (`input_number.…`,
`script.zendure_…`, entités Shelly `shellypro3em_…_zendure_…`), remplace-les :

| Avant (YAML) | Après (intégration) |
|---|---|
| `select.shellypro3em_…_zendure_mode` | `select.zendure_solarflow4000mix_mode` |
| `number.shellypro3em_…_zendure_consigne_manuelle` | `number.zendure_solarflow4000mix_consigne_manuelle` |
| `input_number.zendure_solarflow4000mix_soc_min_consigne` | `number.zendure_solarflow4000mix_soc_min_consigne` |
| `script.zendure_solarflow4000mix_set_power` | action `zendure_local_pilot.set_power` |

Les options du mode sont les mêmes que dans le script : `arret`,
`autoconso`, `charge_seule`, `decharge_seule`, `manuel`.

## Formulaire de configuration

| Champ | Rôle |
|---|---|
| Adresse IP du Shelly | C'est le seul point d'entrée. L'adresse de la batterie est découverte via le script. Modifiable ensuite dans les options. |
| Nombre de packs | Détermine combien de jeux d'entités de pack sont créés. Les packs absents restent indisponibles. |
| Reprendre les entités de la version YAML | À cocher si tu viens des packages. Voir ci-dessous. |

Le **canal de la pince** n'est pas demandé : l'intégration reprend celui que
le script utilise déjà (clé `zendure_em`). Pour le changer, utilise l'entité
`select.zendure_solarflow4000mix_canal_em` (« Pince réseau lue »).

## Migration depuis les packages YAML

> **À lire avant de cliquer.** L'ordre des opérations décide de la
> conservation de ton historique.

Un identifiant d'entité ne peut appartenir qu'à une seule intégration à la
fois. Tant que les packages YAML sont chargés, c'est l'intégration `template`
qui détient `sensor.zendure_solarflow4000mix_soc`. Si l'intégration démarre
dans ces conditions, Home Assistant lui attribue
`sensor.zendure_solarflow4000mix_soc_2`, et ton historique reste accroché à
l'ancienne entité, qui ne se met plus à jour.

D'où l'ordre du [guide de migration](../README.md#migrer-depuis-les-packages-yaml) :
retirer **tous** les packages, redémarrer, **puis** ajouter l'intégration,
case de migration cochée.

L'intégration libère alors les anciennes entrées de registre **des seules
entités qu'elle reprend**, une seule fois, puis reprend les mêmes
identifiants. **L'historique et les statistiques long terme sont rangés
par identifiant d'entité : ils survivent.** Tes graphiques et ton tableau de
bord continuent comme si de rien n'était.

Si l'ordre n'a pas été respecté, une alerte de réparation apparaît dans
**Paramètres → Système → Réparations** et indique combien d'entités ont dû se
rabattre sur un suffixe `_2`. Retire alors le package restant, redémarre,
puis recharge l'intégration.

### Ce qui est perdu, et pourquoi

Les réglages étaient des `input_number`, `input_boolean` et `input_text` ;
ils deviennent des `number`, `switch` et `select`. **Le domaine change, donc
l'identifiant change** : `input_number.zendure_solarflow4000mix_soc_min_consigne`
devient `number.zendure_solarflow4000mix_soc_min_consigne`. Leur historique
n'est pas récupérable — c'est l'historique d'un curseur de réglage, sans grand
intérêt, mais autant le dire franchement.

En revanche, **toutes les mesures** de la version YAML (SOC, puissances,
températures, réseau, énergies, rendements, santé des packs, statistiques du
jour…) conservent leur identifiant et leur historique.

**Les compteurs reprennent là où ils en étaient.** À la première
installation, l'intégration lit la dernière valeur des compteurs d'énergie,
des capacités mesurées des packs (et de leurs repères), des rendements et de
la date de calibration, dans l'état courant ou à défaut dans l'historique.
Sans cela, un compteur d'énergie repartirait de zéro et le tableau Énergie
verrait une chute de plusieurs centaines de kWh. La santé des packs n'a pas
non plus à être réapprise. Les valeurs reprises sont listées dans le journal.

Seule exception : les compteurs **du jour** (PV du jour, commutations, temps
en zéro soutirage) repartent de zéro le jour de la migration.

Pense à mettre à jour tes automatisations qui référençaient ces aides, et à
remplacer les appels `script.zendure_solarflow4000mix_set_power` par le
service `zendure_local_pilot.set_power`.

## Ce que l'intégration expose

### Mesures

Toutes celles de la version YAML : SOC, puissance au point de livraison (lue
sur la pince que suit la régulation), puissances d'entrée et de sortie,
répartition du PV, puissance et état de la batterie, côté DC des packs,
tensions, températures, butée SOC, détail par pack, énergies disponible et
requise, temps de charge restant.

S'y ajoutent les grandeurs **à mémoire**, conservées d'un redémarrage à
l'autre :

| Famille | Entités |
|---|---|
| Énergie | `energie_chargee`, `energie_dechargee`, `energie_pv`, `pv_jour`, `pack_N_energie_dc` |
| Rendements | `rendement_global`, `rendement_charge`, `rendement_decharge`, `efficacite_*` (instantané et moyenne 7 jours) |
| Santé des packs | `pack_N_capacite_estimee`, `pack_N_sante`, `sante_min`, `mesure_sante_progression` |
| Statistiques du jour | `commutations_charge_jour`, `commutations_decharge_jour`, `commutations_jour`, `bascules_relais_jour`, `zero_soutirage_jour` |

**Commutations ou bascules ?** `commutations_jour` compte chaque **reprise**
de charge ou de décharge, y compris depuis le repos : repos → charge → repos
→ charge font 2 commutations sans que le relais bouge. `bascules_relais_jour`
ne compte que les **changements de sens du relais** charge ↔ décharge
(`acMode`) : c'est lui qui renseigne sur l'usure du relais.
| Calibration | `calibration`, `derniere_calibration`, `jours_depuis_calibration` |

Sur les batteries dont le module réseau est en firmware 3.x, l'intégration lit
aussi la **console locale** de la batterie (`POST /rpc`), une fois par
minute :

| Famille | Entités |
|---|---|
| Compteurs tenus par la batterie | `compteur_charge_reseau`, `compteur_sortie_maison`, `compteur_pv`, `compteur_sortie_secours` (kWh, pour le tableau Énergie) |
| Qui pilote ? | `hems` (état, planning et compteur en attributs), `hems_actif`, `mode_local`, `esclave_powerhub` |
| Diagnostic | `firmware` (versions des modules), `batterie_demarrage`, `batterie_uptime`, `shelly_uptime`, `sens_autorises`, `connexion_reseau` (Ethernet ou Wi-Fi), `cloud_zendure`, `mqtt_ha`, `mise_a_jour_batterie`, `compteur_hems` (compteur lu par le HEMS : marque, IP, puissances par phase en attributs) |
| Mémoire du module réseau | `memoire_libre` (détail TLS, DMA et arène en attributs), `dma_libre`, `binary_sensor.…_memoire_critique` |
| Redémarrages | `redemarrages_jour` (total, dernier, écart médian en attributs), `phase_demarrage` |
| Registre d'énergie | `binary_sensor.…_plan_energie_actif` (raison brute et en clair), `registre_en_attente`, `registre_reculs` |
| Passeport batterie, par pack | `pack_1_passeport` (état et toutes les valeurs en attributs), `pack_1_cycles`, `pack_1_energie_echangee`, `pack_1_degradation`, `pack_1_capacite_nominale_bms` (Ah), `pack_1_capacite_restante_bms` (kWh) |
| Limites du produit | `produit_charge_max`, `produit_decharge_max`, `produit_sortie_min` (entrées PV, prises de secours, RS485, Ethernet en attributs) |
| Configuration | `select.…_mode_connexion` (cloud ou local), `switch.…_rapport_securite` (mode local seulement), `button.…_redemarrer_batterie` |

**Passeport batterie.** Ce sont les valeurs que le BMS fournit lui-même :
cycles, énergie échangée depuis la mise en service, capacités nominale et
restante, perte de capacité. L'intégration ne les recalcule pas. Elle les
vérifie avant de les afficher : SOC du passeport contre SOC du pack,
Ah × V contre kWh, capacité contre celle connue pour ce modèle de pack,
température contre celle du pack, cycles contre énergie échangée. Si une
vérification échoue, `pack_1_passeport` passe à « Incohérent », les
anomalies sont listées en attribut et les autres capteurs du passeport
deviennent indisponibles. Le BMS vide le passeport à chaque démarrage de la
batterie et ne le renvoie qu'au bout d'un moment (« En attente du BMS ») :
l'intégration garde entre-temps le dernier relevé complet (attribut `a_jour`
à false). Les champs de rendement du passeport, contradictoires sur le BMS
1.0.51, ne sont pas repris.

Deux contrôles restent visibles même sans passeport complet. `coherence`
signale un passeport **retourné mais non alimenté** : les packs et les
43 champs du passeport sont là, mais les constantes d'usine (capacité,
énergie et tension nominales, durée de vie en cycles), qui ne peuvent pas
valoir 0 sur une batterie en service, sont toutes à 0. Il signale aussi,
plus rarement, des packs annoncés par le rapport que `Device.GetPack` ne
retourne pas, ou des packs sans aucun champ de passeport (non pris en
charge). Il ne dit rien pendant les 15 minutes qui suivent un démarrage de
la batterie : le BMS vide alors le passeport et ne le redonne qu'au bout
d'un moment, c'est l'état normal. `vide_depuis_min` dit depuis combien de
minutes le passeport est non alimenté. Si le pack disparaît de la réponse,
la durée repart de zéro à son retour : elle ne couvre jamais une absence.

Pour un ticket chez le fabricant : *Paramètres → Appareils et services →
Zendure Local Pilot → ⋮ → Télécharger les diagnostics*. Le bloc
`ticket_passeport`, en anglais, reprend les versions des firmwares, le
dernier démarrage, depuis quand les constantes d'usine sont à 0 et la liste
des champs concernés. Il ne contient ni numéro de série ni adresse : ajoute
le numéro de série toi-même dans le ticket.

**Mémoire critique.** Les seuils sont ceux de la console Zendure elle-même,
repris tels quels : plus grand bloc de l'arène TLS sous 18 Ko (arène
active), au moins un repli hors de l'arène (`arenaFallback` > 0), mémoire
DMA libre sous 16 Ko (0 est traité comme une valeur absente). Le capteur
passe à « Problème » dès qu'une des trois est levée ; l'attribut dit laquelle.

**Redémarrages.** Entre deux lectures de l'uptime, l'intégration compare
ce qu'il a avancé au temps réellement écoulé, mesuré par l'horloge
monotone du système : s'il a avancé de 30 s de moins, la batterie a
redémarré. Tous sont comptés, pas seulement ceux qui rendent la batterie
indisponible dans Home Assistant. Les 200 derniers sont gardés. L'heure de
Home Assistant n'entre pas dans la détection : un saut d'horloge
(synchronisation NTP d'une machine sans horloge sauvegardée, heure
corrigée) ne fabrique aucun redémarrage. Seule la première lecture après un
démarrage de Home Assistant se fonde sur l'heure, faute d'autre repère :
c'est ce qui permet de voir un redémarrage survenu pendant l'arrêt.

L'instant d'un redémarrage est l'heure d'arrivée de la réponse moins
l'uptime. La batterie a mesuré son uptime pendant la requête : le vrai
démarrage se situe entre cet instant moins la durée de la requête (et 1 s
de troncature) et cet instant. Cette durée est gardée avec chaque
redémarrage. L'instant retenu est celui de la première détection, puis il
est figé.

`phase_demarrage` place le dernier redémarrage détecté dans un cycle de
180 s. Il reste indisponible tant qu'aucun n'a été vu : le démarrage en
cours à l'installation sert de référence et n'est pas compté. Sur un
historique, des redémarrages spontanés qui tomberaient régulièrement sur
une même phase pointeraient vers une minuterie interne, alors qu'un
redémarrage provoqué (bouton, application) n'a pas de raison d'y tomber.
Attributs :

- `ecart_a_la_mediane_s` compare la phase aux 20 redémarrages précédents ;
- `duree_requete_s` est l'incertitude de la phase : la durée de la requête
  qui a détecté le redémarrage ;
- `sauts_horloge_dans_la_comparaison` compte les sauts de l'heure de Home
  Assistant entre ces redémarrages. S'il n'est pas nul, les instants
  comparés ne sont pas sur le même référentiel, et un écart de phase peut
  venir de l'horloge de Home Assistant plutôt que de la batterie.

Deux limites du compte :

- **Deux redémarrages à moins de 30 s l'un de l'autre n'en font qu'un.**
  Les écarts relevés jusqu'ici sont bien plus longs. Pour qu'un
  resserrement ne passe pas inaperçu, l'attribut `intervalles_sous_60s` de
  `redemarrages_jour` liste les intervalles détectés sous 60 s : s'il se
  remplit, le compte risque d'être sous-estimé.
- **Au plus un redémarrage est compté entre deux lectures de l'uptime**
  (une par minute). Si Home Assistant est arrêté deux heures, cinq
  redémarrages pendant ce temps n'en font qu'un. Et si l'heure saute
  pendant cet arrêt, la première lecture au retour peut se tromper.

La tolérance de 30 s n'est pas tirée d'une mesure. Pour qu'elle puisse
l'être, `redemarrages_jour` expose deux mesures distinctes, chacune avec
ses cinq plus grandes valeurs et son nombre de mesures :

- la **latence** (`latence_s`, `latences_plus_longues_s`,
  `latence_mesures`) : durée des requêtes `Sys.GetStatus` ;
- la **variation** (`variation_instant_max_s`,
  `variations_instant_plus_grandes_s`, `variation_mesures`) : écart entre
  deux instants de démarrage recalculés successivement sans redémarrage
  (lectures à moins de 10 min d'intervalle, dans la même session de Home
  Assistant). La lecture étant horodatée à l'arrivée de la réponse, il ne
  devrait rester que la troncature de l'uptime (1 s). Une variation
  durablement plus grande serait un autre phénomène.

Cinq valeurs plutôt qu'une : un vrai redémarrage fusionné apparaîtrait dans
la variation comme une valeur isolée, loin des autres, au lieu de gonfler
un maximum unique.

Pourquoi la variation dit quelque chose : la batterie mesure son uptime à
un moment de la requête. L'attente *avant* cette mesure disparaît de la
variation, puisque la lecture est datée à l'arrivée ; seule l'attente
*après* la mesure y reste. Une variation durablement au-dessus de 1 s
signifie donc que la batterie tarde à répondre après avoir mesuré : c'est
un comportement du firmware, pas un défaut de la mesure.

`sauts_horloge` liste les sauts de l'heure de Home Assistant détectés,
avec leur ampleur. **Un démarrage à froid d'un Raspberry Pi sans pile RTC
produit un saut à chaque fois** : le Pi repart avec une heure périmée, que
NTP corrige dans les secondes qui suivent. Ce n'est pas une anomalie. Un
simple redémarrage de Home Assistant, lui, conserve l'heure.

**Registre d'énergie.** `plan_energie_actif` reprend `planRunning`, avec en
attributs la raison telle que la batterie la donne (`raison`) et en clair
(`raison_libelle`) : `waiting_time` (pas encore d'heure fiable),
`plan_not_started`, `waiting_data` (le registre attend les données de la
carte principale), `ledger_not_ready`, `energy_disabled`.
`registre_en_attente` compte les lots pas encore envoyés au cloud : un
arriéré qui grossit signale un envoi bloqué.

`registre_reculs` compte les cumuls du registre qui ont reculé d'une lecture
à l'autre (la console Zendure les marque « NEGATIVE »). Chaque recul est
relevé tel quel : canal, avant, après, ampleur, retombée à zéro ou non,
registre prêt ou non, séquence avant et après. L'intégration ne tranche pas
entre une corruption (léger recul) et une remise à zéro : c'est aux données
de le dire. Les 50 derniers sont gardés, les 10 plus récents en attribut.

**Sens autorisés** (`faultLevel`) : charge et décharge, charge seule,
décharge seule ou bloquée. Ce n'est pas un défaut : une batterie saine
arrivée à son SOC minimum est en « Charge seule ».

Changer le mode de connexion ou le rapport de sécurité **redémarre la
batterie** (environ une minute). En mode local, l'application Zendure ne la
pilote plus à distance.

**Redémarrer la batterie** : le firmware n'a pas de commande de redémarrage.
Le bouton relit la configuration MQTT vers Home Assistant de la batterie et la
lui renvoie sans rien changer, ce qui la fait toujours redémarrer. Elle est
injoignable une dizaine de secondes. Le bouton
refuse d'agir si cette configuration ne peut pas être relue en entier, pour ne
pas l'abîmer.

⚠️ Seul le **module réseau** redémarre. Ça ne suffit **pas** pour sortir la
batterie du contrôle d'un PowerHub. Vérifié : RS485 débranché et `slaveAddr`
remis à 0, la batterie n'exécutait toujours aucune consigne après ce
redémarrage. Elle obéissait 10 s après un **redémarrage depuis l'application
Zendure**, qui reste nécessaire dans ce cas.

Sur un firmware plus ancien, ces entités restent indisponibles. Tout est
regroupé dans la section **Batterie (console locale)** de la vue Réglages du
tableau de bord ; une alerte apparaît dans la vue Zendure quand le HEMS ou le
PowerHub tient la batterie à la place du script.

La santé est estimée comme dans la version YAML : énergie DC échangée
rapportée à au moins 25 points de SOC, filtre de plausibilité (40 à 130 % du
nominal), lissage 70/30. Voir le [README](../README.md#état-de-santé-des-batteries).

Les entités portent le modèle réel dans leur **nom affiché** (« Zendure
SolarFlow 2400 AC+ SOC »), mais leur **identifiant reste
`zendure_solarflow4000mix_…`** quel que soit le modèle. Ce n'est pas une
étourderie : c'est ce qui permet à un même tableau de bord de fonctionner chez
tout le monde, et aux installations venues du YAML de garder leur historique.

### Réglages

| Domaine | Entités |
|---|---|
| `select` | Mode de régulation, injection PV, mode secours, pince lue, mode de connexion de la batterie |
| `number` | Bornes SOC, plafonds onduleur, marges de charge et de décharge, consigne manuelle, délai de veille, réglages fins |
| `switch` | Régulation (démarre ou arrête le script du Shelly) ; rapport de sécurité du mode local ; *Afficher l'aide* et *Afficher le PV* (préférences du tableau de bord) |
| `binary_sensor` | Script en marche, veille, erreur, liaison batterie, réseau connecté, zéro soutirage, HEMS actif, mode local, esclave du PowerHub |

Les réglages fins de la régulation (gain, zone morte, hystérésis, délai et
seuil de bascule, lissage…) sont rangés dans la catégorie *Configuration* de
l'appareil et dans l'onglet Réglages du tableau de bord. Ne les modifie que si
tu sais ce que tu fais.

### Services

| Service | Rôle |
|---|---|
| `zendure_local_pilot.set_power` | Consigne de puissance, bornée par les curseurs *Décharge maximale* / *Charge maximale* |
| `zendure_local_pilot.set_limits` | Plafonds de décharge et de charge |
| `zendure_local_pilot.set_soc` | Bornes de charge, échelle du firmware détectée |
| `zendure_local_pilot.write_properties` | Écriture brute de propriétés zenSDK |
| `zendure_local_pilot.redeploy_script` | Redéploiement du script du Shelly, sans troncature ; sans chemin, pousse le script embarqué |
| `zendure_local_pilot.reset_health` | Réinitialise l'estimation de santé des packs |
| `zendure_local_pilot.set_local_mode` | Mode `cloud` ou `local` de la batterie, qui redémarre pour l'appliquer |
| `zendure_local_pilot.set_control` | Sens et limites de puissance par la console, refus explicite si le PowerHub tient la batterie |
| `zendure_local_pilot.call_rpc` | Appel brut à la console locale, avec sa réponse |
| `zendure_local_pilot.restart_battery` | Redémarre la batterie, comme le bouton *Redémarrer la batterie* |

Les quatre derniers passent par la console locale de la batterie (firmware
3.x du module réseau). Attention : `call_rpc` permet aussi d'appeler des
méthodes qui redémarrent la batterie (`Wifi.SetConfig`, `Mqtt.SetConfig`,
`HA.Mqtt.SetConfig`).

## Deux comportements à connaître

**Arrêter la régulation remet la batterie au repos.** Sans cela, elle
conserverait sa dernière consigne et continuerait d'injecter ou de tirer
indéfiniment.

**Un script du Shelly arrêté depuis 30 s remet aussi la batterie à 0 W**,
même sans action de ta part (plantage, mise à jour du firmware, « Run on
startup » oublié). C'est le repli de sécurité de l'automatisation de la
version YAML ; il est signalé dans le journal.

**Un appareil « Zendure SolarFlow » vide ?** Les versions antérieures à
1.5.1 le créaient quand Home Assistant démarrait sans réponse de la batterie.
Il est sans effet : supprime-le depuis sa page (⋮ → *Supprimer*). Depuis la
1.5.1, l'intégration retient le numéro de série et ne le recrée plus.

**Une batterie muette ne fait pas tout disparaître.** Les entités issues du
Shelly restent lisibles et modifiables : c'est justement le moment où l'on
veut pouvoir brider la régulation. Seules les entités de la batterie
deviennent indisponibles.

## Limites connues

- Non testée sur une installation réelle à ce jour.
- Les compteurs d'énergie sont calculés à partir des relevés toutes les 5 s
  et sauvegardés toutes les minutes : une coupure brutale de Home Assistant
  perd au plus une minute de cumul. Un trou de plus de 2 minutes (HA arrêté,
  batterie muette) n'est pas intégré plutôt que d'inventer de l'énergie.
- Les composants virtuels doivent exister sur le Shelly ; ils sont créés par
  le script.
- La Hyper 2000 reste incompatible : elle n'expose pas le zenSDK.

## Signaler un problème

[Ouvrir une issue](https://github.com/zarzak12/zendure-local-pilot/issues) en
joignant la sortie de `curl -s http://IP_BATTERIE/properties/report` et les
journaux de Home Assistant filtrés sur `zendure_local_pilot`.
