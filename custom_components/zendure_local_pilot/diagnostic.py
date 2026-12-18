"""Informations de diagnostic de la console locale, vérifiées avant affichage.

Les valeurs du passeport batterie sont celles que **le BMS fournit lui-même**
(cycles, énergie échangée, capacités nominale et restante, dégradation) :
l'intégration ne les recalcule pas. Elle les confronte seulement à d'autres
sources (le reste de la même réponse, la table des capacités de
l'intégration, leur cohérence interne) et n'affiche que ce qui résiste.

Constaté le 17/12/2026 (BMS 1.0.51, module réseau 3.0.34) : le passeport est
vide (tout à 0) pendant un moment après chaque démarrage de la batterie, puis
se remplit. On garde donc le dernier passeport complet d'un démarrage à
l'autre. Quelques champs restent incohérents même une fois le passeport
rempli : rendement « restant » à 48 % avec une baisse de rendement de 100 %,
puissances à 20 % et 80 % de SOC identiques. Ils ne sont pas repris.
"""

from __future__ import annotations

import re
from typing import Any

# faultLevel du rapport : sens de fonctionnement autorisés, d'après le code
# de la console officielle (faultText). Pas une gravité de panne : vaut 1
# (charge seule) sur une batterie saine arrivée à son SOC minimum.
SENS_AUTORISES = {
    0: "Charge et décharge",
    1: "Charge seule",
    2: "Décharge seule",
    3: "Bloquée",
}

# ---- Energy.GetLedger : pourquoi le registre n'est pas prêt ----

# Valeurs de notReadyReason, d'après la page /energy de la console ; libellés
# en nos mots. « ready » quand tout va bien.
RAISONS_REGISTRE = {
    "ready": "Prêt",
    "waiting_time": "En attente d'une heure fiable (SNTP, MQTT, RPC ou Modbus)",
    "plan_not_started": "Heure fiable, démarrage du plan d'énergie en attente",
    # Le registre attend les données de la carte principale.
    "waiting_data": "En attente des données de la carte principale",
    "ledger_not_ready": "Registre non initialisé ou en échec",
    "energy_disabled": "Service d'énergie désactivé dans ce firmware",
}


def libelle_raison_registre(code: Any) -> str | None:
    """Libellé lisible de notReadyReason ; valeur inconnue signalée telle quelle."""
    if code is None or code == "":
        return None
    return RAISONS_REGISTRE.get(str(code), f"Inconnue ({code})")


# ---- Sys.GetZenconfig : configuration de compilation du module réseau ----

# Seules ces clés sont retenues : le reste (broches, tampons, journaux)
# n'apprend rien d'utile et la réponse complète pèse 8 Ko.
ZENCONFIG_RETENUS = (
    "SELECTED_PRODUCT_MODEL", "CHARGE_MAX_LIMIT", "DISCHARGE_MAX_LIMIT",
    "OUTPUT_MIN_LIMIT", "PV_PORT_COUNT", "PV_PORT_MAX", "GRID_OFF_PORT_COUNT",
    "RS485_PRESENT", "ETH_PRESENT", "BATTERY_PASSPORT_ENABLE",
    "MQTT_REPORT_VERSION",
)

_LIGNE_CONFIG = re.compile(r"^CONFIG_([A-Z0-9_]+)=(.*)$")
_LIGNE_ABSENTE = re.compile(r"^# CONFIG_([A-Z0-9_]+) is not set$")


def lire_zenconfig(texte: Any) -> dict[str, Any]:
    """Clés utiles d'un fichier sdkconfig : « y » → True, nombres → int."""
    if not isinstance(texte, str):
        return {}
    config: dict[str, Any] = {}
    for ligne in texte.splitlines():
        ligne = ligne.strip()
        if m := _LIGNE_ABSENTE.match(ligne):
            if m.group(1) in ZENCONFIG_RETENUS:
                config[m.group(1)] = False
            continue
        m = _LIGNE_CONFIG.match(ligne)
        if not m or m.group(1) not in ZENCONFIG_RETENUS:
            continue
        valeur = m.group(2)
        if valeur == "y":
            config[m.group(1)] = True
        elif re.fullmatch(r"-?[0-9]+", valeur):
            config[m.group(1)] = int(valeur)
        else:
            config[m.group(1)] = valeur.strip('"')
    return config


# ---- Device.GetPack : passeport batterie ----

# Les 43 champs du passeport, dans l'ordre de la console Zendure
# (battery_passport.c).
CHAMPS_PASSEPORT = (
    # Santé et performances
    "batCapDegRatePct", "socePct", "batSysSocPct", "soc20PowerFadeRatePct",
    "soc80PowerFadeRatePct", "batRatePwrWithEngRatio", "batInitRtePct",
    "batCycleLife50RtePct", "batRemRtePct", "batRteFadePct",
    "curSelfDischChangeTrendPct", "interResChangeRatePct", "batCalendarLifeYears",
    "batCycleLifeTestPwrRate", "batCapEndThrdPct",
    # Puissance, capacité et tension
    "soc20InitPowerW", "soc80InitPowerW", "soc20RemPowerW", "soc80RemPowerW",
    "batMaxAvlPowerW", "batAccuChDischTotalEngkWh", "batAccuChDischTotalCapAh",
    "batRateCapAh", "batRemCapAh", "batRateEngkWh", "batRemAvlEngkWh",
    "batSysMinVoltV", "batSysMaxVoltV", "batSysRateVoltV",
    # Vieillissement
    "initSelfDischRatePct", "curSelfDischRatePct", "initInterResmOhm",
    "batCycleLifeNbr", "batCycleNbr",
    # Températures et événements
    "batTempInforDegC", "staticTempLowLmtDegC", "staticTempHighLmtDegC",
    "aboveUpExtrTempTimeMin", "belowLoExtrTempTimeMin", "aboveUpExtrTempChTimeMin",
    "belowLoExtrTempChTimeMin", "deepDischCountNbr", "overChCountNbr",
)

# Constantes d'usine : capacité, énergie et tension nominales, durée de vie
# en cycles. Elles ne peuvent pas valoir 0 sur une batterie en service :
# toutes à 0 ensemble, c'est un passeport retourné mais non alimenté.
CHAMPS_REMPLIS = ("batRateCapAh", "batRateEngkWh", "batSysRateVoltV", "batCycleLifeNbr")


def nombre(valeur: Any) -> float | None:
    if isinstance(valeur, bool):
        return None
    try:
        return float(valeur)
    except (TypeError, ValueError):
        return None


def passeport_rempli(pack: dict[str, Any]) -> bool:
    return all((nombre(pack.get(c)) or 0) > 0 for c in CHAMPS_REMPLIS)


def champs_passeport_presents(pack: dict[str, Any]) -> list[str]:
    return [c for c in CHAMPS_PASSEPORT if c in pack]


def passeport_non_alimente(pack: Any) -> bool:
    """Passeport retourné mais non alimenté : le symptôme réel.

    Le pack est là, les champs du passeport aussi, mais toutes les
    constantes d'usine (CHAMPS_REMPLIS) valent 0 ou manquent. À distinguer
    d'un pack sans aucun champ de passeport (non pris en charge).
    """
    if not isinstance(pack, dict) or not champs_passeport_presents(pack):
        return False
    return all(not nombre(pack.get(c)) for c in CHAMPS_REMPLIS)


def message_non_alimente(pack: dict[str, Any]) -> str:
    return (f"passeport retourné mais non alimenté : "
            f"{len(champs_passeport_presents(pack))} champs présents, "
            f"toutes les constantes d'usine à 0")


# Après un démarrage, le BMS vide le passeport et ne le redonne qu'un moment
# après (40 min environ, constaté le 17/12/2026 ; encore vide à 43 min le
# 18/12) : pendant ce délai, un passeport vide ou absent est l'état normal,
# pas une anomalie. 15 min : assez pour ne pas crier à chaque démarrage (une
# trentaine par nuit lors des redémarrages en rafale), assez court pour
# signaler l'anormal. La durée réelle reste donnée par vide_depuis_min et par
# le bloc ticket.
DELAI_PASSEPORT_S = 15 * 60


def coherence_packs(pack_num: Any, pack_data: Any,
                    depuis_demarrage_s: float | None = None) -> str | None:
    """Le rapport et Device.GetPack disent-ils la même chose des packs ?

    Cas réel (BMS 1.0.51) : les packs sont là, les 43 champs du passeport
    aussi, mais toutes les constantes d'usine valent 0. Cas plus rares :
    packNum (rapport de propriétés) annonce des packs que Device.GetPack ne
    retourne pas, ou des packs sans aucun champ de passeport (non pris en
    charge, comme le dit la console). Chaque anomalie est listée, séparée
    par « ; ». None : rien à signaler, ou batterie démarrée depuis moins de
    DELAI_PASSEPORT_S (`depuis_demarrage_s`, None si inconnu : on signale).
    """
    if depuis_demarrage_s is not None and depuis_demarrage_s < DELAI_PASSEPORT_S:
        return None
    packs = [p for p in pack_data if isinstance(p, dict)] if isinstance(pack_data, list) else []
    n = nombre(pack_num)
    annonces = int(n) if n is not None else None
    anomalies: list[str] = []
    if annonces is not None and annonces >= 1 and not packs:
        anomalies.append(
            f"{annonces} pack(s) annoncé(s) par le rapport, aucun retourné par Device.GetPack")
    elif annonces is not None and annonces > len(packs) >= 1:
        anomalies.append(
            f"{annonces} pack(s) annoncé(s) par le rapport, {len(packs)} retourné(s) "
            "par Device.GetPack")
    if packs and not any(champs_passeport_presents(p) for p in packs):
        anomalies.append("Device.GetPack ne contient aucun champ de passeport : non pris en charge")
    for i, pack in enumerate(packs):
        if passeport_non_alimente(pack):
            prefixe = f"pack {i + 1} : " if len(packs) > 1 else ""
            anomalies.append(prefixe + message_non_alimente(pack))
    return " ; ".join(anomalies) or None


def _iso(t: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ticket_passeport(versions: dict[str, str], demarrage: float | None,
                     pack_data: Any, vides: dict[str, float],
                     maintenant: float) -> list[str] | None:
    """Défaut du passeport, prêt à coller dans un ticket fabricant (anglais).

    Version des firmwares, dernier démarrage connu, depuis quand les
    constantes d'usine sont à 0, et les champs concernés. Aucun numéro de
    série : à ajouter soi-même dans le ticket. None : rien à signaler.
    """
    packs = [p for p in pack_data if isinstance(p, dict)] if isinstance(pack_data, list) else []
    concernes = [(i, p) for i, p in enumerate(packs) if passeport_non_alimente(p)]
    if not concernes:
        return None
    lignes = [
        "Battery passport returned but not populated (local RPC Device.GetPack)",
        "Firmware: " + (", ".join(f"{m} {v}" for m, v in versions.items()) or "unknown"),
        "Last boot (network module uptime): " + (_iso(demarrage) if demarrage else "unknown"),
    ]
    for i, pack in concernes:
        presents = champs_passeport_presents(pack)
        constantes = [c for c in CHAMPS_REMPLIS if not nombre(pack.get(c))]
        autres = [c for c in presents if c not in CHAMPS_REMPLIS and nombre(pack.get(c)) == 0]
        depuis = vides.get(str(pack.get("sn")))
        duree = (f"{int((maintenant - depuis) // 60)} min (first seen {_iso(depuis)})"
                 if depuis is not None else "unknown")
        lignes += [
            f"Pack {i + 1}: {len(presents)}/{len(CHAMPS_PASSEPORT)} passport fields present",
            f"Pack {i + 1}: factory constants at 0 or missing since {duree}: "
            + ", ".join(constantes),
            f"Pack {i + 1}: other fields at 0 ({len(autres)}): " + ", ".join(autres),
        ]
    return lignes


def _ecart_relatif(a: float, b: float) -> float:
    return abs(a - b) / max(abs(b), 1e-9)


def verifier_passeport(pack: dict[str, Any], capacite_kwh: float | None) -> list[str]:
    """Incohérences d'un passeport rempli. Liste vide : on peut le croire.

    `capacite_kwh` : capacité nominale du pack selon l'intégration (préfixe du
    numéro de série), pour un recoupement indépendant du BMS.
    """
    v = {c: nombre(pack.get(c)) for c in (
        "batRateCapAh", "batRemCapAh", "batRateEngkWh", "batSysRateVoltV",
        "batSysMinVoltV", "batSysMaxVoltV", "batSysSocPct", "socLevel",
        "batTempInforDegC", "maxTemp", "batCycleNbr", "batAccuChDischTotalEngkWh",
        "batCapDegRatePct")}
    anomalies = []

    # Le SOC du passeport et celui du pack, dans la même réponse.
    if v["batSysSocPct"] is not None and v["socLevel"] is not None \
            and abs(v["batSysSocPct"] - v["socLevel"]) > 5:
        anomalies.append(
            f"SOC du passeport {v['batSysSocPct']:g} % pour un pack à {v['socLevel']:g} %")

    # Énergie nominale = capacité (Ah) × tension nominale.
    if v["batRateCapAh"] and v["batSysRateVoltV"] and v["batRateEngkWh"] and _ecart_relatif(
            v["batRateCapAh"] * v["batSysRateVoltV"] / 1000, v["batRateEngkWh"]) > 0.10:
        anomalies.append(
            f"{v['batRateCapAh']:g} Ah × {v['batSysRateVoltV']:g} V ne font pas "
            f"{v['batRateEngkWh']:g} kWh")

    # Capacité nominale : celle du BMS contre celle de l'intégration.
    if capacite_kwh and v["batRateEngkWh"] and _ecart_relatif(
            v["batRateEngkWh"], capacite_kwh) > 0.15:
        anomalies.append(
            f"capacité nominale {v['batRateEngkWh']:g} kWh selon le BMS, "
            f"{capacite_kwh:g} kWh pour ce modèle de pack")

    if v["batRemCapAh"] is not None and v["batRateCapAh"] \
            and v["batRemCapAh"] > v["batRateCapAh"] * 1.02:
        anomalies.append("capacité restante supérieure à la capacité nominale")

    if v["batCapDegRatePct"] is not None and not 0 <= v["batCapDegRatePct"] <= 100:
        anomalies.append(f"dégradation hors bornes ({v['batCapDegRatePct']:g} %)")

    # Dégradation déclarée contre capacités déclarées.
    if v["batCapDegRatePct"] is not None and v["batRemCapAh"] is not None and v["batRateCapAh"] \
            and abs((1 - v["batRemCapAh"] / v["batRateCapAh"]) * 100
                    - v["batCapDegRatePct"]) > 5:
        anomalies.append(
            f"dégradation {v['batCapDegRatePct']:g} % mais capacité restante "
            f"{v['batRemCapAh']:g} Ah sur {v['batRateCapAh']:g} Ah")

    if v["batSysMinVoltV"] and v["batSysMaxVoltV"] and v["batSysRateVoltV"] \
            and not v["batSysMinVoltV"] <= v["batSysRateVoltV"] <= v["batSysMaxVoltV"]:
        anomalies.append("tension nominale hors de la plage min–max")

    # Température du passeport contre celle du pack (dixièmes de kelvin).
    if v["batTempInforDegC"] is not None and v["maxTemp"] \
            and abs(v["batTempInforDegC"] - (v["maxTemp"] - 2731) / 10) > 10:
        anomalies.append(
            f"température {v['batTempInforDegC']:g} °C contre "
            f"{(v['maxTemp'] - 2731) / 10:g} °C mesurés sur le pack")

    # Cycles déclarés contre énergie échangée : un cycle complet fait passer
    # deux fois la capacité nominale (charge puis décharge). Tolérance large :
    # le BMS compte aussi les cycles partiels à sa façon.
    if v["batCycleNbr"] is not None and v["batAccuChDischTotalEngkWh"] and v["batRateEngkWh"]:
        equivalents = v["batAccuChDischTotalEngkWh"] / (2 * v["batRateEngkWh"])
        if not equivalents * 0.5 - 5 <= v["batCycleNbr"] <= equivalents * 2 + 5:
            anomalies.append(
                f"{v['batCycleNbr']:g} cycles déclarés pour {equivalents:.0f} cycles "
                "équivalents d'énergie échangée")
    return anomalies


def _champ(pack: dict[str, Any], cle: str) -> float | int | None:
    n = nombre(pack.get(cle))
    if n is None:
        return None
    return int(n) if n == int(n) else round(n, 2)


def resume_passeport(pack: dict[str, Any]) -> dict[str, Any]:
    """Valeurs retenues, telles que le BMS les donne, avec des noms lisibles."""
    return {
        "cycles": _champ(pack, "batCycleNbr"),
        "energie_echangee_kwh": _champ(pack, "batAccuChDischTotalEngkWh"),
        "charge_echangee_ah": _champ(pack, "batAccuChDischTotalCapAh"),
        "capacite_nominale_ah": _champ(pack, "batRateCapAh"),
        "capacite_restante_ah": _champ(pack, "batRemCapAh"),
        "energie_nominale_kwh": _champ(pack, "batRateEngkWh"),
        "energie_restante_kwh": _champ(pack, "batRemAvlEngkWh"),
        "degradation_pct": _champ(pack, "batCapDegRatePct"),
        "tension_nominale_v": _champ(pack, "batSysRateVoltV"),
        "tension_min_v": _champ(pack, "batSysMinVoltV"),
        "tension_max_v": _champ(pack, "batSysMaxVoltV"),
        "temperature_c": _champ(pack, "batTempInforDegC"),
        "decharges_profondes": _champ(pack, "deepDischCountNbr"),
        "surcharges": _champ(pack, "overChCountNbr"),
        "minutes_trop_chaud": _champ(pack, "aboveUpExtrTempTimeMin"),
        "minutes_trop_froid": _champ(pack, "belowLoExtrTempTimeMin"),
        "minutes_charge_trop_chaud": _champ(pack, "aboveUpExtrTempChTimeMin"),
        "minutes_charge_trop_froid": _champ(pack, "belowLoExtrTempChTimeMin"),
        # Constantes de fiche technique, données par le BMS.
        "cycles_garantis": _champ(pack, "batCycleLifeNbr"),
        "duree_de_vie_ans": _champ(pack, "batCalendarLifeYears"),
        "fin_de_vie_capacite_pct": _champ(pack, "batCapEndThrdPct"),
        "temperature_stockage_min_c": _champ(pack, "staticTempLowLmtDegC"),
        "temperature_stockage_max_c": _champ(pack, "staticTempHighLmtDegC"),
    }
