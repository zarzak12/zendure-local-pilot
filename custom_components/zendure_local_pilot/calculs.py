"""Logique métier pure, sans dépendance à Home Assistant.

Tout ce qui est calculable à partir du rapport de la batterie vit ici, et
nulle part ailleurs : ces fonctions se testent sans instance Home Assistant,
ce qui est précieux pour vérifier le portage depuis les modèles Jinja.
"""

from __future__ import annotations

from typing import Any

from .const import CAPACITE_REPLI_PAR_TYPE, NOMS_MODELES


def nom_modele(produit: str | None) -> str:
    """Libellé lisible du modèle, à partir du champ « product »."""
    p = (produit or "").strip()
    if not p or p in ("unknown", "unavailable", "none"):
        return "SolarFlow"
    if p in NOMS_MODELES:
        return NOMS_MODELES[p]
    # Modèle inconnu : on dégrade proprement plutôt que d'afficher du jargon.
    if p.startswith("solarFlow"):
        return "SolarFlow " + p[len("solarFlow"):]
    return p


def capacite_pack(sn: str | None, pack_type: Any) -> float:
    """Capacité nominale d'un pack, en kWh.

    Résolue par le PRÉFIXE DU NUMÉRO DE SÉRIE, comme l'intégration officielle.
    La documentation zenSDK classe packType en « Reserved » : la même valeur y
    désigne des packs différents selon le modèle. Cas emblématique, packType 70
    vaut 8 kWh (pack interne I8000 des SolarFlow Mix) alors que des tables
    communautaires lui prêtent 1,92 kWh. packType ne sert donc qu'à départager
    les séries B, et de repli quand le préfixe est inconnu.
    """
    serie = (sn or "").upper()
    try:
        type_ = int(pack_type)
    except (TypeError, ValueError):
        type_ = 0

    p0 = serie[0:1]
    p3 = serie[3:4]

    if p0 == "A":
        return 2.40 if p3 == "3" else 0.96
    if p0 == "B":
        return 8.00 if type_ == 70 else 0.96
    if p0 == "C":
        return 1.92
    if p0 in ("F", "G"):
        return 2.88
    if p0 == "J":
        return 2.40
    return CAPACITE_REPLI_PAR_TYPE.get(type_, 0.0)


def echelle_soc(proprietes: dict[str, Any]) -> int:
    """Facteur de division des bornes SOC : 10 pour des pour-mille, 1 sinon.

    Tous les firmwares n'emploient pas la même échelle. La plupart renvoient
    des pour-mille (socSet 1000 = 100 %), certains des pourcentages bruts.
    socSet, documenté entre 70 et 100 %, sert d'indicateur : au-delà de 100,
    on est forcément en pour-mille. Se tromper d'échelle afficherait 10 % au
    lieu de 100 %, et surtout écrirait une consigne aberrante.
    """
    try:
        soc_set = int(proprietes.get("socSet", 0))
    except (TypeError, ValueError):
        return 10
    return 10 if soc_set > 100 else 1


def limites_materielles(proprietes: dict[str, Any]) -> tuple[int, int]:
    """Plafonds de décharge et de charge annoncés par la batterie, en W.

    Retourne (0, 0) quand la batterie ne les annonce pas : l'appelant ne doit
    alors rien plafonner, plutôt que d'inventer une limite.
    """
    def lire(cle: str) -> int:
        try:
            v = int(proprietes.get(cle, 0))
        except (TypeError, ValueError):
            return 0
        # Une valeur aberrante vaut mieux ignorée qu'appliquée : elle
        # brimerait la batterie ou, pire, lèverait tout plafond.
        return v if 100 <= v <= 10000 else 0

    return lire("inverseMaxPower"), lire("chargeMaxLimit")


def puissance_batterie_nette(proprietes: dict[str, Any]) -> int:
    """Positif en décharge vers la maison, négatif en charge."""
    def i(cle: str) -> int:
        try:
            return int(proprietes.get(cle, 0) or 0)
        except (TypeError, ValueError):
            return 0

    return i("packInputPower") - i("outputPackPower")


def _entier(source: dict[str, Any], cle: str) -> int:
    try:
        return int(source.get(cle, 0) or 0)
    except (TypeError, ValueError):
        return 0


def puissance_dc_packs(packs: list[dict[str, Any]], etat: int) -> int:
    """Puissance DC des packs dans un état donné (1 = charge, 2 = décharge)."""
    return sum(_entier(p, "power") for p in packs if _entier(p, "state") == etat)


# Rendements : conditions de mesure.
# Sous ~300 W, la consommation propre de l'onduleur (quelques dizaines de
# watts) écrase le rapport : 60 W pris au réseau pour 21 W stockés donnent
# 35 %, vrai à cette puissance mais sans rapport avec l'usage normal, et que
# le capteur « dernière mesure » affichait ensuite pendant des jours.
# Hors de 60-100 %, la valeur vient d'une rampe où puissances AC et DC n'ont
# pas été relevées au même instant : elle est écartée.
RENDEMENT_PUISSANCE_MIN = 300
RENDEMENT_PLAUSIBLE = (60.0, 100.0)


def rendement_plausible(valeur: Any) -> bool:
    try:
        v = float(valeur)
    except (TypeError, ValueError):
        return False
    return RENDEMENT_PLAUSIBLE[0] <= v <= RENDEMENT_PLAUSIBLE[1]


def _rendement(numerateur: int, denominateur: int) -> float | None:
    v = round(numerateur / denominateur * 100, 1)
    return v if rendement_plausible(v) else None


def efficacite_charge(p: dict[str, Any], packs: list[dict[str, Any]]) -> float | None:
    """DC réellement stocké ÷ AC pris au réseau, en %. Hors PV seulement.

    Avec du PV, l'énergie qui entre dans les packs ne vient plus seulement du
    réseau et le rapport n'aurait plus de sens.
    """
    entree = _entier(p, "gridInputPower")
    if entree < RENDEMENT_PUISSANCE_MIN or _entier(p, "solarInputPower") >= 20:
        return None
    return _rendement(puissance_dc_packs(packs, 1), entree)


def efficacite_decharge(p: dict[str, Any], packs: list[dict[str, Any]]) -> float | None:
    """AC rendu à la maison ÷ DC tiré des packs, en %. Hors PV seulement."""
    dc = puissance_dc_packs(packs, 2)
    if dc < RENDEMENT_PUISSANCE_MIN or _entier(p, "solarInputPower") >= 20:
        return None
    return _rendement(_entier(p, "outputHomePower"), dc)


def pv_vers_batterie(p: dict[str, Any]) -> int:
    return min(_entier(p, "solarInputPower"), _entier(p, "outputPackPower"))


def pv_vers_maison(p: dict[str, Any]) -> int:
    return _entier(p, "solarInputPower") - pv_vers_batterie(p)


def capacite_totale(packs: list[dict[str, Any]]) -> float:
    """Somme des capacités nominales des packs présents, en kWh."""
    return round(
        sum(capacite_pack(p.get("sn"), p.get("packType")) for p in packs), 2
    )


# ---- Mémoire du module réseau (Sys.GetMemory) ----
#
# Seuils repris tels quels du code de la console officielle de la batterie :
#   tlsLow = arenaActive && tlsContig < 18 * 1024
#   fbBad  = arenaFallback > 0
#   dmaLow = dmaFree > 0 && dmaFree < 16 * 1024
# Ce sont ceux de Zendure, pas un choix de l'intégration.

SEUIL_TLS_ZENDURE = 18 * 1024
SEUIL_DMA_ZENDURE = 16 * 1024


def _nombre(valeur: Any) -> float | None:
    if isinstance(valeur, bool) or not isinstance(valeur, (int, float)):
        return None
    return float(valeur)


def alarmes_memoire(mem: dict[str, Any] | None) -> dict[str, bool] | None:
    """Les trois alarmes mémoire de la console Zendure, une par une.

    Le TLS n'alloue que dans son arène : si son plus grand bloc tombe sous ce
    qu'exige une poignée de main (~18 Ko), ou si le compteur de repli a bougé,
    la connexion sécurisée est en difficulté. dmaFree porte les tampons de la
    pile réseau ; à 0, la console considère la valeur comme absente.
    None si la réponse ne contient aucun des champs utiles.
    """
    if not mem:
        return None
    contigu = _nombre(mem.get("tlsContig"))
    repli = _nombre(mem.get("arenaFallback"))
    dma = _nombre(mem.get("dmaFree"))
    if contigu is None and repli is None and dma is None:
        return None
    return {
        "tls_bas": bool(mem.get("arenaActive")) and contigu is not None
        and contigu < SEUIL_TLS_ZENDURE,
        "echec_tls": repli is not None and repli > 0,
        "dma_bas": dma is not None and 0 < dma < SEUIL_DMA_ZENDURE,
    }


def memoire_critique(mem: dict[str, Any] | None) -> bool | None:
    """Alarme mémoire, avec les seuils de la console Zendure elle-même."""
    alarmes = alarmes_memoire(mem)
    return None if alarmes is None else any(alarmes.values())


# ---- Redémarrages : phase dans le cycle de 3 minutes ----
#
# Constaté les 17 et 18/12/2026 (V2.2.0, module réseau 3.0.34) : les
# redémarrages spontanés tombent sur une grille de 180 s, qui dérive
# d'environ 2 s/h et survit aux redémarrages du module réseau. 180 s est la
# période de remontée du registre d'énergie (CONFIG_ENERGY_REPORT_MINUTES=3).

CYCLE_GRILLE_S = 180


def phase_cycle(instant: Any, cycle: int = CYCLE_GRILLE_S) -> int | None:
    """Position d'un instant dans un cycle de `cycle` secondes, de 0 à cycle-1.

    Calculée sur l'horodatage Unix : une journée (86 400 s) et le décalage
    horaire français (3 600 ou 7 200 s) sont des multiples de 180, la phase
    est donc la même qu'en comptant depuis minuit, heure locale.
    """
    if hasattr(instant, "timestamp"):
        instant = instant.timestamp()
    t = _nombre(instant)
    if t is None or cycle <= 0:
        return None
    return int(t // 1) % cycle


# ---- Compteur lu par le HEMS (HEMS.GetLcnTopology) ----

# Énumération du firmware, telle que la console officielle l'affiche.
MARQUES_COMPTEUR = {
    1: "PLUGS_ZENDURE",
    9: "METER_ZENDURE_3CT",
    12: "METER_ZENDURE_SHELLY_CT2",
    13: "METER_ZENDURE_SHELLY_CT1",
    20: "METER_ZENDURE_EVERHOME",
    25: "METER_ZENDURE_READER",
    32: "METER_ZENDURE_HOMEWIZARD_P1",
}


def nom_marque_compteur(brand: Any) -> str | None:
    """Nom firmware d'une marque de compteur ; « UNKNOWN (n) » comme la
    console pour une valeur inconnue ; None si aucun compteur (0 ou absent)."""
    try:
        n = int(brand)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    return MARQUES_COMPTEUR.get(n, f"UNKNOWN ({n})")
