"""Grandeurs à mémoire : compteurs, statistiques du jour, santé des packs.

L'appareil ne fournit aucun compteur cumulé, aucune statistique et aucun
indicateur de santé. La version YAML les reconstruisait avec les plateformes
« integration », « utility_meter », « history_stats », « statistics » et une
automatisation. Tout est réuni ici, en logique pure et sans dépendance à Home
Assistant, pour pouvoir le tester sur n'importe quelle machine.

L'état se sérialise en dictionnaire (en_dict / depuis_dict) : le coordinateur
le confie au stockage de Home Assistant, et rien n'est perdu au redémarrage.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from .calculs import (
    capacite_pack,
    efficacite_charge,
    efficacite_decharge,
    puissance_batterie_nette,
    rendement_plausible,
)

NB_PACKS_MAX = 4

# Au-delà de cet écart entre deux relevés (HA arrêté, batterie muette), la
# puissance de l'intervalle est inconnue : on ne l'intègre pas plutôt que
# d'inventer de l'énergie.
ECART_MAX_S = 120

# Moyennes « 24 h » des rendements : sur 7 jours, comme la version YAML (la
# mesure n'est possible qu'en charge réseau sans PV, une fenêtre de 24 h
# restait souvent vide).
FENETRE_RENDEMENT_S = 7 * 86400

# Santé : il faut avoir parcouru au moins 25 points de SOC depuis le repère.
DELTA_SOC_SANTE = 25
PLAUSIBLE_MIN, PLAUSIBLE_MAX = 0.4, 1.3

# Redémarrages du module réseau, d'après l'uptime de Sys.GetStatus (lu toutes
# les 60 s).
#
# Détection. Dans une même session de Home Assistant, on compare la
# progression de l'uptime au temps écoulé mesuré par l'horloge MONOTONE du
# système : redémarrage si l'uptime a moins avancé que ce temps, à
# TOLERANCE_DEMARRAGE_S près. L'heure murale n'intervient pas : un saut
# d'horloge (synchronisation NTP d'une machine sans horloge sauvegardée,
# heure corrigée à la main) ne fabrique aucun redémarrage. Pour la première
# lecture d'une session (l'horloge monotone repart avec Home Assistant), on
# compare l'instant de démarrage (heure murale − uptime) au dernier connu,
# sauvegardé : c'est ainsi qu'un redémarrage survenu pendant un arrêt de HA
# est vu au retour.
#
# Instant. L'horodatage de lecture est l'ARRIVÉE de la réponse : l'uptime a
# été mesuré par la batterie entre l'envoi et l'arrivée, donc le vrai
# démarrage est compris entre (instant − durée de la requête − 1 s, uptime
# tronqué) et l'instant retenu. La durée de la requête est gardée avec chaque
# redémarrage : c'est l'incertitude de sa phase, explicite. L'instant retenu
# est celui de la première détection, figé ensuite.
#
# Sauts d'horloge. Écart entre le temps écoulé à l'heure murale et à
# l'horloge monotone entre deux lectures, au-delà de SEUIL_SAUT_HORLOGE_S.
# Journalisés : les instants figés de part et d'autre d'un saut ne sont plus
# sur le même référentiel, et l'analyse de phase doit pouvoir les écarter
# au lieu de les prendre pour un réancrage de la minuterie de la batterie.
# Cas attendu, pas une anomalie : un démarrage à froid d'un Raspberry Pi
# sans pile RTC repart avec une heure périmée que NTP corrige peu après, ce
# qui produit un saut à chaque fois. Un redémarrage de HA conserve l'heure.
#
# Deux limites, connues et assumées :
# - deux redémarrages séparés de moins de TOLERANCE_DEMARRAGE_S sont
#   fusionnés en un seul. Pour que ça ne passe pas inaperçu si des rafales
#   se resserraient, les intervalles détectés sous SEUIL_INTERVALLE_COURT_S
#   sont exposés en attribut (intervalles_courts) ;
# - au plus un redémarrage est compté par intervalle entre deux lectures de
#   l'uptime : Home Assistant arrêté deux heures, cinq redémarrages pendant
#   ce temps n'en font qu'un. Et si l'heure murale saute pendant que HA est
#   arrêté, la première lecture au retour peut se tromper (aucune horloge
#   monotone ne couvre l'arrêt).
TOLERANCE_DEMARRAGE_S = 30
SEUIL_INTERVALLE_COURT_S = 60
SEUIL_SAUT_HORLOGE_S = 2.0
SAUTS_GARDES = 20
# Deux mesures distinctes, chacune sous son nom :
# - latence : durée de la requête Sys.GetStatus, de l'envoi à la réponse ;
# - variation : écart entre deux instants de démarrage recalculés successifs
#   sans redémarrage détecté. La batterie mesure son uptime à un moment de
#   la requête. La lecture étant datée à l'arrivée, l'attente AVANT cette
#   mesure disparaît de la variation ; restent la troncature de l'uptime
#   (1 s) et l'attente APRÈS la mesure. Une variation durablement au-dessus
#   de 1 s dit donc que la batterie tarde à répondre après avoir mesuré :
#   c'est un comportement du firmware, pas un défaut de l'instrumentation.
# Les VALEURS_GARDEES plus grandes de chacune, et non un maximum : une valeur
# isolée (variation : redémarrage fusionné de moins de 30 s ; latence :
# batterie saturée) reste visible à côté des autres. La variation ne compte
# qu'entre deux lectures à moins de ECART_VARIATION_MAX_S d'intervalle.
ECART_VARIATION_MAX_S = 600
VALEURS_GARDEES = 5
REDEMARRAGES_MAX = 200

# Cumuls du registre d'énergie (Energy.GetLedger) qui reculent : chaque recul
# est relevé tel quel (ampleur, retombée à zéro ou non, séquence, registre
# prêt ou non), sans décider dans le code s'il s'agit d'une corruption ou
# d'une remise à zéro. On classera sur les données.
RECULS_GARDES = 50


UNITES_REGISTRE = (("valueMs", 1), ("wattMinutes", 60000))


def _entier_exact(valeur: Any) -> int | None:
    """Entier lu sans perte : chaîne de chiffres, nombre JSON, « 123.0 » ou
    « 1.5e10 ». Decimal et non float : les W·ms dépassent vite 2^53, au-delà
    duquel un float n'est plus exact. None si illisible ou non entier."""
    if valeur is None or isinstance(valeur, bool):
        return None
    try:
        d = Decimal(str(valeur).strip())
    except InvalidOperation:
        return None
    if not d.is_finite() or d != d.to_integral_value():
        return None
    return int(d)


def _cumuls_canal(canal: dict[str, Any]) -> dict[str, int]:
    """Cumuls lisibles d'un canal du registre, en W·ms, par unité d'origine.

    valueMs est préféré pour comparer : wattMinutes, tronqué à la minute,
    cacherait un recul de moins de 1 W·min.
    """
    cumuls = {}
    for champ, facteur in UNITES_REGISTRE:
        n = _entier_exact(canal.get(champ))
        if n is not None:
            cumuls[champ] = n * facteur
    return cumuls


def _f(source: dict[str, Any], cle: str) -> float:
    try:
        return float(source.get(cle, 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def puissance_dc_pack(pack: dict[str, Any]) -> float:
    """Puissance DC signée d'un pack, + charge / − décharge.

    packData.power n'est qu'une magnitude : le sens vient du courant, un
    entier 16 bits non signé (65534 = −0,2 A).
    """
    c = _f(pack, "batcur")
    courant = ((c - 65536) if c > 32767 else c) / 10
    return round(_f(pack, "totalVol") / 100 * courant, 1)


def _pack_neuf() -> dict[str, float]:
    return {"energie_dc": 0.0, "ancre_soc": -1.0, "ancre_energie": 0.0, "capacite": 0.0}


class Memoire:
    """État cumulé de l'installation, mis à jour à chaque relevé."""

    def __init__(self) -> None:
        self.energie_chargee = 0.0      # kWh, côté AC du pack (outputPackPower)
        self.energie_dechargee = 0.0    # kWh (packInputPower)
        self.energie_pv = 0.0           # kWh (solarInputPower)
        self.pv_jour = 0.0              # kWh depuis minuit
        self.jour = ""                  # date locale du compteur du jour
        self.commutations_charge = 0
        self.commutations_decharge = 0
        # Bascules du RELAIS charge <-> décharge (changements d'acMode). À ne
        # pas confondre avec les commutations, qui comptent aussi chaque
        # reprise depuis le repos, sans que le relais bouge.
        self.bascules_relais = 0
        self.zero_soutirage_s = 0.0
        self.rendement_charge: float | None = None
        self.rendement_decharge: float | None = None
        self.seaux_charge: dict[str, list[float]] = {}     # heure -> [somme, nombre]
        self.seaux_decharge: dict[str, list[float]] = {}
        self.derniere_calibration: str | None = None
        self.packs = [_pack_neuf() for _ in range(NB_PACKS_MAX)]
        self.amorcee = False            # reprise des valeurs YAML déjà faite
        # Redémarrages du module réseau : instants (horodatage Unix, au
        # dixième, pas arrondis à la minute : la phase dans le cycle de 3 min
        # en dépend), chacun figé à sa première détection.
        self.redemarrages: list[float] = []
        # Durée (s) de la requête qui a détecté chacun, même ordre : le vrai
        # instant est entre (instant − durée − 1 s) et l'instant retenu.
        # None : durée inconnue.
        self.redemarrages_duree_s: list[float | None] = []
        self.redemarrages_jour = 0
        self.redemarrages_total = 0
        # Démarrage en cours, figé à sa première observation (référence ou
        # redémarrage détecté)...
        self.dernier_demarrage: float | None = None
        # ... et démarrage recalculé à la dernière lecture, qui sert seulement
        # à comparer deux lectures consécutives : la dérive de l'horloge de la
        # batterie ne s'accumule pas sur une longue durée de fonctionnement.
        self.demarrage_lu: float | None = None
        # Plus grandes variations observées entre deux instants recalculés
        # successifs sans redémarrage (s, du plus grand au plus petit), et
        # nombre de comparaisons qui les ont mesurées.
        self.variations_max: list[float] = []
        self.variation_mesures = 0
        # Plus grandes latences de Sys.GetStatus (s), et nombre de mesures.
        self.latences_max: list[float] = []
        self.latence_mesures = 0
        # Sauts de l'heure murale détectés : [{"instant", "saut_s"}].
        self.sauts_horloge: list[dict[str, float]] = []
        self.sauts_horloge_total = 0
        # Registre d'énergie : derniers cumuls vus par canal et par unité
        # ({"valueMs": W·ms, "wattMinutes": W·ms}), dernière séquence, reculs.
        # Une base par unité : une lecture sans valueMs ne remet pas à zéro
        # la comparaison en valueMs.
        self.cumuls_registre: dict[str, dict[str, int]] = {}
        self.sequence_registre: int | None = None
        self.reculs_registre: list[dict[str, Any]] = []
        self.reculs_registre_total = 0
        # Relevé précédent : volontairement NON sauvegardé, pour ne jamais
        # intégrer à travers un redémarrage de Home Assistant.
        self._prec: dict[str, Any] | None = None
        self._prec_reseau: tuple[float, bool] | None = None
        self._soc_prec: float | None = None
        self._etat_prec: str | None = None
        self._ac_mode_prec: int | None = None
        self._uptime_lu_a: float | None = None
        self._uptime_prec: float | None = None
        self._uptime_mono: float | None = None
        self.derniere_latence_s: float | None = None
        self._registre_lu_a: float | None = None

    # -- persistance ---------------------------------------------------------

    _CHAMPS = ("energie_chargee", "energie_dechargee", "energie_pv", "pv_jour", "jour",
               "commutations_charge", "commutations_decharge", "bascules_relais",
               "zero_soutirage_s",
               "rendement_charge", "rendement_decharge", "seaux_charge", "seaux_decharge",
               "derniere_calibration", "packs", "amorcee",
               "redemarrages", "redemarrages_duree_s", "redemarrages_jour",
               "redemarrages_total", "dernier_demarrage", "demarrage_lu",
               "variations_max", "variation_mesures", "latences_max", "latence_mesures",
               "sauts_horloge", "sauts_horloge_total",
               "cumuls_registre", "sequence_registre", "reculs_registre",
               "reculs_registre_total")

    def en_dict(self) -> dict[str, Any]:
        return {cle: getattr(self, cle) for cle in self._CHAMPS}

    @classmethod
    def depuis_dict(cls, donnees: dict[str, Any] | None) -> "Memoire":
        m = cls()
        for cle in cls._CHAMPS:
            if donnees and cle in donnees:
                setattr(m, cle, donnees[cle])
        while len(m.packs) < NB_PACKS_MAX:
            m.packs.append(_pack_neuf())
        # Durées alignées sur les instants, quoi que contienne la sauvegarde.
        n = len(m.redemarrages)
        durees = [None] * n + list(m.redemarrages_duree_s)
        m.redemarrages_duree_s = durees[len(durees) - n:]
        # Ancien format du registre : [valeur, unité].
        for nom, base in list(m.cumuls_registre.items()):
            if isinstance(base, list) and len(base) == 2:
                m.cumuls_registre[nom] = {str(base[1]): base[0]}
            elif not isinstance(base, dict):
                del m.cumuls_registre[nom]
        return m

    def amorcer(self, valeurs: dict[str, Any]) -> list[str]:
        """Reprend les dernières valeurs de la version YAML.

        Sans cela, un compteur d'énergie repartirait de zéro : pour un
        capteur « total », Home Assistant y verrait une chute de plusieurs
        centaines de kWh, et le tableau Énergie un trou impossible à combler.
        Retourne les grandeurs effectivement reprises.
        """
        reprises = []
        for cle in ("energie_chargee", "energie_dechargee", "energie_pv",
                    "rendement_charge", "rendement_decharge"):
            v = _nombre(valeurs.get(cle))
            # Un rendement mesuré à trop faible puissance par la version YAML
            # (35 % en charge, par exemple) ne doit pas être reconduit.
            if v is not None and (not cle.startswith("rendement") or rendement_plausible(v)):
                setattr(self, cle, v)
                reprises.append(cle)
        if isinstance(valeurs.get("derniere_calibration"), str):
            self.derniere_calibration = valeurs["derniere_calibration"]
            reprises.append("derniere_calibration")
        for i, pack in enumerate(self.packs):
            for champ in ("energie_dc", "ancre_soc", "ancre_energie", "capacite"):
                v = _nombre(valeurs.get(f"pack_{i + 1}_{champ}"))
                if v is not None:
                    pack[champ] = v
                    reprises.append(f"pack_{i + 1}_{champ}")
        self.amorcee = True
        return reprises

    # -- mise à jour ---------------------------------------------------------

    def mettre_a_jour(self, donnees, maintenant: datetime) -> None:
        """Intègre un relevé du coordinateur (objet Donnees)."""
        t = maintenant.timestamp()
        jour = maintenant.date().isoformat()
        if jour != self.jour:
            self.jour = jour
            self.pv_jour = 0.0
            self.commutations_charge = self.commutations_decharge = 0
            self.bascules_relais = 0
            self.zero_soutirage_s = 0.0
            self.redemarrages_jour = 0

        self._zero_soutirage(donnees.reseau, t)
        self._redemarrages(donnees)
        self._reculs_registre(donnees)

        if not donnees.batterie_joignable:
            self._prec = None
            return

        p = donnees.proprietes
        packs = donnees.packs
        releve = {
            "t": t,
            "charge": _f(p, "outputPackPower"),
            "decharge": _f(p, "packInputPower"),
            "pv": _f(p, "solarInputPower"),
            "dc": [puissance_dc_pack(pk) for pk in packs[:NB_PACKS_MAX]],
        }
        prec = self._prec
        if prec is not None and 0 < t - prec["t"] <= ECART_MAX_S:
            dt_h = (t - prec["t"]) / 3600
            # Méthode « gauche », comme la version YAML : la puissance du
            # relevé précédent vaut pour tout l'intervalle.
            self.energie_chargee += prec["charge"] * dt_h / 1000
            self.energie_dechargee += prec["decharge"] * dt_h / 1000
            gain_pv = prec["pv"] * dt_h / 1000
            self.energie_pv += gain_pv
            self.pv_jour += gain_pv
            # Packs : trapèzes, comme la version YAML.
            for i in range(min(len(prec["dc"]), len(releve["dc"]))):
                self.packs[i]["energie_dc"] += (prec["dc"][i] + releve["dc"][i]) / 2 * dt_h
        self._prec = releve

        self._rendements(p, packs, t)
        self._calibration(_f(p, "electricLevel"), maintenant)
        self._commutations(-puissance_batterie_nette(p))
        self._bascules_relais(p.get("acMode"))
        self._sante(packs)

    def _redemarrages(self, donnees) -> None:
        """Repère un redémarrage du module réseau à chaque nouvelle lecture
        de Sys.GetStatus (voir TOLERANCE_DEMARRAGE_S pour la méthode et ses
        limites).

        Le tout premier démarrage connu sert de référence : ce n'est pas un
        redémarrage constaté. Une réponse gardée en cache (batterie muette)
        n'est pas relue : son horodatage ne change pas. L'instant conservé est
        celui de la première détection ; il n'est jamais réécrit par les
        lectures suivantes du même démarrage.
        """
        console = getattr(donnees, "console", None) or {}
        statut = console.get("Sys.GetStatus") or {}
        uptime = statut.get("uptimeS")
        lu_a = (getattr(donnees, "console_lue_a", None) or {}).get("Sys.GetStatus")
        if isinstance(uptime, bool) or _nombre(uptime) is None or _nombre(lu_a) is None:
            return
        if lu_a == self._uptime_lu_a:
            return
        mono = _nombre((getattr(donnees, "console_lue_mono", None) or {}).get("Sys.GetStatus"))
        duree = _nombre((getattr(donnees, "console_duree_s", None) or {}).get("Sys.GetStatus"))
        uptime, lu_a = float(uptime), float(lu_a)
        lu_prec, uptime_prec, mono_prec = self._uptime_lu_a, self._uptime_prec, self._uptime_mono
        self._uptime_lu_a, self._uptime_prec, self._uptime_mono = lu_a, uptime, mono
        if duree is not None:
            self._mesurer_latence(duree)

        demarrage = round(lu_a - uptime, 1)
        precedent = self.demarrage_lu
        self.demarrage_lu = demarrage
        if precedent is None:
            self.dernier_demarrage = demarrage
            return
        if mono is not None and mono_prec is not None and uptime_prec is not None:
            # Même session : horloge monotone, insensible à l'heure murale.
            ecoule = mono - mono_prec
            ecart = ecoule - (uptime - uptime_prec)
            self._detecter_saut(lu_a, (lu_a - float(lu_prec)) - ecoule)
        else:
            # Première lecture de la session : seule l'heure murale relie
            # cette lecture à la précédente.
            ecoule = None if lu_prec is None else lu_a - float(lu_prec)
            ecart = demarrage - precedent
        if ecart <= TOLERANCE_DEMARRAGE_S:
            self._mesurer_variation(ecart, ecoule)
            return
        self.dernier_demarrage = demarrage
        self.redemarrages.append(demarrage)
        self.redemarrages_duree_s.append(None if duree is None else round(duree, 2))
        del self.redemarrages[:-REDEMARRAGES_MAX]
        del self.redemarrages_duree_s[:-REDEMARRAGES_MAX]
        self.redemarrages_jour += 1
        self.redemarrages_total += 1

    def _detecter_saut(self, instant: float, saut: float) -> None:
        if abs(saut) <= SEUIL_SAUT_HORLOGE_S:
            return
        self.sauts_horloge.append({"instant": instant, "saut_s": round(saut, 1)})
        del self.sauts_horloge[:-SAUTS_GARDES]
        self.sauts_horloge_total += 1

    @property
    def variation_max_s(self) -> float | None:
        return self.variations_max[0] if self.variations_max else None

    @property
    def latence_max_s(self) -> float | None:
        return self.latences_max[0] if self.latences_max else None

    @staticmethod
    def _garder(valeurs: list[float], valeur: float) -> list[float]:
        return sorted(valeurs + [valeur], reverse=True)[:VALEURS_GARDEES]

    def _mesurer_variation(self, ecart: float, ecoule: float | None) -> None:
        """Retient les plus grandes variations sans redémarrage, en valeur
        absolue.

        Ce qu'elle mesure (voir VALEURS_GARDEES) : la troncature de l'uptime
        et l'attente de la batterie APRÈS avoir mesuré son uptime, pas celle
        d'avant. Au-dessus de 1 s durablement : comportement du firmware.

        Ignoré si la lecture précédente n'est pas de cette session ou date de
        plus de ECART_VARIATION_MAX_S, et si l'écart dépasse la tolérance
        (uptime qui avance plus vite que le temps : ce n'est pas du bruit).
        """
        if ecoule is None or ecoule > ECART_VARIATION_MAX_S:
            return
        if abs(ecart) > TOLERANCE_DEMARRAGE_S:
            return
        self.variation_mesures += 1
        self.variations_max = self._garder(self.variations_max, round(abs(ecart), 1))

    def _mesurer_latence(self, duree: float) -> None:
        self.derniere_latence_s = round(duree, 2)
        self.latence_mesures += 1
        self.latences_max = self._garder(self.latences_max, round(duree, 2))

    def sauts_horloge_entre(self, debut: float, fin: float) -> int:
        """Sauts d'horloge détectés entre deux instants (horodatages Unix)."""
        return sum(1 for s in self.sauts_horloge if debut <= s.get("instant", 0) <= fin)

    def _reculs_registre(self, donnees) -> None:
        """Relève chaque cumul du registre d'énergie qui recule.

        Seule une nouvelle lecture d'Energy.GetLedger est comparée, canal par
        canal, et toujours dans la même unité : valueMs (W·ms) si la lecture
        et la base l'ont tous deux, sinon wattMinutes. Chaque unité garde sa
        propre base : une lecture privée de valueMs est comparée en
        wattMinutes sans effacer la base en valueMs, qui resservira à la
        lecture suivante. Le premier relevé d'un canal sert de référence. Les
        cumuls sont sauvegardés : un recul survenu pendant un arrêt de Home
        Assistant est vu au retour.
        """
        console = getattr(donnees, "console", None) or {}
        lues = getattr(donnees, "console_lue_a", None) or {}
        registre = console.get("Energy.GetLedger") or {}
        lu_a = lues.get("Energy.GetLedger")
        if not registre or _nombre(lu_a) is None or lu_a == self._registre_lu_a:
            return
        self._registre_lu_a = lu_a
        sequence = registre.get("sequence")
        if isinstance(sequence, bool) or not isinstance(sequence, int):
            sequence = None
        for canal in registre.get("channels") or []:
            if not isinstance(canal, dict) or not canal.get("name"):
                continue
            lus = _cumuls_canal(canal)
            if not lus:
                continue
            nom = str(canal["name"])
            bases = self.cumuls_registre.setdefault(nom, {})
            unite = next((u for u, _ in UNITES_REGISTRE if u in lus and u in bases), None)
            avant = bases.get(unite) if unite else None
            apres = lus.get(unite) if unite else None
            bases.update(lus)
            if avant is None or apres >= avant:
                continue
            self.reculs_registre.append({
                "instant": float(lu_a),
                "canal": nom,
                "unite": unite,
                "avant_wh": round(avant / 3.6e6, 3),
                "apres_wh": round(apres / 3.6e6, 3),
                "recul_wh": round((avant - apres) / 3.6e6, 3),
                "a_zero": apres == 0,
                "pret": registre.get("ready"),
                "sequence_avant": self.sequence_registre,
                "sequence_apres": sequence,
            })
            del self.reculs_registre[:-RECULS_GARDES]
            self.reculs_registre_total += 1
        if sequence is not None:
            self.sequence_registre = sequence

    def _ecarts_redemarrages(self) -> list[float]:
        instants = sorted(self.redemarrages)
        return [b - a for a, b in zip(instants, instants[1:])]

    def intervalles_courts(self, seuil: float = SEUIL_INTERVALLE_COURT_S) -> list[float]:
        """Intervalles détectés sous `seuil` secondes, parmi les redémarrages
        gardés. Non vide : des rafales se resserrent vers la tolérance de
        fusion, et une partie peut déjà échapper au compte."""
        return [round(e, 1) for e in self._ecarts_redemarrages() if e < seuil]

    def ecart_median_redemarrages(self) -> float | None:
        """Écart médian entre redémarrages consécutifs connus, en minutes."""
        ecarts = sorted(self._ecarts_redemarrages())
        if not ecarts:
            return None
        milieu = len(ecarts) // 2
        mediane = ecarts[milieu] if len(ecarts) % 2 else (ecarts[milieu - 1] + ecarts[milieu]) / 2
        return round(mediane / 60, 1)

    def _zero_soutirage(self, reseau: float | None, t: float) -> None:
        # Le temps est attribué à l'état du relevé PRÉCÉDENT, comme history_stats.
        if self._prec_reseau is not None:
            t0, zero = self._prec_reseau
            if zero and 0 < t - t0 <= ECART_MAX_S:
                self.zero_soutirage_s += t - t0
        self._prec_reseau = (t, reseau <= 0) if reseau is not None else None

    def _rendements(self, p: dict[str, Any], packs: list[dict[str, Any]], t: float) -> None:
        heure = str(int(t // 3600))
        for valeur, attribut, seaux in (
            (efficacite_charge(p, packs), "rendement_charge", self.seaux_charge),
            (efficacite_decharge(p, packs), "rendement_decharge", self.seaux_decharge),
        ):
            # Un rendement réel n'est jamais nul : un 0 transitoire se figerait
            # sinon en se faisant passer pour une mesure.
            if valeur is None or valeur <= 0:
                continue
            setattr(self, attribut, valeur)
            seau = seaux.setdefault(heure, [0.0, 0])
            seau[0] += valeur
            seau[1] += 1
        limite = (t - FENETRE_RENDEMENT_S) // 3600
        for seaux in (self.seaux_charge, self.seaux_decharge):
            for h in [h for h in seaux if int(h) < limite]:
                del seaux[h]

    def _calibration(self, soc: float, maintenant: datetime) -> None:
        # Franchissement de 99 % vers le haut, comme le déclencheur YAML.
        if self._soc_prec is not None and self._soc_prec <= 99 < soc:
            self.derniere_calibration = maintenant.isoformat()
        self._soc_prec = soc

    def _commutations(self, puissance: float) -> None:
        etat = "Charge" if puissance > 20 else "Décharge" if puissance < -20 else "Veille"
        if self._etat_prec is not None and etat != self._etat_prec:
            if etat == "Charge":
                self.commutations_charge += 1
            elif etat == "Décharge":
                self.commutations_decharge += 1
        self._etat_prec = etat

    def _bascules_relais(self, ac_mode: Any) -> None:
        # Seules 1 (charge) et 2 (décharge) désignent un sens du relais ; une
        # valeur absente ou autre ne doit ni compter ni effacer la précédente.
        if ac_mode not in (1, 2):
            return
        if self._ac_mode_prec is not None and ac_mode != self._ac_mode_prec:
            self.bascules_relais += 1
        self._ac_mode_prec = ac_mode

    def _sante(self, packs: list[dict[str, Any]]) -> None:
        """Capacité réelle = énergie DC échangée ÷ variation de SOC × 100."""
        for i, pk in enumerate(packs[:NB_PACKS_MAX]):
            if "socLevel" not in pk:
                continue
            etat = self.packs[i]
            soc = _f(pk, "socLevel")
            nrj = etat["energie_dc"]
            if etat["ancre_soc"] < 0:
                etat["ancre_soc"], etat["ancre_energie"] = soc, nrj
                continue
            delta_soc = soc - etat["ancre_soc"]
            if abs(delta_soc) < DELTA_SOC_SANTE:
                continue
            cap = (nrj - etat["ancre_energie"]) / delta_soc * 100
            nom = capacite_pack(pk.get("sn"), pk.get("packType")) * 1000
            if nom > 0 and nom * PLAUSIBLE_MIN < cap < nom * PLAUSIBLE_MAX:
                # Premier passage : valeur brute ; ensuite lissage 70/30.
                etat["capacite"] = round(
                    cap if etat["capacite"] <= 0 else etat["capacite"] * 0.7 + cap * 0.3)
            # Repère replacé dans tous les cas, même mesure rejetée, sinon on
            # resterait bloqué sur un repère faussé.
            etat["ancre_soc"], etat["ancre_energie"] = soc, nrj

    def reinitialiser_sante(self) -> None:
        for etat in self.packs:
            etat["capacite"] = 0.0
            etat["ancre_soc"] = -1.0

    # -- lectures ------------------------------------------------------------

    @property
    def rendement_global(self) -> float | None:
        if self.energie_chargee <= 0.1:
            return None
        return round(self.energie_dechargee / self.energie_chargee * 100, 1)

    @staticmethod
    def _moyenne(seaux: dict[str, list[float]]) -> float | None:
        somme = sum(s for s, _ in seaux.values())
        nombre = sum(n for _, n in seaux.values())
        return round(somme / nombre, 1) if nombre else None

    @property
    def efficacite_charge_7j(self) -> float | None:
        return self._moyenne(self.seaux_charge)

    @property
    def efficacite_decharge_7j(self) -> float | None:
        return self._moyenne(self.seaux_decharge)

    def jours_depuis_calibration(self, maintenant: datetime) -> int | None:
        if not self.derniere_calibration:
            return None
        try:
            depuis = datetime.fromisoformat(self.derniere_calibration)
        except ValueError:
            return None
        return round((maintenant - depuis).total_seconds() / 86400)

    def sante(self, i: int, nominal_kwh: float) -> float | None:
        cap = self.packs[i]["capacite"]
        if cap <= 0 or nominal_kwh <= 0:
            return None
        return round(cap / (nominal_kwh * 1000) * 100, 1)

    def progression_sante(self, packs: list[dict[str, Any]]) -> float:
        """Avancement de la mesure en cours, le plus avancé des packs."""
        meilleur = 0.0
        for i, pk in enumerate(packs[:NB_PACKS_MAX]):
            ancre = self.packs[i]["ancre_soc"]
            if ancre >= 0 and "socLevel" in pk:
                meilleur = max(meilleur, min(abs(_f(pk, "socLevel") - ancre) / DELTA_SOC_SANTE * 100, 100))
        return round(meilleur)


def _nombre(valeur: Any) -> float | None:
    try:
        v = float(valeur)
    except (TypeError, ValueError):
        return None
    return v if v == v else None   # écarte NaN
