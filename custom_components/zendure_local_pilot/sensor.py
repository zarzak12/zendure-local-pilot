"""Capteurs issus du rapport de la batterie."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EntityCategory,
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfInformation,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .calculs import (
    CYCLE_GRILLE_S,
    SEUIL_DMA_ZENDURE,
    capacite_pack,
    capacite_totale,
    echelle_soc,
    efficacite_charge,
    efficacite_decharge,
    nom_marque_compteur,
    nom_modele,
    phase_cycle,
    puissance_batterie_nette,
    puissance_dc_packs,
    pv_vers_batterie,
    pv_vers_maison,
)
from .const import CONF_NB_PACKS, DEFAUT_NB_PACKS, DOMAIN
from .coordinator import CoordinateurZendure, Donnees
from .diagnostic import (
    SENS_AUTORISES,
    coherence_packs,
    passeport_rempli,
    resume_passeport,
    verifier_passeport,
)
from .entity import EntiteZendure
from .memoire import NB_PACKS_MAX, Memoire

MESURE = SensorStateClass.MEASUREMENT


def _i(source: dict[str, Any], cle: str, defaut: int = 0) -> int:
    """Lecture entière tolérante : un champ absent n'est pas une erreur.

    Les modèles n'exposent pas tous les mêmes champs — le SolarFlow 2400 AC
    n'a pas d'entrée photovoltaïque, les propriétés hors-réseau sont réservées
    à certains modèles. Mieux vaut une valeur neutre qu'une entité en erreur.
    """
    try:
        return int(source.get(cle, defaut) or 0)
    except (TypeError, ValueError):
        return defaut


def _entier_lu(valeur: Any) -> bool:
    """Un nombre réellement présent dans une réponse (pas un booléen)."""
    return isinstance(valeur, (int, float)) and not isinstance(valeur, bool)


def _dixiemes_kelvin(valeur: int) -> float:
    """Les températures arrivent en dixièmes de kelvin (2931 = 20,0 °C)."""
    return round((valeur - 2731) / 10, 1)


@dataclass(frozen=True, kw_only=True)
class DescriptionCapteur(SensorEntityDescription):
    """Description enrichie d'une fonction de lecture."""

    valeur: Callable[[Donnees], Any]
    present: Callable[[Donnees], bool] = lambda d: True
    # Mesure issue du Shelly : reste disponible si la batterie ne répond plus.
    shelly: bool = False
    attributs: Callable[[Donnees], dict[str, Any]] | None = None


def _direct(suffixe: str, nom: str, propriete: str, **kwargs) -> DescriptionCapteur:
    return DescriptionCapteur(
        key=suffixe,
        name=nom,
        valeur=lambda d, p=propriete: _i(d.proprietes, p),
        **kwargs,
    )


_W = {"native_unit_of_measurement": UnitOfPower.WATT,
      "device_class": SensorDeviceClass.POWER, "state_class": MESURE}


def _memo(suffixe: str, nom: str, lire: Callable[[Memoire], Any], **kwargs) -> DescriptionCapteur:
    """Capteur lu dans la mémoire ; indisponible tant qu'il n'a pas de valeur."""
    return DescriptionCapteur(
        key=suffixe, name=nom,
        valeur=lambda d: lire(d.memoire),
        present=lambda d: d.memoire is not None and lire(d.memoire) is not None,
        **kwargs,
    )


def _cumul(suffixe: str, nom: str, lire: Callable[[Memoire], float], **kwargs) -> DescriptionCapteur:
    """Compteur d'énergie en kWh. « total » comme la version YAML, dont il
    reprend la valeur : les statistiques long terme se poursuivent sans saut."""
    options = {"native_unit_of_measurement": UnitOfEnergy.KILO_WATT_HOUR,
               "device_class": SensorDeviceClass.ENERGY,
               "state_class": SensorStateClass.TOTAL, **kwargs}
    return _memo(suffixe, nom, lambda m: round(lire(m), 3), **options)


def etat_script(script: dict[str, Any] | None) -> str | None:
    """État lisible du script, d'après Script.GetStatus."""
    if script is None:
        return None
    if script.get("errors"):
        return "En erreur"
    return "En marche" if script.get("running") else "Arrêté"


def demarrage_shelly(shelly: dict[str, Any], maintenant: datetime) -> datetime | None:
    """Instant de démarrage du Shelly, arrondi à la minute.

    Recalculé à chaque relevé à partir de l'uptime : sans arrondi, quelques
    centaines de millisecondes d'écart feraient changer l'état à chaque fois.
    """
    uptime = (shelly.get("sys") or {}).get("uptime")
    if not isinstance(uptime, (int, float)):
        return None
    return (maintenant - timedelta(seconds=uptime)).replace(second=0, microsecond=0)


def _diag_script(suffixe: str, nom: str, champ: str, unite: str | None,
                 classe: SensorDeviceClass | None, icone: str) -> DescriptionCapteur:
    """Grandeur de Script.GetStatus, rangée dans le diagnostic."""
    return DescriptionCapteur(
        key=suffixe, name=nom, icon=icone,
        native_unit_of_measurement=unite, device_class=classe, state_class=MESURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=lambda d: d.script[champ],
        present=lambda d: isinstance((d.script or {}).get(champ), (int, float)),
        shelly=True,
    )


# ---- Console locale (POST /rpc) ----

def compteur_console(d: Donnees, *canaux: str) -> float | None:
    """Somme de compteurs d'Energy.GetLedger, en kWh.

    La batterie tient ces cumuls elle-même, sur toute sa durée de vie, en
    watts-minutes (chaînes de caractères : ils dépassent 2^32 en W·ms). Plus
    justes que notre intégration de la puissance toutes les 5 s, et sans trou
    quand Home Assistant est arrêté.
    """
    registre = d.rpc("Energy.GetLedger")
    if not registre.get("ready"):
        return None
    par_nom = {c.get("name"): c for c in registre.get("channels") or [] if isinstance(c, dict)}
    if not any(nom in par_nom for nom in canaux):
        return None
    total = 0
    for nom in canaux:
        try:
            total += int((par_nom.get(nom) or {}).get("wattMinutes") or 0)
        except (TypeError, ValueError):
            return None
    return round(total / 60000, 3)


def _compteur(suffixe: str, nom: str, *canaux: str) -> DescriptionCapteur:
    return DescriptionCapteur(
        key=suffixe, name=nom,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        valeur=lambda d: compteur_console(d, *canaux),
        present=lambda d: compteur_console(d, *canaux) is not None,
    )


# hems_sys_state_t : l'indice EST la valeur (le 4 est une valeur retirée que
# le firmware synthétise encore), d'après le code de la console officielle.
ETATS_HEMS = {
    0: "Hors HEMS",
    1: "Piloté par le cloud",
    2: "Esclave, sans pilotage",
    3: "Maître, compteur (surplus)",
    4: "Maître, compteur (charge seule)",
    5: "Maître, planning (charge)",
    6: "Maître, planning (décharge)",
}

COMPTEURS_HEMS = {
    1: "Prise Zendure", 9: "Zendure 3CT", 12: "Shelly (CT2)", 13: "Shelly (CT1)",
    20: "everHome", 25: "Zendure Reader", 32: "HomeWizard P1",
}

ACTIONS_PLANNING = {0: "veille", 1: "charge", 2: "décharge", 3: "charge seule"}


def etat_hems(d: Donnees) -> str | None:
    """État du HEMS, comme la console officielle le présente.

    sysState seul ne suffit pas : hors HEMS (running à false), il varie au fil
    des redémarrages et des reconnexions (0, 1 ou 2 relevés le 17/12/2026,
    sans groupe, rôle « unknown »). La console affiche alors le rôle « NONE »
    quel que soit sysState : on fait de même. La valeur brute reste en attribut.
    """
    statut = d.rpc("HEMS.GetLcnStatus")
    if "sysState" not in statut:
        return None
    if statut.get("running") is False:
        return ETATS_HEMS[0]
    try:
        n = int(statut["sysState"])
    except (TypeError, ValueError):
        return None
    return ETATS_HEMS.get(n, f"Inconnu ({n})")


def attributs_hems(d: Donnees) -> dict[str, Any]:
    statut, topo = d.rpc("HEMS.GetLcnStatus"), d.rpc("HEMS.GetLcnTopology")
    taches = []
    for t in topo.get("tasks") or []:
        if not isinstance(t, dict):
            continue
        try:
            debut = datetime.fromtimestamp(int(t.get("startTs")), timezone.utc)
            fin = debut + timedelta(seconds=int(t.get("duration") or 0))
        except (TypeError, ValueError, OSError):
            continue
        taches.append({
            "debut": debut.isoformat(), "fin": fin.isoformat(),
            "action": ACTIONS_PLANNING.get(t.get("actionMode"), t.get("actionMode")),
            "puissance": t.get("actionValue"), "soc_limite": t.get("socLimit"),
            "repete": bool(t.get("isRepeat")),
        })
    try:
        marque = int(topo.get("brand") or 0)
    except (TypeError, ValueError):
        marque = 0
    return {
        "en_marche": statut.get("running"),
        "etat_systeme": statut.get("sysState"),
        "role": statut.get("role") or topo.get("role"),
        "pilotage_local": statut.get("lcnState"),
        "pilotage_cloud": statut.get("cloudCtrl"),
        "powerhub": statut.get("hubPresent"),
        "appareils_en_ligne": topo.get("onlineCount"),
        "appareils": topo.get("energyCount"),
        "compteur": COMPTEURS_HEMS.get(marque) if marque else None,
        "compteur_puissance": topo.get("totalPower") if marque else None,
        "planning": taches,
    }


def version_module(n: Any) -> str | None:
    """Version 16 bits → « x.y.z » (4 bits, 4 bits, 8 bits). 0 et 0xFFFF
    désignent un module absent : la batterie déclare tous les BMS possibles."""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return None
    if n <= 0 or n == 0xFFFF:
        return None
    return f"{(n >> 12) & 0xF}.{(n >> 8) & 0xF}.{n & 0xFF}"


def versions_modules(d: Donnees) -> dict[str, str]:
    versions = {}
    for m in d.rpc("Device.GetVer").get("modules") or []:
        if isinstance(m, dict) and (v := version_module(m.get("version"))):
            versions[str(m.get("module"))] = v
    return versions


def demarrage_batterie(d: Donnees) -> datetime | None:
    """Dernier démarrage de la batterie, d'après l'uptime de Sys.GetStatus.

    Arrondi à la minute : recalculé à chaque lecture, il bougerait sinon de
    quelques secondes à chaque fois. Utile pour vérifier qu'un redémarrage
    demandé a bien eu lieu, ou pour repérer une mise à jour de firmware.
    """
    uptime = d.rpc("Sys.GetStatus").get("uptimeS")
    lu_a = d.console_lue_a.get("Sys.GetStatus")
    if not isinstance(uptime, (int, float)) or lu_a is None:
        return None
    instant = datetime.fromtimestamp(lu_a - uptime, timezone.utc)
    return instant.replace(second=0, microsecond=0)


def depuis_demarrage_s(d: Donnees, maintenant: float | None = None) -> float | None:
    """Temps écoulé depuis le dernier démarrage de la batterie (s), d'après
    la dernière lecture de l'uptime. None si inconnu."""
    uptime = d.rpc("Sys.GetStatus").get("uptimeS")
    lu_a = d.console_lue_a.get("Sys.GetStatus")
    if isinstance(uptime, bool) or not isinstance(uptime, (int, float)) or lu_a is None:
        return None
    if maintenant is None:
        maintenant = datetime.now(timezone.utc).timestamp()
    return max(maintenant - lu_a, 0) + uptime


def dernier_redemarrage(d: Donnees) -> float | None:
    """Instant du dernier redémarrage détecté (horodatage Unix, au dixième).

    Figé à sa première détection par la mémoire : jamais recalculé à partir
    de lecture − uptime, qui oscille d'une à deux secondes d'un sondage à
    l'autre. Le démarrage de référence (premier connu, non compté) n'y
    figure pas : None tant qu'aucun redémarrage n'a été vu.
    """
    if d.memoire is None or not d.memoire.redemarrages:
        return None
    return d.memoire.redemarrages[-1]


def phase_demarrage(d: Donnees) -> int | None:
    instant = dernier_redemarrage(d)
    return None if instant is None else phase_cycle(instant)


def ecart_phase_mediane(d: Donnees, nombre: int = 20) -> int | None:
    """Écart (s) entre la phase du dernier redémarrage et la phase médiane
    des `nombre` redémarrages précédents, sur le cercle de 180 s (−89 à +90).

    Proche de 0 : le démarrage tombe sur la grille habituelle. Un écart qui
    se maintient après un saut : la minuterie a été réancrée.
    """
    phase = phase_demarrage(d)
    if phase is None:
        return None
    demi = CYCLE_GRILLE_S // 2
    ecarts = sorted(
        (phase_cycle(t) - phase + demi) % CYCLE_GRILLE_S - demi
        for t in d.memoire.redemarrages[-nombre - 1:-1]
    )
    if not ecarts:
        return None
    return -ecarts[len(ecarts) // 2]


def attributs_phase(d: Donnees, nombre: int = 20) -> dict[str, Any]:
    instant = dernier_redemarrage(d)
    if instant is None:
        return {}
    m = d.memoire
    duree = m.redemarrages_duree_s[-1] if m.redemarrages_duree_s else None
    precedents = m.redemarrages[-nombre - 1:-1]
    return {
        "cycle_s": CYCLE_GRILLE_S,
        "instant": datetime.fromtimestamp(instant, timezone.utc).isoformat(),
        # Le vrai démarrage est entre (instant − durée − 1 s) et l'instant :
        # l'incertitude de la phase, explicite. None : durée inconnue.
        "duree_requete_s": duree,
        "ecart_a_la_mediane_s": ecart_phase_mediane(d, nombre),
        # Sauts de l'heure murale entre le plus ancien des redémarrages
        # comparés et celui-ci : non nul, la médiane mêle deux référentiels
        # et l'écart peut venir de l'horloge de Home Assistant, pas de la
        # batterie.
        "sauts_horloge_dans_la_comparaison":
            m.sauts_horloge_entre(min(precedents), instant) if precedents else 0,
    }


def attributs_reculs(m: Memoire | None) -> dict[str, Any]:
    """Les 10 derniers reculs, horodatés, tels que relevés."""
    if m is None:
        return {}
    return {
        "derniers": [
            {**r, "instant": datetime.fromtimestamp(r["instant"], timezone.utc).isoformat()}
            for r in m.reculs_registre[-10:]
        ],
        "dont_a_zero": sum(1 for r in m.reculs_registre if r.get("a_zero")),
    }


def attributs_redemarrages(m: Memoire | None) -> dict[str, Any]:
    if m is None:
        return {}
    return {
        "dernier": datetime.fromtimestamp(m.redemarrages[-1], timezone.utc).isoformat()
        if m.redemarrages else None,
        "depuis_installation": m.redemarrages_total,
        "ecart_median_min": m.ecart_median_redemarrages(),
        # Intervalles détectés sous 60 s (en s) : sous 30 s, deux redémarrages
        # sont fusionnés. Une liste qui se remplit dit que le compte risque
        # d'être sous-estimé.
        "intervalles_sous_60s": m.intervalles_courts(),
        # Variation : les cinq plus grands écarts entre deux instants de
        # démarrage recalculés successifs sans redémarrage, et le nombre de
        # comparaisons. Une valeur isolée loin des autres trahit un
        # redémarrage fusionné plutôt que du bruit. À comparer aux 30 s.
        "variation_instant_max_s": m.variation_max_s,
        "variations_instant_plus_grandes_s": list(m.variations_max),
        "variation_mesures": m.variation_mesures,
        # Latence : durée des requêtes Sys.GetStatus (la dernière, les cinq
        # plus longues, le nombre de mesures).
        "latence_s": m.derniere_latence_s,
        "latences_plus_longues_s": list(m.latences_max),
        "latence_mesures": m.latence_mesures,
        # Sauts de l'heure de Home Assistant (NTP, correction manuelle) : les
        # instants de part et d'autre ne sont pas sur le même référentiel.
        "sauts_horloge": [
            {**s, "instant": datetime.fromtimestamp(s["instant"], timezone.utc).isoformat()}
            for s in m.sauts_horloge[-10:]
        ],
        "sauts_horloge_total": m.sauts_horloge_total,
    }


def compteur_hems(d: Donnees) -> str | None:
    """Compteur que lit le HEMS, sous son nom lisible (None : aucun)."""
    marque = d.rpc("HEMS.GetLcnTopology").get("brand")
    nom = nom_marque_compteur(marque)
    if nom is None:
        return None
    return COMPTEURS_HEMS.get(int(marque), nom)


def attributs_compteur_hems(d: Donnees) -> dict[str, Any]:
    topo = d.rpc("HEMS.GetLcnTopology")
    return {
        "marque_firmware": nom_marque_compteur(topo.get("brand")),
        "ip": topo.get("meterIp"),
        "periode_ms": topo.get("pollMs"),
        "phase_a": topo.get("aPower"),
        "phase_b": topo.get("bPower"),
        "phase_c": topo.get("cPower"),
        "total": topo.get("totalPower"),
    }


def connexion_reseau(d: Donnees) -> str | None:
    info = d.rpc("Device.GetInfo")
    if not info:
        return None
    if info.get("ethGotIp"):
        return "Ethernet"
    if info.get("ip") and info.get("ip") != "0.0.0.0":
        return "Wi-Fi"
    return "Aucune"


def uptime_batterie(d: Donnees) -> int | None:
    """Temps écoulé depuis le démarrage de la batterie, en minutes, tel que
    lu (Sys.GetStatus, toutes les minutes)."""
    uptime = d.rpc("Sys.GetStatus").get("uptimeS")
    if not isinstance(uptime, (int, float)) or isinstance(uptime, bool):
        return None
    return int(uptime // 60)


def uptime_shelly(d: Donnees) -> int | None:
    uptime = (d.shelly.get("sys") or {}).get("uptime")
    if not isinstance(uptime, (int, float)) or isinstance(uptime, bool):
        return None
    return int(uptime // 60)


def sens_autorises(d: Donnees) -> str | None:
    niveau = d.proprietes.get("faultLevel")
    if niveau is None:
        return None
    try:
        n = int(niveau)
    except (TypeError, ValueError):
        return None
    return SENS_AUTORISES.get(n, f"Inconnu ({n})")


def limites_produit(d: Donnees) -> dict[str, Any]:
    return d.rpc("Sys.GetZenconfig").get("config") or {}


def _limite_produit(suffixe: str, nom: str, cle: str, **kwargs) -> DescriptionCapteur:
    """Limite du produit fixée à la compilation du firmware (Sys.GetZenconfig)."""
    return DescriptionCapteur(
        key=suffixe, name=nom, icon="mdi:information-outline",
        native_unit_of_measurement=UnitOfPower.WATT, device_class=SensorDeviceClass.POWER,
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=lambda d: limites_produit(d)[cle],
        present=lambda d: isinstance(limites_produit(d).get(cle), int),
        **kwargs,
    )


# ---- Passeport batterie (Device.GetPack), valeurs du BMS vérifiées ----

def passeport_pack(d: Donnees, i: int) -> dict[str, Any] | None:
    """Dernier passeport complet du i-ème pack du rapport, s'il y en a un."""
    if len(d.packs) <= i or not d.packs[i].get("sn"):
        return None
    return d.passeports.get(str(d.packs[i]["sn"]))


def anomalies_passeport(d: Donnees, i: int) -> list[str] | None:
    passeport = passeport_pack(d, i)
    if passeport is None:
        return None
    pk = d.packs[i]
    return verifier_passeport(passeport["pack"], capacite_pack(pk.get("sn"), pk.get("packType")))


def passeport_fiable(d: Donnees, i: int) -> dict[str, Any] | None:
    """Valeurs du passeport, seulement s'il a passé toutes les vérifications."""
    if anomalies_passeport(d, i) != []:
        return None
    return resume_passeport(passeport_pack(d, i)["pack"])


def etat_passeport(d: Donnees, i: int) -> str | None:
    anomalies = anomalies_passeport(d, i)
    if anomalies is not None:
        return "Incohérent" if anomalies else "Vérifié"
    if "Device.GetPack" in d.console and len(d.packs) > i:
        return "En attente du BMS"
    return None


def vide_depuis_min(d: Donnees, i: int, maintenant: float | None = None) -> int | None:
    """Depuis combien de minutes le passeport du i-ème pack est vide."""
    if len(d.packs) <= i or not d.packs[i].get("sn"):
        return None
    debut = d.passeports_vides.get(str(d.packs[i]["sn"]))
    if debut is None:
        return None
    if maintenant is None:
        maintenant = datetime.now(timezone.utc).timestamp()
    return max(int((maintenant - debut) // 60), 0)


def attributs_passeport(d: Donnees, i: int) -> dict[str, Any]:
    # Contrôles valables même sans aucun passeport complet relevé : ce sont
    # eux qui documentent un passeport qui ne revient pas.
    controles: dict[str, Any] = {"vide_depuis_min": vide_depuis_min(d, i)}
    if "Device.GetPack" in d.console:
        controles["coherence"] = coherence_packs(
            d.proprietes.get("packNum"), d.rpc("Device.GetPack").get("packData"),
            depuis_demarrage_s(d))
    passeport = passeport_pack(d, i)
    if passeport is None:
        return controles
    sn = passeport["pack"].get("sn")
    actuel = next((p for p in d.rpc("Device.GetPack").get("packData") or []
                   if isinstance(p, dict) and p.get("sn") == sn), None)
    return {
        **resume_passeport(passeport["pack"]),
        "anomalies": anomalies_passeport(d, i),
        "releve": datetime.fromtimestamp(passeport["lu_a"], timezone.utc).isoformat(),
        # False : le BMS a vidé le passeport (batterie redémarrée depuis), les
        # valeurs affichées sont celles du dernier relevé complet.
        "a_jour": actuel is not None and passeport_rempli(actuel),
        **controles,
    }


def _passeport(n: int, suffixe: str, nom: str, champ: str, **kwargs) -> DescriptionCapteur:
    """Grandeur du passeport du pack n, telle que le BMS la donne."""
    i = n - 1
    return DescriptionCapteur(
        key=f"pack_{n}_{suffixe}", name=f"pack {n} {nom}",
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=lambda d: passeport_fiable(d, i)[champ],
        present=lambda d: (passeport_fiable(d, i) or {}).get(champ) is not None,
        **kwargs,
    )


def _energie_requise(d: Donnees) -> float:
    return round(
        max(_i(d.proprietes, "socSet") / echelle_soc(d.proprietes)
            - _i(d.proprietes, "electricLevel"), 0)
        * capacite_totale(d.packs) / 100, 2)


def _santes(d: Donnees) -> list[float]:
    """Santé estimée de chaque pack présent et déjà mesuré."""
    valeurs = []
    for i, pk in enumerate(d.packs[:NB_PACKS_MAX]):
        s = d.memoire.sante(i, capacite_pack(pk.get("sn"), pk.get("packType")))
        if s is not None:
            valeurs.append(s)
    return valeurs

CAPTEURS: tuple[DescriptionCapteur, ...] = (
    DescriptionCapteur(
        key="modele", name="modèle", icon="mdi:tag-outline",
        valeur=lambda d: nom_modele(d.produit),
        # Chaîne « product » brute et SN : le tableau de bord en a besoin
        # (image du modèle, identification) sans capteur « raw ».
        attributs=lambda d: {"produit": d.produit, "sn": d.sn},
    ),
    DescriptionCapteur(
        key="ip", name="adresse IP", icon="mdi:ip-network",
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=lambda d: str(d.kvs.get("zendure_ip") or "") or None,
        present=lambda d: bool(d.kvs.get("zendure_ip")),
        shelly=True,
    ),
    # ---- État global ----
    _direct("soc", "SOC", "electricLevel", native_unit_of_measurement=PERCENTAGE,
            device_class=SensorDeviceClass.BATTERY, state_class=MESURE),
    DescriptionCapteur(
        key="tension_batterie", name="tension batterie",
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE, state_class=MESURE,
        valeur=lambda d: round(_i(d.proprietes, "BatVolt") / 100, 2),
    ),
    DescriptionCapteur(
        key="autonomie_restante", name="autonomie restante",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        valeur=lambda d: _i(d.proprietes, "remainOutTime"),
        # L'appareil renvoie une autonomie farfelue quand il ne décharge pas.
        present=lambda d: _i(d.proprietes, "packInputPower") > 20,
    ),
    DescriptionCapteur(
        key="temperature_boitier", name="température boîtier",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE, state_class=MESURE,
        valeur=lambda d: _dixiemes_kelvin(_i(d.proprietes, "hyperTmp", 2931)),
    ),
    DescriptionCapteur(
        key="wifi_rssi", name="RSSI Wi-Fi",
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH, state_class=MESURE,
        # Une valeur positive ou nulle signale une liaison filaire : il n'y a
        # alors pas de niveau radio. Indisponible plutôt qu'« Inconnu ».
        valeur=lambda d: _i(d.proprietes, "rssi"),
        present=lambda d: _i(d.proprietes, "rssi") < 0,
    ),
    # ---- Photovoltaïque ----
    _direct("pv", "PV", "solarInputPower", **_W),
    _direct("pv_1", "PV 1", "solarPower1", **_W),
    _direct("pv_2", "PV 2", "solarPower2", **_W),
    # ---- Flux AC ----
    _direct("sortie_maison", "sortie maison", "outputHomePower", **_W),
    _direct("entree_reseau", "entrée réseau", "gridInputPower", **_W),
    DescriptionCapteur(
        key="sortie_secours", name="sortie secours", **_W,
        valeur=lambda d: (_i(d.proprietes, "gridOffPower")
                          + _i(d.proprietes, "gridOffPower2")),
    ),
    # ---- Point de livraison, lu sur la pince que suit la régulation ----
    DescriptionCapteur(
        key="reseau", name="réseau", **_W,
        valeur=lambda d: d.reseau,
        present=lambda d: d.reseau is not None,
        shelly=True,
    ),
    # ---- Flux batterie ----
    # + charge / − décharge, côté pack : même convention que la version YAML.
    DescriptionCapteur(
        key="puissance", name="puissance", **_W,
        valeur=lambda d: -puissance_batterie_nette(d.proprietes),
    ),
    DescriptionCapteur(
        key="etat", name="état", icon="mdi:battery-sync",
        valeur=lambda d: ("Charge" if (w := -puissance_batterie_nette(d.proprietes)) > 20
                          else "Décharge" if w < -20 else "Veille"),
    ),
    DescriptionCapteur(
        key="limite_soc", name="limite SOC", icon="mdi:battery-lock",
        valeur=lambda d: {0: "Normal", 1: "SOC max atteint", 2: "SOC min atteint"}.get(
            _i(d.proprietes, "socLimit", -1) % 16 if _i(d.proprietes, "socLimit", -1) >= 0 else -1,
            "Inconnu"),
    ),
    _direct("charge_batterie", "charge batterie", "outputPackPower", **_W),
    _direct("decharge_batterie", "décharge batterie", "packInputPower", **_W),
    DescriptionCapteur(
        key="puissance_batterie_nette", name="puissance batterie nette", **_W,
        valeur=lambda d: puissance_batterie_nette(d.proprietes),
    ),
    # ---- Consignes et limites ----
    _direct("limite_sortie", "limite sortie", "outputLimit", **_W),
    _direct("limite_charge", "limite charge", "inputLimit", **_W),
    _direct("plafond_onduleur", "plafond onduleur", "inverseMaxPower", **_W),
    _direct("plafond_charge", "plafond charge", "chargeMaxLimit", **_W),
    DescriptionCapteur(
        key="soc_min", name="SOC minimum", native_unit_of_measurement=PERCENTAGE,
        state_class=MESURE,
        valeur=lambda d: round(
            _i(d.proprietes, "minSoc") / echelle_soc(d.proprietes), 1),
    ),
    DescriptionCapteur(
        key="soc_max", name="SOC maximum", native_unit_of_measurement=PERCENTAGE,
        state_class=MESURE,
        valeur=lambda d: round(
            _i(d.proprietes, "socSet") / echelle_soc(d.proprietes), 1),
    ),
    # ---- Divers ----
    _direct("nombre_de_packs", "nombre de packs", "packNum"),
    DescriptionCapteur(
        key="mode_ac", name="mode AC", icon="mdi:swap-vertical",
        valeur=lambda d: {1: "Charge", 2: "Décharge"}.get(
            _i(d.proprietes, "acMode"), "Inconnu"),
    ),
    DescriptionCapteur(
        key="injection_pv", name="injection PV", icon="mdi:transmission-tower",
        valeur=lambda d: {0: "Auto", 1: "Autorisée", 2: "Interdite"}.get(
            _i(d.proprietes, "gridReverse", -1), "Inconnu"),
    ),
    DescriptionCapteur(
        key="mode_secours", name="mode secours", icon="mdi:power-plug-off",
        valeur=lambda d: {0: "Standard", 1: "Économique", 2: "Arrêt"}.get(
            _i(d.proprietes, "gridOffMode", -1), "Inconnu"),
    ),
    # ---- Synthèse des packs ----
    DescriptionCapteur(
        key="ecart_cellules_max", name="écart cellules max",
        native_unit_of_measurement=UnitOfElectricPotential.MILLIVOLT,
        state_class=MESURE,
        valeur=lambda d: (max(_i(p, "maxVol") for p in d.packs)
                          - min(_i(p, "minVol") for p in d.packs)) * 10,
        present=lambda d: bool(d.packs),
    ),
    DescriptionCapteur(
        key="temperature_pack_max", name="température pack max",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE, state_class=MESURE,
        valeur=lambda d: _dixiemes_kelvin(max(_i(p, "maxTemp", 2931) for p in d.packs)),
        present=lambda d: bool(d.packs),
    ),
    DescriptionCapteur(
        key="ecart_soc_packs", name="écart SOC packs",
        native_unit_of_measurement=PERCENTAGE, state_class=MESURE,
        valeur=lambda d: (max(_i(p, "socLevel") for p in d.packs)
                          - min(_i(p, "socLevel") for p in d.packs)),
        present=lambda d: bool(d.packs),
    ),
    DescriptionCapteur(
        key="capacite_nominale_totale", name="capacité nominale totale",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY_STORAGE, state_class=MESURE,
        valeur=lambda d: capacite_totale(d.packs),
        present=lambda d: bool(d.packs),
    ),
    # Énergie exploitable entre les bornes SOC. La capacité n'est plus saisie
    # à la main : elle découle des packs réellement présents.
    DescriptionCapteur(
        key="energie_disponible", name="énergie disponible",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY_STORAGE, state_class=MESURE,
        valeur=lambda d: round(
            max(_i(d.proprietes, "electricLevel")
                - _i(d.proprietes, "minSoc") / echelle_soc(d.proprietes), 0)
            * capacite_totale(d.packs) / 100, 2),
        present=lambda d: bool(d.packs),
    ),
    DescriptionCapteur(
        key="energie_requise", name="énergie requise",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY_STORAGE, state_class=MESURE,
        valeur=_energie_requise,
        present=lambda d: bool(d.packs),
    ),
    DescriptionCapteur(
        key="temps_charge_restant", name="temps de charge restant",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        valeur=lambda d: round(_energie_requise(d) * 1000
                               / -puissance_batterie_nette(d.proprietes) * 60),
        present=lambda d: bool(d.packs) and -puissance_batterie_nette(d.proprietes) > 20,
    ),
    # ---- Photovoltaïque : répartition ----
    DescriptionCapteur(
        key="pv_vers_batterie", name="PV vers batterie", **_W,
        valeur=lambda d: pv_vers_batterie(d.proprietes),
    ),
    DescriptionCapteur(
        key="pv_vers_maison", name="PV vers maison", **_W,
        valeur=lambda d: pv_vers_maison(d.proprietes),
    ),
    DescriptionCapteur(
        key="passthrough_pv", name="passthrough PV", icon="mdi:solar-power",
        valeur=lambda d: "PV inactif" if _i(d.proprietes, "solarInputPower") == 0
        else {0: "Vers batterie", 2: "Vers maison"}.get(_i(d.proprietes, "pass", -1), "Inconnu"),
    ),
    # ---- Côté DC des packs ----
    DescriptionCapteur(
        key="charge_dc", name="charge DC", **_W,
        valeur=lambda d: puissance_dc_packs(d.packs, 1),
    ),
    DescriptionCapteur(
        key="decharge_dc", name="décharge DC", **_W,
        valeur=lambda d: puissance_dc_packs(d.packs, 2),
    ),
    # ---- Rendements instantanés, mesurables seulement sans PV ----
    DescriptionCapteur(
        key="efficacite_charge", name="efficacité charge",
        native_unit_of_measurement=PERCENTAGE, state_class=MESURE,
        valeur=lambda d: efficacite_charge(d.proprietes, d.packs),
        present=lambda d: efficacite_charge(d.proprietes, d.packs) is not None,
    ),
    DescriptionCapteur(
        key="efficacite_decharge", name="efficacité décharge",
        native_unit_of_measurement=PERCENTAGE, state_class=MESURE,
        valeur=lambda d: efficacite_decharge(d.proprietes, d.packs),
        present=lambda d: efficacite_decharge(d.proprietes, d.packs) is not None,
    ),
    # ---- Divers ----
    DescriptionCapteur(
        key="calibration", name="calibration", icon="mdi:battery-sync-outline",
        valeur=lambda d: "En cours" if _i(d.proprietes, "socStatus") == 1 else "Non",
    ),
    DescriptionCapteur(
        key="stockage", name="stockage", icon="mdi:memory",
        valeur=lambda d: "RAM" if _i(d.proprietes, "smartMode") == 1 else "Flash",
    ),
    # ---- Grandeurs à mémoire (voir memoire.py) ----
    _cumul("energie_chargee", "énergie chargée", lambda m: m.energie_chargee),
    _cumul("energie_dechargee", "énergie déchargée", lambda m: m.energie_dechargee),
    _cumul("energie_pv", "énergie PV", lambda m: m.energie_pv),
    _cumul("pv_jour", "PV jour", lambda m: m.pv_jour,
           state_class=SensorStateClass.TOTAL_INCREASING),
    _memo("rendement_global", "rendement global", lambda m: m.rendement_global,
          native_unit_of_measurement=PERCENTAGE, icon="mdi:battery-sync"),
    _memo("rendement_charge", "rendement charge", lambda m: m.rendement_charge,
          native_unit_of_measurement=PERCENTAGE, icon="mdi:battery-plus-variant"),
    _memo("rendement_decharge", "rendement décharge", lambda m: m.rendement_decharge,
          native_unit_of_measurement=PERCENTAGE, icon="mdi:battery-minus-variant"),
    _memo("efficacite_charge_24h", "efficacité charge 7 j", lambda m: m.efficacite_charge_7j,
          native_unit_of_measurement=PERCENTAGE, state_class=MESURE),
    _memo("efficacite_decharge_24h", "efficacité décharge 7 j", lambda m: m.efficacite_decharge_7j,
          native_unit_of_measurement=PERCENTAGE, state_class=MESURE),
    # Unité vide "" et non absente : c'est celle que history_stats leur donnait
    # dans la version YAML. Sans unité, Home Assistant la jugerait différente
    # de celle des statistiques déjà compilées et les suspendrait.
    _memo("commutations_charge_jour", "commutations charge jour",
          lambda m: m.commutations_charge, state_class=MESURE, icon="mdi:swap-vertical-bold",
          native_unit_of_measurement=""),
    _memo("commutations_decharge_jour", "commutations décharge jour",
          lambda m: m.commutations_decharge, state_class=MESURE, icon="mdi:swap-vertical-bold",
          native_unit_of_measurement=""),
    # Le compteur qui intéresse l'usure : changements de sens du relais.
    _memo("bascules_relais_jour", "bascules relais jour",
          lambda m: m.bascules_relais, state_class=MESURE, icon="mdi:electric-switch"),
    _memo("commutations_jour", "commutations jour",
          lambda m: m.commutations_charge + m.commutations_decharge,
          state_class=MESURE, icon="mdi:swap-vertical-bold"),
    _memo("zero_soutirage_jour", "zéro soutirage jour",
          lambda m: round(m.zero_soutirage_s / 3600, 2),
          native_unit_of_measurement=UnitOfTime.HOURS, device_class=SensorDeviceClass.DURATION,
          state_class=MESURE, shelly=True),
    _memo("derniere_calibration", "dernière calibration",
          lambda m: datetime.fromisoformat(m.derniere_calibration) if m.derniere_calibration else None,
          device_class=SensorDeviceClass.TIMESTAMP, icon="mdi:battery-check"),
    _memo("jours_depuis_calibration", "jours depuis calibration",
          lambda m: m.jours_depuis_calibration(datetime.now(timezone.utc)),
          native_unit_of_measurement="j", icon="mdi:calendar-clock"),
    # ---- Script de régulation et Shelly (relevés déjà faits à chaque cycle) ----
    DescriptionCapteur(
        key="script_etat", name="script état", icon="mdi:script-text-play",
        valeur=lambda d: etat_script(d.script),
        present=lambda d: d.script is not None,
        attributs=lambda d: {"erreurs": (d.script or {}).get("errors") or [],
                             "message": (d.script or {}).get("error_msg"),
                             "id": (d.script or {}).get("id")},
        shelly=True,
    ),
    _diag_script("script_cpu", "script CPU", "cpu", PERCENTAGE, None, "mdi:cpu-64-bit"),
    _diag_script("script_memoire", "script mémoire utilisée", "mem_used",
                 UnitOfInformation.BYTES, SensorDeviceClass.DATA_SIZE, "mdi:memory"),
    _diag_script("script_memoire_pic", "script mémoire pic", "mem_peak",
                 UnitOfInformation.BYTES, SensorDeviceClass.DATA_SIZE, "mdi:memory"),
    _diag_script("script_memoire_libre", "script mémoire libre", "mem_free",
                 UnitOfInformation.BYTES, SensorDeviceClass.DATA_SIZE, "mdi:memory"),
    DescriptionCapteur(
        key="script_version", name="script version", icon="mdi:tag",
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=lambda d: str(d.kvs.get("zendure_version")),
        present=lambda d: bool(d.kvs.get("zendure_version")),
        shelly=True,
    ),
    DescriptionCapteur(
        key="shelly_demarrage", name="Shelly démarrage", icon="mdi:restart",
        device_class=SensorDeviceClass.TIMESTAMP, entity_category=EntityCategory.DIAGNOSTIC,
        valeur=lambda d: demarrage_shelly(d.shelly, datetime.now(timezone.utc)),
        present=lambda d: demarrage_shelly(d.shelly, datetime.now(timezone.utc)) is not None,
        shelly=True,
    ),
    DescriptionCapteur(
        key="shelly_wifi_rssi", name="Shelly RSSI Wi-Fi",
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH, state_class=MESURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=lambda d: ((d.shelly.get("wifi") or {}).get("rssi")),
        present=lambda d: isinstance((d.shelly.get("wifi") or {}).get("rssi"), (int, float)),
        shelly=True,
    ),
    # ---- Console locale de la batterie (firmware du module réseau 3.x) ----
    _compteur("compteur_charge_reseau", "compteur charge réseau", "gridInput"),
    _compteur("compteur_sortie_maison", "compteur sortie maison", "outputHome"),
    _compteur("compteur_pv", "compteur PV", "solar1", "solar2"),
    _compteur("compteur_sortie_secours", "compteur sortie secours",
              "offgridOutput", "offgrid2Output"),
    DescriptionCapteur(
        key="hems", name="HEMS", icon="mdi:home-lightning-bolt",
        valeur=etat_hems,
        present=lambda d: etat_hems(d) is not None,
        attributs=attributs_hems,
    ),
    DescriptionCapteur(
        key="firmware", name="firmware", icon="mdi:chip",
        entity_category=EntityCategory.DIAGNOSTIC,
        # Le module réseau (ESP32) porte la console : c'est sa version qui
        # dit ce que la batterie sait faire en local. Les autres en attributs.
        valeur=lambda d: versions_modules(d).get("ESP32"),
        present=lambda d: "ESP32" in versions_modules(d),
        attributs=versions_modules,
    ),
    DescriptionCapteur(
        key="batterie_demarrage", name="batterie démarrage", icon="mdi:restart",
        device_class=SensorDeviceClass.TIMESTAMP, entity_category=EntityCategory.DIAGNOSTIC,
        valeur=demarrage_batterie,
        present=lambda d: demarrage_batterie(d) is not None,
    ),
    DescriptionCapteur(
        key="connexion_reseau", name="batterie connexion", icon="mdi:lan",
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=connexion_reseau,
        present=lambda d: connexion_reseau(d) is not None,
        attributs=lambda d: {"ip": d.rpc("Device.GetInfo").get("ip"),
                             "lien_ethernet": d.rpc("Device.GetInfo").get("ethConnected"),
                             "api_locale": d.rpc("Device.GetInfo").get("localApi")},
    ),
    DescriptionCapteur(
        # Le module réseau de la 4000 (ESP32-C3) n'a que ~200 Ko de mémoire
        # vive. À suivre si la batterie redémarre d'elle-même.
        key="memoire_libre", name="batterie mémoire libre", icon="mdi:memory",
        native_unit_of_measurement=UnitOfInformation.BYTES,
        device_class=SensorDeviceClass.DATA_SIZE, state_class=MESURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=lambda d: int(d.rpc("Sys.GetMemory")["internalFree"]),
        present=lambda d: isinstance(d.rpc("Sys.GetMemory").get("internalFree"), (int, float)),
        attributs=lambda d: {
            "plus_grand_bloc": d.rpc("Sys.GetMemory").get("internalLargest"),
            "fragmentation_pct": d.rpc("Sys.GetMemory").get("internalFragPct"),
            "utilisee_pct": d.rpc("Sys.GetMemory").get("internalUsedPct"),
            "tls_contigu": d.rpc("Sys.GetMemory").get("tlsContig"),
            "dma_libre": d.rpc("Sys.GetMemory").get("dmaFree"),
            "dma_total": d.rpc("Sys.GetMemory").get("dmaTotal"),
            "arene_min": d.rpc("Sys.GetMemory").get("arenaMin"),
            "arene_echecs": d.rpc("Sys.GetMemory").get("arenaFallback"),
            "arene_libre": d.rpc("Sys.GetMemory").get("arenaFree"),
            "arene_plus_grand_bloc": d.rpc("Sys.GetMemory").get("arenaLargest"),
        },
    ),
    # Mémoire des tampons de la pile réseau : la console Zendure alerte
    # sous 16 Ko. Sous-ensemble de la mémoire interne sur l'ESP32-C3.
    DescriptionCapteur(
        key="dma_libre", name="batterie DMA libre", icon="mdi:memory",
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.KIBIBYTES,
        device_class=SensorDeviceClass.DATA_SIZE, state_class=MESURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=lambda d: int(d.rpc("Sys.GetMemory")["dmaFree"]),
        present=lambda d: _entier_lu(d.rpc("Sys.GetMemory").get("dmaFree")),
        attributs=lambda d: {"total": d.rpc("Sys.GetMemory").get("dmaTotal"),
                             "seuil_alarme_zendure": SEUIL_DMA_ZENDURE},
    ),
    # Redémarrages du module réseau, repérés à chaque lecture de l'uptime :
    # tous, et pas seulement ceux qu'un sondage de HA attrape (environ un
    # sur cinq rend la batterie « indisponible »). Limites : deux
    # redémarrages à moins de 30 s n'en font qu'un (intervalles_sous_60s les
    # rend visibles) ; plusieurs entre deux lectures de l'uptime (HA arrêté)
    # n'en font qu'un.
    _memo("redemarrages_jour", "batterie redémarrages jour",
          lambda m: m.redemarrages_jour,
          state_class=SensorStateClass.TOTAL_INCREASING, icon="mdi:restart-alert",
          entity_category=EntityCategory.DIAGNOSTIC,
          attributs=lambda d: attributs_redemarrages(d.memoire)),
    # Phase du dernier redémarrage dans le cycle de 180 s (remontée du
    # registre d'énergie, CONFIG_ENERGY_REPORT_MINUTES=3). Une grille stable
    # donne une ligne presque plate dans l'historique ; un réancrage, une
    # marche. Indisponible tant qu'aucun redémarrage n'a été détecté.
    DescriptionCapteur(
        key="phase_demarrage", name="batterie phase démarrage", icon="mdi:sine-wave",
        native_unit_of_measurement=UnitOfTime.SECONDS, state_class=MESURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=phase_demarrage,
        present=lambda d: phase_demarrage(d) is not None,
        attributs=lambda d: attributs_phase(d),
    ),
    # Lots du registre d'énergie en attente d'envoi au cloud : un arriéré qui
    # grossit signale un envoi bloqué.
    DescriptionCapteur(
        key="registre_en_attente", name="registre en attente d'envoi", icon="mdi:cloud-upload",
        state_class=MESURE, entity_category=EntityCategory.DIAGNOSTIC,
        valeur=lambda d: int(d.rpc("Energy.GetLedger")["historyBatches"]),
        present=lambda d: _entier_lu(d.rpc("Energy.GetLedger").get("historyBatches")),
        attributs=lambda d: {"pret": d.rpc("Energy.GetLedger").get("ready"),
                             "raison": d.rpc("Energy.GetLedger").get("notReadyReason")},
    ),
    # Cumuls du registre d'énergie qui ont reculé (la console les marque
    # « NEGATIVE ») : chaque recul relevé tel quel, ampleur et retombée à
    # zéro comprises, sans trancher entre corruption et remise à zéro.
    _memo("registre_reculs", "registre cumuls en recul",
          lambda m: m.reculs_registre_total if m.cumuls_registre else None,
          state_class=SensorStateClass.TOTAL_INCREASING, icon="mdi:chart-line-variant",
          entity_category=EntityCategory.DIAGNOSTIC,
          attributs=lambda d: attributs_reculs(d.memoire)),
    # Compteur que lit le HEMS (bloc METER de la console) : absent sans HEMS.
    DescriptionCapteur(
        key="compteur_hems", name="compteur HEMS", icon="mdi:meter-electric",
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=compteur_hems,
        present=lambda d: compteur_hems(d) is not None,
        attributs=attributs_compteur_hems,
    ),
    # Uptime : la même information que « démarrage », lisible d'un coup d'œil
    # et traçable (une chute à 0 dans l'historique = un redémarrage).
    DescriptionCapteur(
        key="batterie_uptime", name="batterie uptime", icon="mdi:timer-outline",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        suggested_unit_of_measurement=UnitOfTime.HOURS,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.DURATION, state_class=MESURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=uptime_batterie,
        present=lambda d: uptime_batterie(d) is not None,
    ),
    DescriptionCapteur(
        key="shelly_uptime", name="Shelly uptime", icon="mdi:timer-outline",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        suggested_unit_of_measurement=UnitOfTime.HOURS,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.DURATION, state_class=MESURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=uptime_shelly,
        present=lambda d: uptime_shelly(d) is not None,
        shelly=True,
    ),
    DescriptionCapteur(
        key="sens_autorises", name="sens autorisés", icon="mdi:swap-vertical-circle",
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=sens_autorises,
        present=lambda d: sens_autorises(d) is not None,
        attributs=lambda d: {"fault_level": d.proprietes.get("faultLevel")},
    ),
    _limite_produit("produit_charge_max", "produit charge max", "CHARGE_MAX_LIMIT"),
    _limite_produit("produit_decharge_max", "produit décharge max", "DISCHARGE_MAX_LIMIT"),
    _limite_produit(
        "produit_sortie_min", "produit sortie min", "OUTPUT_MIN_LIMIT",
        attributs=lambda d: {
            "modele": limites_produit(d).get("SELECTED_PRODUCT_MODEL"),
            "entrees_pv": limites_produit(d).get("PV_PORT_COUNT"),
            "entrees_pv_max": limites_produit(d).get("PV_PORT_MAX"),
            "prises_secours": limites_produit(d).get("GRID_OFF_PORT_COUNT"),
            "rs485": limites_produit(d).get("RS485_PRESENT"),
            "ethernet": limites_produit(d).get("ETH_PRESENT"),
            "passeport_batterie": limites_produit(d).get("BATTERY_PASSPORT_ENABLE"),
            "version_rapport": limites_produit(d).get("MQTT_REPORT_VERSION"),
        },
    ),
    # ---- Santé des packs ----
    DescriptionCapteur(
        key="sante_min", name="santé minimale", icon="mdi:battery-heart-variant",
        native_unit_of_measurement=PERCENTAGE, state_class=MESURE,
        valeur=lambda d: min(_santes(d)),
        present=lambda d: d.memoire is not None and bool(_santes(d)),
    ),
    DescriptionCapteur(
        key="mesure_sante_progression", name="mesure santé progression",
        native_unit_of_measurement=PERCENTAGE, icon="mdi:progress-helper",
        valeur=lambda d: d.memoire.progression_sante(d.packs),
        present=lambda d: d.memoire is not None,
    ),
)


def _capteurs_pack(n: int) -> tuple[DescriptionCapteur, ...]:
    """Capteurs du n-ième pack (n commence à 1)."""
    i = n - 1

    def pack(d: Donnees) -> dict[str, Any]:
        return d.packs[i] if len(d.packs) > i else {}

    def courant(d: Donnees) -> float:
        # Le champ est un entier 16 bits non signé : 65534 vaut −0,2 A.
        # Sans cette conversion, une charge afficherait 6553,4 A.
        c = _i(pack(d), "batcur")
        return round(((c - 65536) if c > 32767 else c) / 10, 1)

    def tension(d: Donnees) -> float:
        return round(_i(pack(d), "totalVol") / 100, 2)

    present = lambda d: len(d.packs) > i  # noqa: E731

    return (
        DescriptionCapteur(
            key=f"pack_{n}_soc", name=f"pack {n} SOC",
            native_unit_of_measurement=PERCENTAGE,
            device_class=SensorDeviceClass.BATTERY, state_class=MESURE,
            valeur=lambda d: _i(pack(d), "socLevel"), present=present,
        ),
        DescriptionCapteur(
            key=f"pack_{n}_puissance", name=f"pack {n} puissance", **_W,
            valeur=lambda d: _i(pack(d), "power"), present=present,
        ),
        DescriptionCapteur(
            key=f"pack_{n}_tension", name=f"pack {n} tension",
            native_unit_of_measurement=UnitOfElectricPotential.VOLT,
            device_class=SensorDeviceClass.VOLTAGE, state_class=MESURE,
            valeur=tension, present=present,
        ),
        DescriptionCapteur(
            key=f"pack_{n}_courant", name=f"pack {n} courant",
            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            device_class=SensorDeviceClass.CURRENT, state_class=MESURE,
            valeur=courant, present=present,
        ),
        DescriptionCapteur(
            key=f"pack_{n}_temperature", name=f"pack {n} température",
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            device_class=SensorDeviceClass.TEMPERATURE, state_class=MESURE,
            valeur=lambda d: _dixiemes_kelvin(_i(pack(d), "maxTemp", 2931)),
            present=present,
        ),
        DescriptionCapteur(
            key=f"pack_{n}_ecart_cellules", name=f"pack {n} écart cellules",
            native_unit_of_measurement=UnitOfElectricPotential.MILLIVOLT,
            state_class=MESURE,
            valeur=lambda d: (_i(pack(d), "maxVol") - _i(pack(d), "minVol")) * 10,
            present=present,
        ),
        # minVol / maxVol : tensions extrêmes des cellules, en centièmes de volt.
        DescriptionCapteur(
            key=f"pack_{n}_tension_cellule_min", name=f"pack {n} tension cellule min",
            native_unit_of_measurement=UnitOfElectricPotential.VOLT,
            device_class=SensorDeviceClass.VOLTAGE, state_class=MESURE,
            valeur=lambda d: round(_i(pack(d), "minVol") / 100, 2), present=present,
        ),
        DescriptionCapteur(
            key=f"pack_{n}_tension_cellule_max", name=f"pack {n} tension cellule max",
            native_unit_of_measurement=UnitOfElectricPotential.VOLT,
            device_class=SensorDeviceClass.VOLTAGE, state_class=MESURE,
            valeur=lambda d: round(_i(pack(d), "maxVol") / 100, 2), present=present,
        ),
        DescriptionCapteur(
            key=f"pack_{n}_puissance_dc", name=f"pack {n} puissance DC", **_W,
            valeur=lambda d: round(tension(d) * courant(d), 1), present=present,
        ),
        DescriptionCapteur(
            key=f"pack_{n}_capacite_nominale", name=f"pack {n} capacité nominale",
            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            device_class=SensorDeviceClass.ENERGY_STORAGE, state_class=MESURE,
            valeur=lambda d: capacite_pack(pack(d).get("sn"), pack(d).get("packType")),
            present=present,
        ),
        # Énergie DC nette échangée : monte en charge, descend en décharge.
        DescriptionCapteur(
            key=f"pack_{n}_energie_dc", name=f"pack {n} énergie DC",
            native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
            device_class=SensorDeviceClass.ENERGY, state_class=SensorStateClass.TOTAL,
            valeur=lambda d: round(d.memoire.packs[i]["energie_dc"], 2),
            present=lambda d: present(d) and d.memoire is not None,
        ),
        DescriptionCapteur(
            key=f"pack_{n}_capacite_estimee", name=f"pack {n} capacité estimée",
            native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
            device_class=SensorDeviceClass.ENERGY_STORAGE, state_class=MESURE,
            icon="mdi:battery-heart-variant",
            valeur=lambda d: round(d.memoire.packs[i]["capacite"]),
            present=lambda d: present(d) and d.memoire is not None
            and d.memoire.packs[i]["capacite"] > 0,
        ),
        DescriptionCapteur(
            key=f"pack_{n}_sante", name=f"pack {n} santé",
            native_unit_of_measurement=PERCENTAGE, state_class=MESURE,
            icon="mdi:battery-heart-variant",
            valeur=lambda d: d.memoire.sante(
                i, capacite_pack(pack(d).get("sn"), pack(d).get("packType"))),
            present=lambda d: present(d) and d.memoire is not None and d.memoire.sante(
                i, capacite_pack(pack(d).get("sn"), pack(d).get("packType"))) is not None,
        ),
        # ---- Passeport batterie : valeurs du BMS, affichées seulement si
        # elles passent les vérifications de diagnostic.py ----
        DescriptionCapteur(
            key=f"pack_{n}_passeport", name=f"pack {n} passeport",
            icon="mdi:card-account-details-outline",
            entity_category=EntityCategory.DIAGNOSTIC,
            valeur=lambda d: etat_passeport(d, i),
            present=lambda d: etat_passeport(d, i) is not None,
            attributs=lambda d: attributs_passeport(d, i),
        ),
        _passeport(n, "cycles", "cycles", "cycles", icon="mdi:battery-sync",
                   state_class=SensorStateClass.TOTAL_INCREASING),
        _passeport(n, "energie_echangee", "énergie échangée", "energie_echangee_kwh",
                   native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
                   device_class=SensorDeviceClass.ENERGY,
                   state_class=SensorStateClass.TOTAL_INCREASING),
        _passeport(n, "degradation", "dégradation", "degradation_pct",
                   native_unit_of_measurement=PERCENTAGE, state_class=MESURE,
                   icon="mdi:battery-heart-variant"),
        _passeport(n, "capacite_restante_bms", "capacité restante (BMS)",
                   "energie_restante_kwh",
                   native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
                   device_class=SensorDeviceClass.ENERGY_STORAGE, state_class=MESURE),
        _passeport(n, "capacite_nominale_bms", "capacité nominale (BMS)",
                   "capacite_nominale_ah", native_unit_of_measurement="Ah",
                   icon="mdi:battery-high"),
        # Pas de capteur de température : celle du passeport date de son
        # dernier relevé complet, celle du pack (ci-dessus) est en direct.
    )


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinateur: CoordinateurZendure = hass.data[DOMAIN][entry.entry_id]
    nb_packs = entry.options.get(
        CONF_NB_PACKS, entry.data.get(CONF_NB_PACKS, DEFAUT_NB_PACKS))

    descriptions = list(CAPTEURS)
    for n in range(1, int(nb_packs) + 1):
        descriptions.extend(_capteurs_pack(n))

    async_add_entities(CapteurZendure(coordinateur, d) for d in descriptions)


class CapteurZendure(EntiteZendure, SensorEntity):
    """Capteur dont la valeur est calculée à partir du rapport."""

    entity_description: DescriptionCapteur

    def __init__(self, coordinateur: CoordinateurZendure,
                 description: DescriptionCapteur) -> None:
        super().__init__(coordinateur, description.key, "sensor")
        self.entity_description = description

    @property
    def available(self) -> bool:
        if self.entity_description.shelly:
            if not CoordinatorEntity.available.fget(self) or self.coordinator.data is None:
                return False
        elif not super().available:
            return False
        try:
            return self.entity_description.present(self.coordinator.data)
        except (TypeError, ValueError, IndexError, KeyError):
            return False

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        lire = self.entity_description.attributs
        if lire is None or self.coordinator.data is None:
            return None
        return lire(self.coordinator.data)

    @property
    def native_value(self) -> Any:
        donnees = self.coordinator.data
        if donnees is None:
            return None
        try:
            return self.entity_description.valeur(donnees)
        except (TypeError, ValueError, IndexError, KeyError, ZeroDivisionError):
            # Un rapport incomplet ne doit pas faire remonter d'exception
            # jusqu'au journal à chaque cycle de sondage.
            return None
