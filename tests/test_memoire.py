"""Tests des grandeurs à mémoire : compteurs, statistiques du jour, santé.

Exécutables sans Home Assistant, comme test_calculs.py.

    python tests/test_memoire.py
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types
from datetime import datetime, timedelta, timezone

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOSSIER = os.path.join(RACINE, "custom_components", "zendure_local_pilot")

_paquet = types.ModuleType("zlp")
_paquet.__path__ = [DOSSIER]
sys.modules["zlp"] = _paquet


def _charge(nom: str):
    spec = importlib.util.spec_from_file_location(f"zlp.{nom}", os.path.join(DOSSIER, f"{nom}.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"zlp.{nom}"] = module
    spec.loader.exec_module(module)
    return module


_charge("const")
calculs = _charge("calculs")
memoire = _charge("memoire")

PACK_8KWH = {"sn": "BEAAXXXXX000001", "packType": 70}
T0 = datetime(2026, 6, 21, 10, 0, tzinfo=timezone.utc)


class Releve:
    """Doublure minimale de Donnees."""

    def __init__(self, proprietes=None, packs=None, reseau=None, joignable=True):
        self.proprietes = proprietes or {}
        self.packs = packs or []
        self.reseau = reseau
        self.batterie_joignable = joignable


def _rejouer(m, releves, pas_s=5, depart=T0):
    t = depart
    for r in releves:
        m.mettre_a_jour(r, t)
        t += timedelta(seconds=pas_s)
    return t


def test_compteurs_d_energie():
    m = memoire.Memoire()
    # 1 h de charge à 1000 W et de PV à 2000 W, relevés toutes les 5 s
    r = Releve({"outputPackPower": 1000, "solarInputPower": 2000})
    _rejouer(m, [r] * 721)
    assert abs(m.energie_chargee - 1.0) < 0.001, m.energie_chargee
    assert abs(m.energie_pv - 2.0) < 0.001
    assert abs(m.pv_jour - 2.0) < 0.001
    assert m.energie_dechargee == 0


def test_pas_d_energie_inventee_pendant_une_coupure():
    m = memoire.Memoire()
    r = Releve({"outputPackPower": 1000})
    m.mettre_a_jour(r, T0)
    # HA arrêté 10 minutes : la puissance de l'intervalle est inconnue
    m.mettre_a_jour(r, T0 + timedelta(minutes=10))
    assert m.energie_chargee == 0
    # Batterie muette entre deux relevés : même chose
    m.mettre_a_jour(Releve(joignable=False), T0 + timedelta(minutes=10, seconds=5))
    m.mettre_a_jour(r, T0 + timedelta(minutes=10, seconds=10))
    assert m.energie_chargee == 0


def test_remise_a_zero_quotidienne():
    m = memoire.Memoire()
    _rejouer(m, [Releve({"solarInputPower": 1000, "outputPackPower": 500})] * 100)
    m.commutations_charge = 3
    assert m.pv_jour > 0
    lendemain = datetime(2026, 6, 22, 0, 0, 1, tzinfo=timezone.utc)
    m.mettre_a_jour(Releve({"solarInputPower": 0}), lendemain)
    assert m.pv_jour == 0 and m.commutations_charge == 0 and m.zero_soutirage_s == 0
    # Le compteur total, lui, ne repart jamais de zéro
    assert m.energie_pv > 0


def test_zero_soutirage_du_jour():
    m = memoire.Memoire()
    # 60 s à −50 W (injection) puis 60 s à +200 W (soutirage)
    _rejouer(m, [Releve(reseau=-50)] * 12 + [Releve(reseau=200)] * 13)
    assert m.zero_soutirage_s == 60, m.zero_soutirage_s


def test_calibration_au_franchissement_de_99():
    m = memoire.Memoire()
    fin = _rejouer(m, [Releve({"electricLevel": s}) for s in (97, 98, 99, 100, 100)])
    assert m.derniere_calibration == (T0 + timedelta(seconds=15)).isoformat()
    assert m.jours_depuis_calibration(fin + timedelta(days=3)) == 3
    # Rester à 100 % ne redéclenche pas
    avant = m.derniere_calibration
    _rejouer(m, [Releve({"electricLevel": 100})] * 3, depart=fin)
    assert m.derniere_calibration == avant


def test_commutations():
    m = memoire.Memoire()
    # + charge / − décharge : outputPackPower = charge, packInputPower = décharge
    etats = [{"outputPackPower": 500}, {}, {"packInputPower": 400}, {"packInputPower": 300},
             {"outputPackPower": 800}]
    _rejouer(m, [Releve(p) for p in etats])
    assert (m.commutations_charge, m.commutations_decharge) == (1, 1)


def test_bascules_du_relais_distinctes_des_commutations():
    m = memoire.Memoire()
    # Repos -> charge -> repos -> charge -> repos : 2 commutations, relais
    # toujours en charge (acMode 1) : 0 bascule.
    etats = [{"acMode": 1}, {"acMode": 1, "outputPackPower": 300}, {"acMode": 1},
             {"acMode": 1, "outputPackPower": 250}, {"acMode": 1}]
    _rejouer(m, [Releve(p) for p in etats])
    assert m.commutations_charge == 2 and m.bascules_relais == 0
    # Charge -> décharge -> charge : 2 bascules du relais
    t = _rejouer(m, [Releve({"acMode": 2, "packInputPower": 400}),
                     Releve({"acMode": 1, "outputPackPower": 300})],
                 depart=T0 + timedelta(minutes=1))
    assert m.bascules_relais == 2
    # acMode absent : ni bascule ni oubli du sens connu
    _rejouer(m, [Releve({}), Releve({"acMode": 1})], depart=t)
    assert m.bascules_relais == 2
    # Remis à zéro chaque jour
    m.mettre_a_jour(Releve({"acMode": 1}), datetime(2026, 6, 22, 0, 0, 1, tzinfo=timezone.utc))
    assert m.bascules_relais == 0


def test_rendements_conservent_la_derniere_mesure():
    m = memoire.Memoire()
    # Charge réseau sans PV : 1000 W pris, 940 W stockés côté DC
    charge = Releve({"gridInputPower": 1000}, [{"state": 1, "power": 940}])
    m.mettre_a_jour(charge, T0)
    assert m.rendement_charge == 94.0
    # Au repos, la dernière mesure reste affichée
    m.mettre_a_jour(Releve({}), T0 + timedelta(seconds=5))
    assert m.rendement_charge == 94.0
    assert m.efficacite_charge_7j == 94.0
    # Avec du PV, la mesure n'a pas de sens et n'est pas prise
    m.mettre_a_jour(Releve({"gridInputPower": 1000, "solarInputPower": 500},
                           [{"state": 1, "power": 1400}]), T0 + timedelta(seconds=10))
    assert m.rendement_charge == 94.0


def test_rendement_ignore_les_mesures_non_representatives():
    m = memoire.Memoire()
    # 60 W pris au réseau pour 21 W stockés : vrai à cette puissance, mais
    # c'est le talon de l'onduleur qui parle, pas le rendement.
    m.mettre_a_jour(Releve({"gridInputPower": 60}, [{"state": 1, "power": 21}]), T0)
    assert m.rendement_charge is None
    # Rampe : AC déjà monté, DC pas encore -> 35 %, écarté
    m.mettre_a_jour(Releve({"gridInputPower": 2000}, [{"state": 1, "power": 700}]),
                    T0 + timedelta(seconds=5))
    assert m.rendement_charge is None
    # Plus de 100 % : instants décalés, écarté aussi
    m.mettre_a_jour(Releve({"outputHomePower": 900}, [{"state": 2, "power": 800}]),
                    T0 + timedelta(seconds=10))
    assert m.rendement_decharge is None
    # La reprise du YAML ne reconduit pas une valeur aberrante
    m.amorcer({"rendement_charge": "35.5", "rendement_decharge": "89.3"})
    assert m.rendement_charge is None and m.rendement_decharge == 89.3


def test_moyenne_7_jours_oublie_les_vieilles_mesures():
    m = memoire.Memoire()
    m.mettre_a_jour(Releve({"gridInputPower": 1000}, [{"state": 1, "power": 800}]), T0)
    m.mettre_a_jour(Releve({"gridInputPower": 1000}, [{"state": 1, "power": 960}]),
                    T0 + timedelta(days=8))
    assert m.efficacite_charge_7j == 96.0


def _cycle_de_charge(m, capacite_reelle_wh, soc_depart, soc_arrivee, depart=T0):
    """Charge à 2000 W DC ; le SOC suit l'énergie réellement stockée."""
    tension, courant = 5000, 400          # 50,00 V et 40,0 A -> 2000 W
    pas_s = 5
    energie_par_pas = 2000 * pas_s / 3600
    nrj, t = 0.0, depart
    while True:
        soc = soc_depart + nrj / capacite_reelle_wh * 100
        pack = {**PACK_8KWH, "socLevel": round(soc, 1), "totalVol": tension, "batcur": courant}
        m.mettre_a_jour(Releve({"electricLevel": soc}, [pack]), t)
        if soc >= soc_arrivee:
            return t
        nrj += energie_par_pas
        t += timedelta(seconds=pas_s)


def test_sante_mesuree_sur_un_cycle():
    m = memoire.Memoire()
    # Pack 8 kWh nominal qui n'en stocke plus que 7600 Wh : 95 %
    _cycle_de_charge(m, 7600, 20, 50)
    cap = m.packs[0]["capacite"]
    assert abs(cap - 7600) / 7600 < 0.02, cap
    assert abs(m.sante(0, 8.0) - 95) < 2
    # Le repère est replacé dès la mesure faite, à 45 % (20 + 25) : la
    # mesure suivante est déjà engagée de 5 points sur 25.
    assert abs(m.packs[0]["ancre_soc"] - 45) < 0.5, m.packs[0]["ancre_soc"]
    assert m.progression_sante([{"socLevel": 50}]) == 20


def test_sante_rejette_une_mesure_implausible():
    m = memoire.Memoire()
    m.packs[0]["capacite"] = 7600
    # Repère faussé : énergie qui n'a pas bougé alors que le SOC a gagné 30 points
    m.packs[0].update(ancre_soc=20, ancre_energie=0)
    pack = {**PACK_8KWH, "socLevel": 50, "totalVol": 0, "batcur": 0}
    m.mettre_a_jour(Releve({}, [pack]), T0)
    assert m.packs[0]["capacite"] == 7600             # mesure rejetée
    assert m.packs[0]["ancre_soc"] == 50              # repère tout de même replacé


def test_sante_lissee_entre_deux_cycles():
    m = memoire.Memoire()
    fin = _cycle_de_charge(m, 7600, 20, 50)
    _cycle_de_charge(m, 7000, 50, 80, depart=fin + timedelta(seconds=5))
    # 70 % de l'ancienne estimation, 30 % de la nouvelle
    attendu = 7600 * 0.7 + 7000 * 0.3
    assert abs(m.packs[0]["capacite"] - attendu) / attendu < 0.02, m.packs[0]["capacite"]


def test_reinitialisation_de_la_sante():
    m = memoire.Memoire()
    _cycle_de_charge(m, 7600, 20, 50)
    m.reinitialiser_sante()
    assert m.packs[0]["capacite"] == 0 and m.packs[0]["ancre_soc"] == -1
    assert m.sante(0, 8.0) is None


def test_persistance():
    m = memoire.Memoire()
    _cycle_de_charge(m, 7600, 20, 50)
    copie = memoire.Memoire.depuis_dict(m.en_dict())
    assert copie.en_dict() == m.en_dict()
    # Le relevé précédent n'est PAS restauré : pas d'intégration à travers
    # un redémarrage.
    assert copie._prec is None


def test_reprise_des_valeurs_yaml():
    m = memoire.Memoire()
    reprises = m.amorcer({
        "energie_chargee": "152.437", "energie_pv": "1203.5", "energie_dechargee": "unknown",
        "derniere_calibration": "2026-05-01T12:00:00+00:00",
        "pack_1_capacite": "7712", "pack_1_ancre_soc": "35.0", "pack_1_energie_dc": "-1532.4",
    })
    assert m.energie_chargee == 152.437 and m.energie_pv == 1203.5
    assert m.energie_dechargee == 0                    # valeur illisible ignorée
    assert m.packs[0]["capacite"] == 7712 and m.packs[0]["energie_dc"] == -1532.4
    assert "energie_dechargee" not in reprises and m.amorcee
    # Le compteur repris continue de monter, sans repartir de zéro
    _rejouer(m, [Releve({"outputPackPower": 1000})] * 721)
    assert abs(m.energie_chargee - 153.437) < 0.001


def test_puissance_dc_signee():
    assert memoire.puissance_dc_pack({"totalVol": 5000, "batcur": 400}) == 2000.0
    # 65534 = −0,2 A : décharge
    assert memoire.puissance_dc_pack({"totalVol": 2624, "batcur": 65534}) == -5.2



class ReleveConsole(Releve):
    """Relevé portant une lecture de Sys.GetStatus."""

    def __init__(self, uptime, lu_a):
        super().__init__({"electricLevel": 50})
        self.console = {"Sys.GetStatus": {"uptimeS": uptime}} if uptime is not None else {}
        self.console_lue_a = {"Sys.GetStatus": lu_a} if uptime is not None else {}


def test_redemarrages_detectes_a_la_seconde():
    m = memoire.Memoire()
    t0 = T0.timestamp()
    # Premier démarrage connu : référence, pas un redémarrage constaté
    m.mettre_a_jour(ReleveConsole(600, t0), T0)
    assert m.redemarrages == [] and m.dernier_demarrage == t0 - 600
    # Uptime qui croît, relu chaque minute (léger flottement) : rien
    for k in range(1, 5):
        m.mettre_a_jour(ReleveConsole(600 + 60 * k + 0.4, t0 + 60 * k),
                        T0 + timedelta(seconds=60 * k))
    assert m.redemarrages == [] and m.redemarrages_jour == 0
    # La même lecture (cache) revue au sondage suivant : rien
    m.mettre_a_jour(ReleveConsole(840, t0 + 240), T0 + timedelta(seconds=245))
    assert m.redemarrages_total == 0
    # Uptime qui chute : un redémarrage, daté à la seconde (pas arrondi)
    m.mettre_a_jour(ReleveConsole(37, t0 + 300), T0 + timedelta(seconds=300))
    assert m.redemarrages == [t0 + 263] and m.redemarrages_jour == 1
    # Deux chutes consécutives
    m.mettre_a_jour(ReleveConsole(12, t0 + 360), T0 + timedelta(seconds=360))
    m.mettre_a_jour(ReleveConsole(20, t0 + 420), T0 + timedelta(seconds=420))
    assert m.redemarrages == [t0 + 263, t0 + 348, t0 + 400]
    assert m.redemarrages_total == 3
    # Longue coupure : l'uptime a dépassé sa valeur d'avant, mais c'est un
    # nouveau démarrage (l'instant de démarrage a avancé)
    m.mettre_a_jour(ReleveConsole(3000, t0 + 4000), T0 + timedelta(seconds=4000))
    assert m.redemarrages[-1] == t0 + 1000 and m.redemarrages_total == 4
    # Uptime absent ou invalide : ignoré
    m.mettre_a_jour(ReleveConsole(None, None), T0 + timedelta(seconds=4060))
    m.mettre_a_jour(ReleveConsole(True, t0 + 4120), T0 + timedelta(seconds=4120))
    assert m.redemarrages_total == 4
    # Un relevé sans console (doublure ancienne) ne casse rien
    m.mettre_a_jour(Releve({"electricLevel": 50}), T0 + timedelta(seconds=4180))
    # Écart médian : 85 s, 52 s, 600 s -> 85 s
    assert m.ecart_median_redemarrages() == 1.4
    # Compteur du jour remis à zéro à minuit, le total et la liste restent
    lendemain = T0 + timedelta(days=1)
    m.mettre_a_jour(ReleveConsole(3000 + 86400, t0 + 4000 + 86400), lendemain)
    assert m.redemarrages_jour == 0 and m.redemarrages_total == 4
    # Sauvegarde et reprise
    m2 = memoire.Memoire.depuis_dict(m.en_dict())
    assert m2.redemarrages == m.redemarrages and m2.dernier_demarrage == m.dernier_demarrage
    assert m2.redemarrages_total == 4


def test_redemarrages_tronques_aux_deux_cents_derniers():
    m = memoire.Memoire()
    t0 = T0.timestamp()
    m.mettre_a_jour(ReleveConsole(10, t0), T0)
    for k in range(1, 251):
        lu = t0 + 120 * k
        m.mettre_a_jour(ReleveConsole(10, lu), T0 + timedelta(seconds=120 * k))
    assert m.redemarrages_total == 250
    assert len(m.redemarrages) == memoire.REDEMARRAGES_MAX == 200
    assert m.redemarrages[0] == t0 + 120 * 51 - 10


def test_instant_de_demarrage_fige_a_la_premiere_detection():
    """lecture − uptime oscille (uptimeS tronqué, latence variable) : seul
    le premier instant calculé est gardé, jamais réécrit ensuite."""
    m = memoire.Memoire()
    t0 = T0.timestamp()
    m.mettre_a_jour(ReleveConsole(5000, t0), T0)
    vrai = t0 + 6000.6
    recalcules = []
    for k, latence in enumerate((0.04, 1.8, 0.5, 1.95, 0.1, 1.3, 0.7, 1.6)):
        reponse = vrai + 20.45 + 60 * k
        uptime = int(reponse - vrai)
        lu = reponse + latence
        m.mettre_a_jour(ReleveConsole(uptime, lu), T0 + timedelta(seconds=lu - t0))
        recalcules.append(m.demarrage_lu)
        assert m.redemarrages == [recalcules[0]] and m.dernier_demarrage == recalcules[0]
    assert max(recalcules) - min(recalcules) > 1.5          # le bruit est bien là
    assert m.redemarrages_total == 1
    # Persisté tel quel
    m2 = memoire.Memoire.depuis_dict(m.en_dict())
    assert m2.dernier_demarrage == recalcules[0] and m2.demarrage_lu == recalcules[-1]


def test_derive_de_l_horloge_sans_faux_redemarrage():
    """Horloge de la batterie lente de 50 ppm, 12 jours sans redémarrage :
    lecture − uptime glisse de 50 s au total. Comparer chaque lecture à la
    précédente (et pas à l'instant figé) n'invente aucun redémarrage."""
    m = memoire.Memoire()
    t0 = T0.timestamp()
    for h in range(0, 12 * 24 + 1):
        lu = t0 + 3600 * h
        uptime = int((3600 * h + 100) * (1 - 50e-6))
        m.mettre_a_jour(ReleveConsole(uptime, lu), T0 + timedelta(hours=h))
    assert m.demarrage_lu - m.dernier_demarrage > TOLERANCE
    assert m.redemarrages_total == 0 and abs(m.dernier_demarrage - (t0 - 100)) <= 1


TOLERANCE = memoire.TOLERANCE_DEMARRAGE_S


# Fixture : heures des 32 redémarrages spontanés relevés la nuit du 17 au
# 18/12/2026 (heure de Paris), à la minute près. Les secondes ne sont pas
# connues pour tous : elles sont mises à 0, sans rien supposer.
#
# Pour mémoire, sans valeur de preuve ici : sur ces relevés, 30 des 32
# minutes ont le même reste modulo 3 (03:21 et 03:37 font exception), d'où
# l'hypothèse d'une minuterie de 3 min étudiée par ailleurs. Les tests
# ci-dessous ne vérifient que le comportement du code sur ces instants.
NUIT_17_18 = (
    "00:17", "00:35", "00:41", "00:47", "00:50", "01:02", "01:05", "01:50", "01:53",
    "02:35", "02:38", "03:02", "03:21", "03:37", "03:53", "04:02", "04:05", "04:26",
    "05:05", "05:14", "05:53", "06:05", "06:17", "06:26", "06:35", "06:47", "07:08",
    "07:23", "08:29", "08:47", "08:50", "08:53",
)
PARIS = timezone(timedelta(hours=1))


def _instants_nuit():
    instants = []
    for hm in NUIT_17_18:
        h, mn = map(int, hm.split(":"))
        instants.append(datetime(2026, 12, 18, h, mn, 0, tzinfo=PARIS).timestamp())
    return instants


def _rejouer_uptime(m, demarrages, debut, fin, pas=60.0, decalage=17.3):
    """Sondages réguliers de l'uptime : à chaque lecture, l'uptime est celui
    du dernier démarrage réel passé, tronqué à la seconde."""
    t = debut + decalage
    while t <= fin:
        dernier = max(x for x in demarrages if x <= t)
        m.mettre_a_jour(ReleveConsole(int(t - dernier), t),
                        datetime.fromtimestamp(t, timezone.utc))
        t += pas


def test_nuit_reelle_rejouee_chaque_redemarrage_compte_une_fois():
    reels = _instants_nuit()
    reference = datetime(2026, 12, 17, 23, 29, 0, tzinfo=PARIS).timestamp()
    m = memoire.Memoire()
    _rejouer_uptime(m, [reference] + reels, reference + 600, reels[-1] + 600)
    # Le démarrage de 23:29 sert de référence, les 32 suivants sont comptés
    assert m.redemarrages_total == 32 and len(m.redemarrages) == 32
    # Chaque instant stocké est le vrai, à la troncature de l'uptime près
    for stocke, reel in zip(m.redemarrages, reels):
        assert 0 <= stocke - reel <= 1, (stocke, reel)
    # Statistiques : même calcul fait indépendamment sur la fixture
    import statistics
    ecarts = [b - a for a, b in zip(m.redemarrages, m.redemarrages[1:])]
    assert m.ecart_median_redemarrages() == round(statistics.median(ecarts) / 60, 1)
    assert m.intervalles_courts() == [round(e, 1) for e in ecarts if e < 60]


def test_limite_deux_redemarrages_a_moins_de_30_s_fusionnes():
    """Limite documentée : sous la tolérance, deux redémarrages n'en font qu'un."""
    t0 = T0.timestamp()
    m = memoire.Memoire()
    m.mettre_a_jour(ReleveConsole(5000, t0), T0)
    premier = t0 + 1000
    m.mettre_a_jour(ReleveConsole(20, premier + 20), T0)
    m.mettre_a_jour(ReleveConsole(55, premier + 25 + 55), T0)   # redémarré 25 s après
    assert m.redemarrages_total == 1 and m.intervalles_courts() == []
    # À 31 s : deux redémarrages, et l'intervalle court est signalé
    m2 = memoire.Memoire()
    m2.mettre_a_jour(ReleveConsole(5000, t0), T0)
    m2.mettre_a_jour(ReleveConsole(20, premier + 20), T0)
    m2.mettre_a_jour(ReleveConsole(50, premier + 31 + 50), T0)
    assert m2.redemarrages_total == 2
    assert m2.intervalles_courts() == [31.0]
    assert m2.intervalles_courts(seuil=30) == []


def test_limite_un_seul_redemarrage_par_intervalle_de_sondage():
    """Limite documentée : Home Assistant arrêté 2 h, 5 redémarrages pendant
    ce temps, un seul est vu (le dernier)."""
    t0 = T0.timestamp()
    m = memoire.Memoire()
    m.mettre_a_jour(ReleveConsole(5000, t0), T0)
    pendant = [t0 + 600 + 1200 * k for k in range(5)]
    reprise = t0 + 7200
    m.mettre_a_jour(ReleveConsole(int(reprise - pendant[-1]), reprise),
                    T0 + timedelta(hours=2))
    assert m.redemarrages_total == 1
    assert m.redemarrages == [pendant[-1]]


def test_variation_mesuree_sans_redemarrage():
    """Plus grand écart entre deux instants recalculés successifs sans
    redémarrage. Mesuré, jamais supposé. Ici l'horodatage de lecture suit la
    mesure de l'uptime d'un délai variable : c'est ce délai que la variation
    reflète (voir test_instant_horodate_a_l_arrivee pour ce qu'elle mesure
    une fois la lecture horodatée à l'arrivée)."""
    t0 = T0.timestamp()
    m = memoire.Memoire()
    assert m.variation_max_s is None and m.variation_mesures == 0
    vrai = t0 - 5000.6
    delais = (0.04, 1.8, 0.5, 6.9, 0.1, 1.3)
    calcules = []
    for k, delai in enumerate(delais):
        reponse = t0 + 20.45 + 60 * k
        lu = reponse + delai
        m.mettre_a_jour(ReleveConsole(int(reponse - vrai), lu),
                        T0 + timedelta(seconds=lu - t0))
        calcules.append(m.demarrage_lu)
    ecarts = [abs(b - a) for a, b in zip(calcules, calcules[1:])]
    # Même calcul fait à part : la première lecture n'est que la référence
    assert m.variation_mesures == len(delais) - 1
    assert m.variation_max_s == round(max(ecarts), 1) and m.variation_max_s > 6
    assert m.redemarrages_total == 0
    # Un vrai redémarrage n'est pas une variation
    variation = m.variation_max_s
    lu = t0 + 400
    m.mettre_a_jour(ReleveConsole(12, lu), T0 + timedelta(seconds=400))
    assert m.redemarrages_total == 1 and m.variation_max_s == variation
    assert m.variation_mesures == len(delais) - 1
    # Lectures espacées de plus de 10 min : pas mesuré (dérive mêlée)
    m.mettre_a_jour(ReleveConsole(12 + 900 + 9, lu + 900), T0 + timedelta(seconds=1300))
    assert m.variation_mesures == len(delais) - 1 and m.variation_max_s == variation
    # Heure de Home Assistant reculée de 2 min, sans horloge monotone pour
    # le voir : pas du bruit, ignoré
    m.mettre_a_jour(ReleveConsole(12 + 960 + 120, lu + 960), T0 + timedelta(seconds=1360))
    assert m.variation_mesures == len(delais) - 1 and m.redemarrages_total == 1
    # Sauvegardé ; après une relance de Home Assistant, la première lecture
    # n'est comparée à rien (dérive pendant la coupure)
    m2 = memoire.Memoire.depuis_dict(m.en_dict())
    assert m2.variation_max_s == variation and m2.variation_mesures == len(delais) - 1
    m2.mettre_a_jour(ReleveConsole(12 + 4000 + 120 + 25, lu + 4000), T0 + timedelta(hours=2))
    assert m2.variation_mesures == len(delais) - 1
    assert m2.redemarrages_total == 1


def test_variation_garde_les_cinq_plus_grandes_valeurs():
    """Logique de conservation seule, sur des valeurs choisies pour le test :
    une valeur isolée (redémarrage fusionné) reste visible à côté des autres,
    au lieu de se cacher derrière un maximum unique. Les valeurs sont des
    entrées, pas des mesures : l'horodatage à l'arrivée n'y change rien."""
    m = memoire.Memoire()
    for ecart in (0.4, 2.1, 1.3, 25.4, 2.9, 0.2, 2.6, 2.3, 1.9):
        m._mesurer_variation(ecart, 60.0)
    assert m.variations_max == [25.4, 2.9, 2.6, 2.3, 2.1]
    assert m.variation_max_s == 25.4 and m.variation_mesures == 9
    # Écarts négatifs comptés en valeur absolue
    m._mesurer_variation(-3.4, 60.0)
    assert m.variations_max == [25.4, 3.4, 2.9, 2.6, 2.3]
    # Sauvegardées et reprises
    m2 = memoire.Memoire.depuis_dict(m.en_dict())
    assert m2.variations_max == m.variations_max and m2.variation_max_s == 25.4


class ReleveHorodate(ReleveConsole):
    """Lecture de Sys.GetStatus telle que la produit le coordinateur :
    arrivée à l'heure murale et à l'horloge monotone, durée de la requête."""

    def __init__(self, uptime, lu_a, mono, duree=None):
        super().__init__(uptime, lu_a)
        self.console_lue_mono = {"Sys.GetStatus": mono}
        self.console_duree_s = {"Sys.GetStatus": duree} if duree is not None else {}


def _lire(m, uptime, mur, mono, duree=None):
    m.mettre_a_jour(ReleveHorodate(uptime, mur, mono, duree),
                    datetime.fromtimestamp(mur, timezone.utc))


def test_saut_d_horloge_ne_fabrique_pas_de_redemarrage():
    """Heure de Home Assistant sautée (NTP au démarrage d'une machine sans
    horloge sauvegardée, correction manuelle) : aucun faux redémarrage, et
    le saut est journalisé pour l'analyse de phase."""
    t0 = T0.timestamp()
    m = memoire.Memoire()
    mono, mur, uptime = 1000.0, t0, 5000
    _lire(m, uptime, mur, mono)
    for _ in range(3):
        mono, mur, uptime = mono + 60, mur + 60, uptime + 60
        _lire(m, uptime, mur, mono)
    # L'heure murale avance de 5 min d'un coup (60 s se sont écoulées)
    mono, mur, uptime = mono + 60, mur + 60 + 300, uptime + 60
    _lire(m, uptime, mur, mono)
    assert m.redemarrages_total == 0
    assert m.sauts_horloge == [{"instant": mur, "saut_s": 300.0}]
    # Puis recule de 2 min
    mono, mur, uptime = mono + 60, mur + 60 - 120, uptime + 60
    _lire(m, uptime, mur, mono)
    assert m.redemarrages_total == 0 and m.sauts_horloge_total == 2
    assert m.sauts_horloge[-1]["saut_s"] == -120.0
    # Un saut ne fausse pas la variation mesurée
    assert m.variation_max_s == 0.0
    # Un vrai redémarrage reste vu, et son instant est pris à l'heure murale
    # du moment (celle d'après le saut)
    mono, mur = mono + 60, mur + 60
    _lire(m, 20, mur, mono)
    assert m.redemarrages == [mur - 20] and m.redemarrages_total == 1
    # Les sauts sous le seuil (réglage fin de NTP) ne sont pas des sauts
    mono, mur = mono + 60, mur + 60 + 0.4
    _lire(m, 80, mur, mono)
    assert m.sauts_horloge_total == 2
    assert m.sauts_horloge_entre(t0, mur) == 2
    # Instants à l'heure murale : après un recul, ils ne sont plus dans
    # l'ordre (le recul est daté avant le saut en avant qui le précède)
    assert m.sauts_horloge[1]["instant"] < m.sauts_horloge[0]["instant"]
    assert m.sauts_horloge_entre(mur - 50, mur) == 0
    # Sauvegardés et repris
    m2 = memoire.Memoire.depuis_dict(m.en_dict())
    assert m2.sauts_horloge == m.sauts_horloge and m2.sauts_horloge_total == 2


def test_redemarrage_detecte_par_l_horloge_monotone():
    """Dans une session, l'uptime qui avance moins que le temps écoulé est un
    redémarrage, même si l'uptime d'après a dépassé celui d'avant."""
    m = memoire.Memoire()
    t0 = T0.timestamp()
    _lire(m, 1000, t0, 50.0)
    # Batterie muette 2 h (réponses en cache, non relues), redémarrée à
    # t0 + 3600 : à la lecture suivante, l'uptime (3600) dépasse 1000
    _lire(m, 3600, t0 + 7200, 50.0 + 7200)
    assert m.redemarrages == [t0 + 3600] and m.redemarrages_total == 1
    # Uptime qui suit le temps à 1 s près (troncature) : rien
    _lire(m, 3660, t0 + 7260.9, 50.0 + 7260.9)
    assert m.redemarrages_total == 1


def test_instant_horodate_a_l_arrivee():
    """Ce que mesurent l'instant figé, la latence et la variation, quand la
    lecture est horodatée à l'arrivée de la réponse.

    La batterie mesure son uptime entre l'envoi et l'arrivée. Le vrai
    démarrage est donc entre (instant − durée − 1 s) et l'instant retenu,
    quelle que soit la répartition de l'attente avant et après la mesure."""
    m = memoire.Memoire()
    t0 = T0.timestamp()
    vrai = t0 + 0.37
    mono0 = 500.0
    _lire(m, 9000, t0 - 9000.5, mono0 - 9000.5, 0.2)       # référence (avant)

    def sondage(envoi, avant, apres):
        """Requête envoyée à `envoi`, uptime mesuré `avant` s plus tard,
        réponse arrivée encore `apres` s plus tard."""
        mesure = envoi + avant
        arrivee = mesure + apres
        _lire(m, int(mesure - vrai), arrivee, mono0 + arrivee - t0, avant + apres)

    # Première lecture après le redémarrage : serveur lent, 7,9 s d'attente
    # avant la mesure, 0,1 s après. Horodaté au début de la boucle (l'ancien
    # comportement), l'instant aurait été avancé de près de 8 s.
    envoi = vrai + 20
    sondage(envoi, 7.9, 0.1)
    instant = m.redemarrages[-1]
    duree = m.redemarrages_duree_s[-1]
    assert duree == 8.0
    assert instant - duree - 1 <= vrai <= instant
    assert vrai - (envoi - int(envoi + 7.9 - vrai)) > 6     # l'ancien biais
    # Les lectures suivantes, rapides, ne changent pas l'instant figé ; la
    # latence est mesurée sous son nom
    for k, (avant, apres) in enumerate(((0.05, 0.1), (2.5, 0.1), (0.4, 0.1), (5.0, 0.1))):
        sondage(envoi + 60 * (k + 1), avant, apres)
    assert m.redemarrages[-1] == instant and m.redemarrages_total == 1
    assert m.latence_max_s == 8.0 and m.latence_mesures == 6
    assert m.latences_max[:2] == [8.0, 5.1]
    assert m.derniere_latence_s == 5.1
    # Attente avant la mesure de 0,05 à 5 s, attente après constante : la
    # variation ne garde que la troncature de l'uptime (1 s au plus)
    assert m.variation_max_s <= 1.0, m.variations_max
    # Attente APRÈS la mesure qui varie : elle, se voit dans la variation
    sondage(envoi + 360, 0.1, 4.0)
    assert m.variation_max_s >= 2.5
    # Durée inconnue (lecture sans durée) : None, pas 0
    m3 = memoire.Memoire()
    _lire(m3, 9000, t0, 1.0)
    _lire(m3, 10, t0 + 60, 61.0)
    assert m3.redemarrages_duree_s == [None]
    # Sauvegarde : instants et durées restent alignés
    m2 = memoire.Memoire.depuis_dict(m.en_dict())
    assert m2.redemarrages_duree_s == m.redemarrages_duree_s
    assert m2.latences_max == m.latences_max
    ancien = memoire.Memoire.depuis_dict({"redemarrages": [1.0, 2.0, 3.0],
                                          "redemarrages_duree_s": [0.5]})
    assert ancien.redemarrages_duree_s == [None, None, 0.5]


class ReleveRegistre(Releve):
    """Relevé portant une lecture d'Energy.GetLedger."""

    def __init__(self, canaux, lu_a, pret=True, sequence=18098):
        super().__init__({"electricLevel": 50})
        self.console = {"Energy.GetLedger": {"ready": pret, "sequence": sequence,
                                             "slotSeconds": 60, "channels": canaux}}
        self.console_lue_a = {"Energy.GetLedger": lu_a}


def _canal(nom, valeur_ms=None, watt_minutes=None):
    c = {"index": 1, "name": nom, "type": 1}
    if valeur_ms is not None:
        c["valueMs"] = str(valeur_ms)
    if watt_minutes is not None:
        c["wattMinutes"] = str(watt_minutes)
    return c


def test_reculs_du_registre_releves_sans_etre_classes():
    t0 = T0.timestamp()
    m = memoire.Memoire()
    wh = 3_600_000                                   # 1 Wh en W·ms
    # Premier relevé : référence ; un cumul qui monte n'est pas un recul
    m.mettre_a_jour(ReleveRegistre([_canal("gridInput", 100_000 * wh)], t0), T0)
    m.mettre_a_jour(ReleveRegistre([_canal("gridInput", 100_250 * wh)], t0 + 60,
                                   sequence=18099), T0)
    assert m.reculs_registre_total == 0
    assert m.cumuls_registre["gridInput"] == {"valueMs": 100_250 * wh}
    # Même lecture revue (cache) : rien
    m.mettre_a_jour(ReleveRegistre([_canal("gridInput", 1 * wh)], t0 + 60), T0)
    assert m.reculs_registre_total == 0
    # Léger recul : relevé, pas à zéro
    m.mettre_a_jour(ReleveRegistre([_canal("gridInput", 100_248 * wh)], t0 + 120,
                                   sequence=18100), T0)
    assert m.reculs_registre[-1] == {
        "instant": t0 + 120, "canal": "gridInput", "unite": "valueMs", "avant_wh": 100_250.0,
        "apres_wh": 100_248.0, "recul_wh": 2.0, "a_zero": False, "pret": True,
        "sequence_avant": 18099, "sequence_apres": 18100}
    # Retombée à zéro, registre pas prêt, séquence repartie : tout est noté,
    # rien n'est décidé
    m.mettre_a_jour(ReleveRegistre([_canal("gridInput", 0)], t0 + 180, pret=False,
                                   sequence=0), T0)
    dernier = m.reculs_registre[-1]
    assert dernier["a_zero"] is True and dernier["recul_wh"] == 100_248.0
    assert dernier["pret"] is False and dernier["sequence_avant"] == 18100
    assert dernier["sequence_apres"] == 0 and m.reculs_registre_total == 2
    # Recul de moins de 1 W·min : visible grâce à valueMs
    m.mettre_a_jour(ReleveRegistre([_canal("gridInput", 50_000)], t0 + 240), T0)
    m.mettre_a_jour(ReleveRegistre([_canal("gridInput", 20_000)], t0 + 300), T0)
    assert m.reculs_registre_total == 3 and m.reculs_registre[-1]["recul_wh"] == 0.008
    # Lecture privée de valueMs (wattMinutes seul) : rien à comparer dans la
    # même unité, mais la base en valueMs n'est pas effacée...
    m.mettre_a_jour(ReleveRegistre([_canal("gridInput", watt_minutes=0)], t0 + 360), T0)
    assert m.reculs_registre_total == 3
    assert m.cumuls_registre["gridInput"] == {"valueMs": 20_000, "wattMinutes": 0}
    # ... et le recul survenu pendant ce trou est vu au retour de valueMs
    m.mettre_a_jour(ReleveRegistre([_canal("gridInput", 10_000)], t0 + 370), T0)
    assert m.reculs_registre_total == 4 and m.reculs_registre[-1]["unite"] == "valueMs"
    assert m.reculs_registre[-1]["recul_wh"] == round(10_000 / wh, 3)
    # Les deux unités présentes : comparé en valueMs seulement (un seul recul)
    m.mettre_a_jour(ReleveRegistre([_canal("gridInput", 5_000, watt_minutes=0)], t0 + 380), T0)
    assert m.reculs_registre_total == 5
    # Canaux indépendants, valeurs illisibles ignorées
    m.mettre_a_jour(ReleveRegistre([_canal("outputHome", watt_minutes=900),
                                    {"name": "solar1", "valueMs": "x"}], t0 + 420), T0)
    m.mettre_a_jour(ReleveRegistre([_canal("outputHome", watt_minutes=899)], t0 + 480), T0)
    assert m.reculs_registre[-1]["canal"] == "outputHome"
    assert m.reculs_registre[-1]["unite"] == "wattMinutes"
    assert m.reculs_registre[-1]["recul_wh"] == round(60_000 / wh, 3)
    assert "solar1" not in m.cumuls_registre
    # Sauvegardé : un recul pendant un arrêt de HA est vu au retour
    m2 = memoire.Memoire.depuis_dict(m.en_dict())
    assert m2.reculs_registre == m.reculs_registre and m2.reculs_registre_total == 6
    m2.mettre_a_jour(ReleveRegistre([_canal("outputHome", watt_minutes=0)], t0 + 9000), T0)
    assert m2.reculs_registre_total == 7 and m2.reculs_registre[-1]["a_zero"] is True
    # Les 50 derniers seulement, le total continue
    for k in range(120):                             # un recul sur deux : 60
        m2.mettre_a_jour(ReleveRegistre([_canal("outputHome", watt_minutes=10 - k % 2)],
                                        t0 + 10_000 + 60 * k), T0)
    assert len(m2.reculs_registre) == memoire.RECULS_GARDES == 50
    assert m2.reculs_registre_total == 7 + 60
    # Ancienne sauvegarde ([valeur, unité]) reprise dans le nouveau format
    ancien = memoire.Memoire.depuis_dict({"cumuls_registre": {"gridInput": [5, "valueMs"],
                                                              "solar1": "illisible"}})
    assert ancien.cumuls_registre == {"gridInput": {"valueMs": 5}}


def test_cumuls_du_registre_lus_sans_perte():
    """Chaîne de chiffres aujourd'hui, mais pas d'hypothèse : nombre JSON,
    « 123.0 », exposant. Decimal et non float, exact au-delà de 2^53."""
    lire = memoire._entier_exact
    grand = 2 ** 60 + 1                              # un float l'arrondirait
    assert lire(str(grand)) == grand and lire(grand) == grand
    assert float(grand) != grand
    assert lire("123.0") == 123 and lire(123.0) == 123
    assert lire("1.5e10") == 15_000_000_000 and lire(1.5e10) == 15_000_000_000
    assert lire(" 42 ") == 42 and lire("-7") == -7
    for illisible in ("x", "", "12.5", 12.5, "NaN", "Infinity", None, True, [], {}):
        assert lire(illisible) is None, illisible
    assert memoire._cumuls_canal({"valueMs": "1.5e10", "wattMinutes": 250}) == \
        {"valueMs": 15_000_000_000, "wattMinutes": 250 * 60_000}
    assert memoire._cumuls_canal({"valueMs": "x", "wattMinutes": "2"}) == {"wattMinutes": 120_000}


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    echecs = 0
    for t in tests:
        try:
            t()
            print(f"  OK     {t.__name__}")
        except AssertionError as err:
            echecs += 1
            print(f"  ECHEC  {t.__name__}  {err}")
        except Exception as err:  # noqa: BLE001
            echecs += 1
            print(f"  ERREUR {t.__name__}  {type(err).__name__}: {err}")
    print(f"\nRESULTAT : {len(tests) - echecs}/{len(tests)} tests au vert")
    sys.exit(1 if echecs else 0)
