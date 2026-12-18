"""Exécute les capteurs de l'intégration sur un rapport réel.

Compiler ne prouve rien sur les formules. Ce banc remplace Home Assistant par
des doublures minimales, puis fait tourner CHAQUE fonction de lecture sur le
rapport réellement renvoyé par une SolarFlow 4000 MIX PRO, et sur des cas
dégradés. Objectif : attraper les erreurs de portage des anciens modèles
Jinja (conversions d'unités, entier signé, champs absents) sans avoir besoin
d'une instance Home Assistant.

    python tests/test_capteurs.py
"""

from __future__ import annotations

import dataclasses
import importlib.util
import re
import os
import sys
import types

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOSSIER = os.path.join(RACINE, "custom_components", "zendure_local_pilot")


# --------------------------------------------------------------------------
# Doublures de Home Assistant
# --------------------------------------------------------------------------
def _module(nom: str, **attributs):
    m = types.ModuleType(nom)
    for cle, valeur in attributs.items():
        setattr(m, cle, valeur)
    sys.modules[nom] = m
    return m


class _Souscriptible:
    def __class_getitem__(cls, _):
        return cls


class _Enum(str):
    """Remplace les énumérations d'unités : seule la valeur importe ici."""

    def __getattr__(self, nom):
        return nom.lower()


@dataclasses.dataclass(frozen=True, kw_only=True)
class _EntityDescription:
    key: str
    name: str | None = None
    icon: str | None = None
    device_class: str | None = None
    state_class: str | None = None
    native_unit_of_measurement: str | None = None
    suggested_unit_of_measurement: str | None = None
    suggested_display_precision: int | None = None
    entity_category: str | None = None


def _prepare_doublures():
    if "aiohttp" not in sys.modules:
        try:
            import aiohttp  # noqa: F401
        except ImportError:
            _module("aiohttp", ClientSession=object, ClientError=Exception,
                    ClientTimeout=lambda **k: None)

    ha = _module("homeassistant")
    ha.__path__ = []
    _module("homeassistant.core", HomeAssistant=object, ServiceCall=object, callback=lambda f: f,
            ServiceResponse=dict, SupportsResponse=types.SimpleNamespace(OPTIONAL="optional"))
    _module("homeassistant.config_entries", ConfigEntry=object,
            ConfigFlow=object, ConfigFlowResult=object, OptionsFlow=object)
    _module("homeassistant.const",
            PERCENTAGE="%", SIGNAL_STRENGTH_DECIBELS_MILLIWATT="dBm",
            UnitOfElectricCurrent=_Enum(), UnitOfElectricPotential=_Enum(),
            UnitOfEnergy=_Enum(), UnitOfPower=_Enum(), UnitOfInformation=_Enum(),
            UnitOfTemperature=_Enum(), UnitOfTime=_Enum(),
            EntityCategory=_Enum(), Platform=_Enum())
    helpers = _module("homeassistant.helpers")
    helpers.__path__ = []
    _module("homeassistant.helpers.aiohttp_client",
            async_get_clientsession=lambda hass: None)
    _module("homeassistant.helpers.update_coordinator",
            DataUpdateCoordinator=_Souscriptible,
            CoordinatorEntity=_Souscriptible,
            UpdateFailed=type("UpdateFailed", (Exception,), {}))
    _module("homeassistant.helpers.device_registry", DeviceInfo=dict)
    _module("homeassistant.helpers.storage", Store=object)
    _module("homeassistant.helpers.issue_registry",
            IssueSeverity=types.SimpleNamespace(WARNING=1, ERROR=2),
            async_create_issue=lambda *a, **k: None, async_delete_issue=lambda *a, **k: None)
    _module("homeassistant.exceptions", HomeAssistantError=Exception)
    @dataclasses.dataclass(frozen=True, kw_only=True)
    class _ButtonDescription(_EntityDescription):
        pass

    _module("homeassistant.components.button",
            ButtonEntity=type("ButtonEntity", (), {}),
            ButtonEntityDescription=_ButtonDescription,
            ButtonDeviceClass=types.SimpleNamespace(RESTART="restart"))
    _module("homeassistant.components.update",
            UpdateEntity=type("UpdateEntity", (), {}),
            UpdateEntityFeature=types.SimpleNamespace(INSTALL=1, PROGRESS=4))
    _module("homeassistant.util")
    sys.modules["homeassistant.util"].__path__ = []
    _module("homeassistant.util.dt", now=None)
    _module("homeassistant.helpers.entity_platform",
            AddEntitiesCallback=object)
    _module("homeassistant.components")
    sys.modules["homeassistant.components"].__path__ = []
    _module("homeassistant.components.sensor",
            SensorDeviceClass=_Enum(), SensorStateClass=_Enum(),
            SensorEntity=object, SensorEntityDescription=_EntityDescription)

    @dataclasses.dataclass(frozen=True, kw_only=True)
    class _NumberDescription(_EntityDescription):
        native_min_value: float = 0
        native_max_value: float = 100
        native_step: float = 1
        mode: str | None = None
        entity_registry_enabled_default: bool = True
        entity_category: str | None = None

    @dataclasses.dataclass(frozen=True, kw_only=True)
    class _SelectDescription(_EntityDescription):
        options: list | None = None
        translation_key: str | None = None
        entity_category: str | None = None

    @dataclasses.dataclass(frozen=True, kw_only=True)
    class _BinaryDescription(_EntityDescription):
        entity_category: str | None = None

    _module("homeassistant.components.number",
            NumberDeviceClass=_Enum(), NumberMode=_Enum(),
            NumberEntity=object, NumberEntityDescription=_NumberDescription)
    _module("homeassistant.components.select",
            SelectEntity=object, SelectEntityDescription=_SelectDescription)
    _module("homeassistant.components.switch",
            SwitchDeviceClass=_Enum(), SwitchEntity=type("SwitchEntity", (), {}))
    _module("homeassistant.components.binary_sensor",
            BinarySensorDeviceClass=_Enum(), BinarySensorEntity=object,
            BinarySensorEntityDescription=_BinaryDescription)


_prepare_doublures()

_paquet = types.ModuleType("zlp")
_paquet.__path__ = [DOSSIER]
sys.modules["zlp"] = _paquet


def _charge(nom: str):
    spec = importlib.util.spec_from_file_location(
        f"zlp.{nom}", os.path.join(DOSSIER, f"{nom}.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"zlp.{nom}"] = module
    spec.loader.exec_module(module)
    return module


for _nom in ("const", "calculs", "diagnostic", "memoire", "zendure", "shelly", "coordinator",
             "entity"):
    _charge(_nom)
_module("voluptuous", Schema=lambda *a, **k: None, Required=lambda *a, **k: a[0],
        Optional=lambda *a, **k: a[0], Coerce=lambda *a: None, All=lambda *a: None,
        Range=lambda **k: None, In=lambda *a: None)
_module("homeassistant.exceptions", HomeAssistantError=Exception)
_module("homeassistant.helpers.config_validation", string=str, boolean=bool)
_charge("services")
capteurs = _charge("sensor")
nombres = _charge("number")
choix = _charge("select")
binaires = _charge("binary_sensor")
coordinator = sys.modules["zlp.coordinator"]
const = sys.modules["zlp.const"]


# --------------------------------------------------------------------------
# Rapport réellement renvoyé par une SolarFlow 4000 MIX PRO
# --------------------------------------------------------------------------
RAPPORT_REEL = {
    "sn": "EEE3NDXXXX00001",
    "product": "solarFlow4000MixPro",
    "properties": {
        "packInputPower": 0, "outputPackPower": 0, "outputHomePower": 0,
        "remainOutTime": 16860, "electricLevel": 17, "gridInputPower": 0,
        "solarInputPower": 0, "solarPower1": 0, "solarPower2": 0,
        "hyperTmp": 3081, "gridOffPower": 0, "gridOffPower2": 0,
        "BatVolt": 2631, "outputLimit": 181, "inputLimit": 0,
        "socSet": 1000, "minSoc": 100, "gridReverse": 2,
        "inverseMaxPower": 3000, "chargeMaxLimit": 3000, "acMode": 2,
        "packNum": 1, "rssi": -40, "is_error": 0, "gridState": 1,
    },
    "packData": [{
        "sn": "BEAAXXXXX000001", "packType": 70, "socLevel": 17, "state": 2,
        "power": 5, "maxTemp": 2940, "totalVol": 2624, "batcur": 65534,
        "maxVol": 328, "minVol": 328, "softVersion": 4144,
    }],
}


def _donnees(rapport):
    d = coordinator.Donnees()
    d.rapport = rapport
    return d


def _toutes_descriptions(nb_packs=4):
    descriptions = list(capteurs.CAPTEURS)
    for n in range(1, nb_packs + 1):
        descriptions.extend(capteurs._capteurs_pack(n))
    return descriptions


def _valeur(cle, donnees):
    for d in _toutes_descriptions():
        if d.key == cle:
            return d.valeur(donnees) if d.present(donnees) else "INDISPONIBLE"
    raise AssertionError(f"capteur absent : {cle}")


def test_valeurs_sur_rapport_reel():
    d = _donnees(RAPPORT_REEL)
    attendus = {
        "modele": "SolarFlow 4000 MIX PRO",
        "soc": 17,
        "tension_batterie": 26.31,
        "temperature_boitier": 35.0,
        "wifi_rssi": -40,
        "limite_sortie": 181,
        "plafond_onduleur": 3000,
        "plafond_charge": 3000,
        # socSet 1000 et minSoc 100 sont en pour-mille : 100 % et 10 %
        "soc_max": 100.0,
        "soc_min": 10.0,
        "mode_ac": "Décharge",
        "injection_pv": "Interdite",
        "nombre_de_packs": 1,
        "puissance_batterie_nette": 0,
        "sortie_secours": 0,
        "capacite_nominale_totale": 8.0,
        "pack_1_soc": 17,
        "pack_1_tension": 26.24,
        # batcur 65534 est un entier 16 bits signé : -0,2 A, pas 6553,4 A
        "pack_1_courant": -0.2,
        "pack_1_temperature": 20.9,
        "pack_1_ecart_cellules": 0,
        "pack_1_puissance_dc": -5.2,
        "pack_1_capacite_nominale": 8.0,
        "ecart_soc_packs": 0,
        "temperature_pack_max": 20.9,
        # 17 % - 10 % de 8 kWh
        "energie_disponible": 0.56,
        # 100 % - 17 % de 8 kWh
        "energie_requise": 6.64,
    }
    for cle, attendu in attendus.items():
        obtenu = _valeur(cle, d)
        assert obtenu == attendu, f"{cle} : {obtenu!r} au lieu de {attendu!r}"


def test_packs_absents_sont_indisponibles():
    d = _donnees(RAPPORT_REEL)
    # Un seul pack est présent : les capteurs des packs 2 à 4 ne doivent pas
    # afficher 0, ce qui ferait croire à un pack en panne.
    for n in (2, 3, 4):
        for mesure in ("soc", "tension", "courant", "capacite_nominale"):
            assert _valeur(f"pack_{n}_{mesure}", d) == "INDISPONIBLE"


def test_autonomie_masquee_hors_decharge():
    d = _donnees(RAPPORT_REEL)
    # packInputPower vaut 0 : l'autonomie annoncée (16 860 min) n'a aucun sens
    assert _valeur("autonomie_restante", d) == "INDISPONIBLE"
    actif = dict(RAPPORT_REEL)
    actif["properties"] = {**RAPPORT_REEL["properties"], "packInputPower": 800}
    assert _valeur("autonomie_restante", _donnees(actif)) == 16860


def test_liaison_filaire_sans_rssi():
    # rssi à 0 signale une liaison Ethernet : pas de niveau radio à afficher
    filaire = dict(RAPPORT_REEL)
    filaire["properties"] = {**RAPPORT_REEL["properties"], "rssi": 0}
    # Indisponible, pas « Inconnu » (constaté en réel sur une batterie en RJ45)
    assert _valeur("wifi_rssi", _donnees(filaire)) == "INDISPONIBLE"


def test_blueprints_coherents_avec_l_integration():
    """Les blueprints visent les entités et les options de mode de
    l'intégration : un renommage côté intégration les casserait sans bruit."""
    import glob
    import yaml

    class Chargeur(yaml.SafeLoader):
        pass
    Chargeur.add_constructor("!input", lambda l, n: ("!input", l.construct_scalar(n)))

    def entrees(bloc):
        for cle, v in bloc.items():
            if isinstance(v, dict) and "input" in v:
                yield from entrees(v["input"])
            else:
                yield cle, v

    _module("homeassistant.helpers.entity_registry", RegistryEntry=object, async_get=None)
    _module("homeassistant.helpers.restore_state", RestoreEntity=type("RestoreEntity", (), {}))
    for n in ("switch", "update", "button"):
        _charge(n)
    existantes = _charge("migration").entites_revendiquees(4)
    assert "manuel" in const.MODES

    chemins = glob.glob(os.path.join(RACINE, "blueprints", "automation", "**", "*.yaml"),
                        recursive=True)
    assert len(chemins) >= 2
    for chemin in chemins:
        nom = os.path.basename(chemin)
        with open(chemin, encoding="utf-8") as f:
            bp = yaml.load(f, Loader=Chargeur)
        entrees_bp = dict(entrees(bp["blueprint"]["input"]))
        # Entités pré-remplies : toutes doivent exister dans l'intégration
        for cle, v in entrees_bp.items():
            defaut = v.get("default")
            if isinstance(defaut, str) and defaut.split(".")[0] in (
                    "sensor", "select", "number", "switch", "binary_sensor"):
                assert defaut in existantes, f"{nom} : {defaut} n'existe pas"
        retours = [o["value"] for o in entrees_bp["mode_retour"]["selector"]["select"]["options"]]
        assert set(retours) <= set(const.MODES), f"{nom} : {retours}"
        # Toute entrée utilisée doit être déclarée, et inversement
        utilisees = set(re.findall(r"!input', '(\w+)'", repr(bp)))
        assert utilisees == set(entrees_bp), f"{nom} : {utilisees ^ set(entrees_bp)}"


def test_reprise_remonte_jusqu_a_la_derniere_valeur_valide():
    """Constaté en réel : le capteur YAML est enregistré « indisponible »
    juste avant son retrait, et seule cette valeur était lue."""
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 10, 8, 8, 0, tzinfo=timezone.utc)
    e = lambda s, minutes: types.SimpleNamespace(state=s, last_updated=t0 + timedelta(minutes=minutes))
    historique = [e("89.3", 0), e("89.5", 10), e("unavailable", 20), e("unknown", 21)]
    assert coordinator.derniere_valeur_valide(historique) == "89.5"
    assert coordinator.derniere_valeur_valide(list(reversed(historique))) == "89.5"   # ordre indifférent
    assert coordinator.derniere_valeur_valide([e("unavailable", 0)]) is None
    assert coordinator.derniere_valeur_valide([]) is None


def test_modele_sans_photovoltaique():
    """Le SolarFlow 2400 AC n'a pas d'entrée PV : aucun capteur ne doit casser."""
    sans_pv = {
        "sn": "X", "product": "solarFlow2400AC",
        "properties": {"electricLevel": 50, "socSet": 1000, "minSoc": 100},
        "packData": [{"sn": "JO4A1", "packType": 500, "socLevel": 50}],
    }
    d = _donnees(sans_pv)
    assert _valeur("modele", d) == "SolarFlow 2400 AC"
    assert _valeur("pv", d) == 0
    assert _valeur("pack_1_capacite_nominale", d) == 2.40
    # Aucune des lectures ne doit lever, même sur un rapport très incomplet
    for description in _toutes_descriptions(1):
        if description.present(d):
            description.valeur(d)


def test_rapport_vide_ne_leve_jamais():
    d = _donnees({"properties": {}, "packData": []})
    for description in _toutes_descriptions():
        if description.present(d):
            description.valeur(d)


def test_pas_de_cle_dupliquee():
    cles = [d.key for d in _toutes_descriptions()]
    doublons = {c for c in cles if cles.count(c) > 1}
    assert not doublons, f"identifiants en double : {doublons}"


# --------------------------------------------------------------------------
# Contrôles : ils ECRIVENT dans la batterie, une erreur y coûte plus cher
# --------------------------------------------------------------------------
class _FauxCoordinateur:
    """Enregistre les écritures au lieu de les envoyer."""

    def __init__(self, donnees):
        self.data = donnees
        self.ecritures = []

    async def ecrire_batterie(self, proprietes):
        self.ecritures.append(("batterie", proprietes))

    async def ecrire_batterie_persistant(self, proprietes):
        self.ecritures.append(("persistant", proprietes))

    async def ecrire_composant_virtuel(self, composant, valeur):
        self.ecritures.append(("vc", composant, valeur))

    async def ecrire_kvs(self, cle, valeur):
        self.ecritures.append(("kvs", cle, valeur))


def _lancer(coroutine):
    import asyncio
    return asyncio.run(coroutine)


def _controles():
    return [*nombres.NOMBRES_BATTERIE, *nombres.NOMBRES_SHELLY,
            *nombres._nombres_kvs()]


def _controle(cle):
    for d in _controles():
        if d.key == cle:
            return d
    raise AssertionError(f"curseur absent : {cle}")


def test_lecture_des_curseurs():
    d = _donnees(RAPPORT_REEL)
    # minSoc 100 et socSet 1000 sont en pour-mille : les curseurs doivent
    # afficher 10 % et 100 %, et non 100 % et 1000 %.
    assert _controle("soc_min_consigne").valeur(d) == 10
    assert _controle("soc_max_consigne").valeur(d) == 100
    assert _controle("plafond_decharge_consigne").valeur(d) == 3000


def test_ecriture_des_bornes_soc_respecte_l_echelle():
    coord = _FauxCoordinateur(_donnees(RAPPORT_REEL))
    _lancer(_controle("soc_min_consigne").ecrire(coord, 20))
    _lancer(_controle("soc_max_consigne").ecrire(coord, 90))
    assert coord.ecritures == [
        ("persistant", {"minSoc": 200}),
        ("persistant", {"socSet": 900}),
    ], coord.ecritures

    # Firmware en pourcentages bruts (socSet <= 100) : on ne doit PAS
    # multiplier, sous peine d'envoyer une consigne de 900 %.
    brut = dict(RAPPORT_REEL)
    brut["properties"] = {**RAPPORT_REEL["properties"], "socSet": 100, "minSoc": 10}
    coord = _FauxCoordinateur(_donnees(brut))
    _lancer(_controle("soc_max_consigne").ecrire(coord, 90))
    assert coord.ecritures == [("persistant", {"socSet": 90})]


def test_bornes_des_curseurs_ne_suivent_pas_la_batterie():
    # inverseMaxPower / chargeMaxLimit suivent la consigne sur certains
    # firmwares : en tirer les bornes des curseurs refermerait la course sur
    # la consigne en cours. Les bornes sont fixes, comme dans le script.
    for cle in ("decharge_max", "charge_max"):
        c = _controle(cle)
        assert not hasattr(c, "bornes"), f"{cle} : bornes dynamiques réintroduites"
        assert (c.native_min_value, c.native_max_value) == (0, const.PLAFOND_MAX)


def test_set_power_borne_par_les_curseurs():
    services = sys.modules.get("zlp.services")
    d = _donnees(RAPPORT_REEL)
    d.shelly = {"number:200": {"value": 2500}, "number:201": {"value": 1200}}
    assert services.plafonds_utilisateur(d) == (2500, 1200)
    # Une valeur réglée au-dessus du défaut est respectée telle quelle
    d.shelly = {"number:200": {"value": 3000}, "number:201": {"value": 3000}}
    assert services.plafonds_utilisateur(d) == (3000, 3000)
    # Curseurs illisibles : repli PRUDENT, pas le maximum de la plage
    d.shelly = {}
    assert services.plafonds_utilisateur(d) == (const.PLAFOND_DEFAUT, const.PLAFOND_DEFAUT)
    assert services.plafonds_utilisateur(None) == (const.PLAFOND_DEFAUT, const.PLAFOND_DEFAUT)


def test_plafond_par_defaut_identique_dans_le_script():
    """Script et intégration se replient sur la même valeur prudente, et le
    script ne retombe jamais sur le maximum de la plage."""
    script = _script()
    m = re.search(r"let PLAFOND_DEFAUT = (\d+);", script)
    assert m and int(m.group(1)) == const.PLAFOND_DEFAUT == 800
    for nom in ("Zendure décharge max", "Zendure charge max"):
        bloc = re.search(r'name: "' + nom + r'".*?default_value: (\w+)', script, re.S)
        assert bloc and bloc.group(1) == "PLAFOND_DEFAUT", nom
    assert "val(VC[1].key, PLAFOND_DEFAUT)" in script and "val(VC[2].key, PLAFOND_DEFAUT)" in script


def test_curseurs_alignes_sur_le_script():
    # Le délai de veille est en minutes dans le script (× 60), les marges
    # acceptent une injection tolérée (négatif).
    assert _controle("delai_veille").native_max_value == 60
    assert _controle("buffer").native_min_value == -200
    assert _controle("buffer_charge").native_min_value == -200


def test_reglages_kvs_restent_types():
    coord = _FauxCoordinateur(_donnees(RAPPORT_REEL))
    # period est un entier : l'écrire en flottant casserait les comparaisons
    # du script, qui tourne en mJS.
    _lancer(_controle("period").ecrire(coord, 2000.0))
    _lancer(_controle("gain").ecrire(coord, 0.85))
    assert coord.ecritures == [
        ("kvs", "zendure_period", 2000),
        ("kvs", "zendure_gain", 0.85),
    ], coord.ecritures
    assert isinstance(coord.ecritures[0][2], int)


def test_listes_de_choix():
    d = _donnees(RAPPORT_REEL)
    par_cle = {c.key: c for c in choix.CHOIX}
    # gridReverse 2 = injection interdite
    assert par_cle["injection_pv_consigne"].valeur(d) == "interdite"
    coord = _FauxCoordinateur(d)
    _lancer(par_cle["injection_pv_consigne"].ecrire(coord, "autorisee"))
    _lancer(par_cle["mode_secours_consigne"].ecrire(coord, "arret"))
    assert coord.ecritures == [
        ("persistant", {"gridReverse": 1}),
        ("persistant", {"gridOffMode": 2}),
    ], coord.ecritures


def test_choix_sans_valeur_connue():
    # gridOffMode absent du rapport : afficher « standard » laisserait croire
    # à un réglage qui n'a pas été lu.
    d = _donnees(RAPPORT_REEL)
    par_cle = {c.key: c for c in choix.CHOIX}
    assert par_cle["mode_secours_consigne"].valeur(d) is None
    assert par_cle["mode"].valeur(d) is None


def test_mode_lu_depuis_le_shelly():
    d = _donnees(RAPPORT_REEL)
    d.shelly = {"enum:200": {"id": 200, "value": "autoconso"}}
    d.kvs = {"zendure_em": 2}
    par_cle = {c.key: c for c in choix.CHOIX}
    assert par_cle["mode"].valeur(d) == "autoconso"
    assert par_cle["canal_em"].valeur(d) == "2"
    # Un mode inconnu du script ne doit pas être affiché comme valide
    d.shelly = {"enum:200": {"id": 200, "value": "turbo"}}
    assert par_cle["mode"].valeur(d) is None


def test_etats_binaires():
    d = _donnees(RAPPORT_REEL)
    d.shelly = {"boolean:200": {"value": True}}
    d.script = {"running": True}
    par_cle = {b.key: b for b in binaires.BINAIRES}
    assert par_cle["en_veille"].valeur(d) is True
    assert par_cle["script_shelly"].valeur(d) is True
    assert par_cle["batterie_joignable"].valeur(d) is True
    assert par_cle["erreur"].valeur(d) is False
    assert par_cle["reseau_connecte"].valeur(d) is True
    # faultLevel 1 avec is_error 0 : batterie saine (constaté en réel, et
    # l'application Zendure n'affiche aucun problème). Pas d'alerte.
    sain = dict(RAPPORT_REEL)
    sain["properties"] = {**RAPPORT_REEL["properties"], "faultLevel": 1, "is_error": 0}
    assert par_cle["erreur"].valeur(_donnees(sain)) is False
    assert par_cle["erreur"].attributs(_donnees(sain)) == {"is_error": 0, "fault_level": 1}
    # is_error 1 : alerte
    alerte = dict(RAPPORT_REEL)
    alerte["properties"] = {**RAPPORT_REEL["properties"], "is_error": 1}
    assert par_cle["erreur"].valeur(_donnees(alerte)) is True
    # Champ absent : rien d'affirmé
    absent = dict(RAPPORT_REEL)
    absent["properties"] = {k: v for k, v in RAPPORT_REEL["properties"].items() if k != "is_error"}
    assert par_cle["erreur"].valeur(_donnees(absent)) is None


def test_mesure_reseau_suit_la_pince_de_la_regulation():
    d = _donnees(RAPPORT_REEL)
    d.shelly = {"em1:0": {"act_power": 12.0}, "em1:2": {"act_power": -340.4}}
    d.kvs = {"zendure_em": 2}
    assert _valeur("reseau", d) == -340.4
    par_cle = {b.key: b for b in binaires.BINAIRES}
    assert par_cle["zero_soutirage"].valeur(d) is True
    # Pince absente : indisponible plutôt que 0, qui passerait pour un équilibre
    d.kvs = {"zendure_em": 1}
    assert _valeur("reseau", d) == "INDISPONIBLE"
    assert par_cle["zero_soutirage"].valeur(d) is None


def test_puissance_et_etat_dans_la_convention_yaml():
    # + charge / − décharge, comme sensor.zendure_solarflow4000mix_puissance
    charge = dict(RAPPORT_REEL)
    charge["properties"] = {**RAPPORT_REEL["properties"], "outputPackPower": 900, "packInputPower": 0}
    assert _valeur("puissance", _donnees(charge)) == 900
    assert _valeur("etat", _donnees(charge)) == "Charge"
    assert _valeur("etat", _donnees(RAPPORT_REEL)) == "Veille"
    assert _valeur("limite_soc", _donnees(RAPPORT_REEL)) == "Inconnu"
    plein = dict(RAPPORT_REEL)
    plein["properties"] = {**RAPPORT_REEL["properties"], "socLimit": 17}
    assert _valeur("limite_soc", _donnees(plein)) == "SOC max atteint"


# --------------------------------------------------------------------------
# Cohérence avec le script du Shelly : l'intégration écrit dans SES composants
# --------------------------------------------------------------------------
SCRIPT = os.path.join(RACINE, "scripts", "zendure_solarflow_4000_mix_pro.js")


def _script():
    with open(SCRIPT, encoding="utf-8") as f:
        return f.read()


def test_modes_identiques_au_script():
    import re
    options = re.search(r'name: "Zendure mode".*?options: \[([^\]]*)\]', _script(), re.S)
    assert options, "options du mode introuvables dans le script"
    du_script = re.findall(r'"([^"]+)"', options.group(1))
    assert du_script == list(const.MODES), f"script {du_script} / intégration {const.MODES}"


def _dashboard_integration():
    spec = importlib.util.spec_from_file_location(
        "generateur", os.path.join(RACINE, "tools", "generer_dashboard_integration.py"))
    generateur = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generateur)
    return generateur


def test_dashboard_integration_a_jour():
    """Le tableau de bord de l'intégration se dérive de celui du YAML : s'il
    n'a pas été regénéré après une modification, il diverge en silence."""
    generateur = _dashboard_integration()
    with open(generateur.SOURCE, encoding="utf-8") as f:
        attendu = generateur.generer(f.read())
    with open(generateur.CIBLE, encoding="utf-8") as f:
        assert f.read() == attendu, "lance tools/generer_dashboard_integration.py"


def test_dashboard_integration_n_utilise_que_des_entites_existantes():
    import re
    _module("homeassistant.helpers.entity_registry", RegistryEntry=object, async_get=None)
    _module("homeassistant.helpers.restore_state", RestoreEntity=type("RestoreEntity", (), {}))
    _charge("switch")
    _charge("update")
    _charge("button")
    existantes = _charge("migration").entites_revendiquees(4)
    with open(_dashboard_integration().CIBLE, encoding="utf-8") as f:
        citees = set(re.findall(
            r"\b((?:sensor|binary_sensor|number|select|switch|button|update)"
            r"\.zendure_solarflow4000mix_\w+)", f.read()))
    inconnues = citees - existantes
    assert not inconnues, f"entités absentes de l'intégration : {sorted(inconnues)}"


def test_reglages_kvs_connus_du_script():
    import re
    defauts = re.search(r"let DEFAULTS = \{(.*?)\};", _script(), re.S).group(1)
    cles = set(re.findall(r"(zendure_\w+):", defauts))
    inconnues = set(const.KVS_REGLAGES) - cles
    assert not inconnues, f"réglages exposés mais ignorés par le script : {inconnues}"
    oubliees = cles - set(const.KVS_REGLAGES) - set(const.KVS_LECTURE_SEULE)
    assert not oubliees, f"réglages du script non exposés par l'intégration : {oubliees}"


def test_toutes_les_options_sont_traduites():
    import json
    for langue in ("fr", "en"):
        chemin = os.path.join(DOSSIER, "translations", f"{langue}.json")
        with open(chemin, encoding="utf-8") as f:
            traductions = json.load(f)
        selects = traductions.get("entity", {}).get("select", {})
        for description in choix.CHOIX:
            cle = description.translation_key
            assert cle in selects, f"{langue} : traduction absente pour {cle}"
            etats = selects[cle].get("state", {})
            manquants = set(description.options or []) - set(etats)
            assert not manquants, f"{langue}/{cle} : options non traduites {manquants}"


def test_ecriture_persistante_retablit_smartmode():
    """Sans rétablissement de smartMode, la batterie refuserait ensuite les
    consignes rapides de la régulation : la batterie resterait figée."""
    import asyncio

    class _Faux:
        def __init__(self):
            self.ecritures = []

        async def ecrire_batterie(self, proprietes):
            self.ecritures.append(proprietes)

    faux = _Faux()
    veilles = []
    coordinator.asyncio = types.SimpleNamespace(
        sleep=lambda d: veilles.append(d) or asyncio.sleep(0))
    try:
        asyncio.run(coordinator.CoordinateurZendure.ecrire_batterie_persistant(
            faux, {"socSet": 900}))
    finally:
        coordinator.asyncio = asyncio

    assert faux.ecritures == [
        {"smartMode": 0, "socSet": 900},
        {"smartMode": 1},
    ], faux.ecritures
    assert veilles == [2], "la batterie a besoin d'un délai avant le rétablissement"


class _FauxShelly2x:
    """Comportement du firmware 2.x, constaté en réel : PutCode refuse un code
    vide, GetCode pagine en octets."""

    def __init__(self, panne_au_putcode=None):
        self.stock, self.appels, self.panne = b"", [], panne_au_putcode
        self.n_putcode = 0

    async def appel(self, m, p=None):
        shelly = sys.modules["zlp.shelly"]
        self.appels.append(m)
        if m == "Script.PutCode":
            self.n_putcode += 1
            if not p["code"]:
                raise shelly.ErreurShelly(
                    "Script.PutCode : {'code': -103, 'message': \"Invalid argument "
                    "'code': Length should be greater than 0!\"}")
            if self.panne == self.n_putcode:
                raise shelly.ErreurShelly("panne simulée")
            self.stock = (self.stock if p["append"] else b"") + p["code"].encode()
        elif m == "Script.GetCode":
            page = self.stock[p["offset"]:p["offset"] + p["len"]]
            return {"data": page.decode("utf-8", errors="replace"),
                    "left": max(0, len(self.stock) - p["offset"] - len(page))}
        return {}


def _client(faux):
    shelly = sys.modules["zlp.shelly"]
    client = shelly.ClientShelly(None, "192.168.1.41")
    client.appel = faux.appel
    return client


def test_deploiement_accepte_par_le_firmware_2x():
    import asyncio
    faux = _FauxShelly2x()
    faux.stock = "ancien code".encode()
    asyncio.run(_client(faux).script_deployer(1, _script()))
    assert faux.stock.decode() == _script().replace("\r\n", "\n")   # ancien code remplacé
    assert faux.appels[-2:] == ["Script.SetConfig", "Script.Start"]


def test_echec_avant_ecriture_relance_l_ancien_script():
    """Constaté en réel : un échec dès la 1re écriture laissait le script
    arrêté, et la batterie à 0 W, alors que son code était intact."""
    import asyncio
    shelly = sys.modules["zlp.shelly"]
    faux = _FauxShelly2x(panne_au_putcode=1)
    faux.stock = "ancien code".encode()
    try:
        asyncio.run(_client(faux).script_deployer(1, _script()))
        raise AssertionError("l'échec aurait dû remonter")
    except shelly.ErreurShelly:
        pass
    assert faux.stock == "ancien code".encode()
    assert faux.appels[-1] == "Script.Start", faux.appels
    # Échec en cours d'écriture : code partiel, le script reste arrêté
    faux = _FauxShelly2x(panne_au_putcode=3)
    try:
        asyncio.run(_client(faux).script_deployer(1, _script()))
    except shelly.ErreurShelly:
        pass
    assert "Script.Start" not in faux.appels


def test_composants_virtuels_lus_en_firmware_2x():
    """Firmware 2.x : les composants virtuels ne sont plus dans GetStatus, et
    GetComponents pagine. Réponses réelles d'un Pro 3EM en 2.0.1."""
    import asyncio

    class Faux:
        appels = []

        async def appel(self, m, p=None):
            self.appels.append((m, p))
            if m == "Shelly.GetStatus":
                return {"em1:0": {"act_power": -21.2}, "sys": {"uptime": 10}}
            if m == "Shelly.GetComponents":
                tous = [
                    {"key": "enum:200", "status": {"value": "autoconso", "source": "rpc"}},
                    {"key": "number:200", "status": {"value": 3000}},
                    {"key": "number:205", "status": {"value": -10}},
                ]
                page = tous[p["offset"]:p["offset"] + 2]     # pages de 2
                return {"components": page, "offset": p["offset"], "total": len(tous)}
            return {}

    faux = Faux()
    client = _client(faux)
    etat = asyncio.run(client.etat_complet())
    d = _donnees(RAPPORT_REEL)
    d.shelly = etat
    par_cle = {c.key: c for c in choix.CHOIX}
    assert par_cle["mode"].valeur(d) == "autoconso"
    assert _controle("decharge_max").valeur(d) == 3000
    assert _controle("buffer_charge").valeur(d) == -10     # sur la 2e page
    assert d.reseau == -21.2                               # GetStatus toujours lu
    # Firmware sans GetComponents : pas d'échec, GetStatus suffit
    class Ancien(Faux):
        async def appel(self, m, p=None):
            if m == "Shelly.GetComponents":
                raise sys.modules["zlp.shelly"].ErreurShelly("méthode inconnue")
            return {"enum:200": {"value": "manuel"}}
    etat = asyncio.run(_client(Ancien()).etat_complet())
    assert etat["enum:200"]["value"] == "manuel"


def test_kvs_lu_quel_que_soit_le_firmware():
    """Firmware 2.x : KVS.GetMany renvoie une LISTE. Constaté en réel sur un
    Pro 3EM en 2.0.1, où l'ancien code faisait échouer l'installation."""
    shelly = sys.modules["zlp.shelly"]
    attendu = {"zendure_em": 0, "zendure_ip": "192.168.1.50"}
    firmware_2 = [{"key": "zendure_em", "etag": "x", "value": 0},
                  {"key": "zendure_ip", "etag": "y", "value": "192.168.1.50"}]
    firmware_1 = {"zendure_em": {"etag": "x", "value": 0},
                  "zendure_ip": {"etag": "y", "value": "192.168.1.50"}}
    assert shelly.kvs_vers_dict(firmware_2) == attendu
    assert shelly.kvs_vers_dict(firmware_1) == attendu
    for vide in (None, [], {}, "n'importe quoi"):
        assert shelly.kvs_vers_dict(vide) == {}


def test_etat_du_script_et_du_shelly():
    d = _donnees(RAPPORT_REEL)
    d.script = {"id": 1, "running": True, "mem_used": 14200, "mem_peak": 15900,
                "mem_free": 9000, "cpu": 31}
    d.shelly = {"sys": {"uptime": 3600}, "wifi": {"rssi": -58}}
    d.kvs = {"zendure_version": "1.2.0"}
    assert _valeur("script_etat", d) == "En marche"
    assert _valeur("script_cpu", d) == 31
    assert _valeur("script_memoire_pic", d) == 15900
    assert _valeur("script_version", d) == "1.2.0"
    assert _valeur("shelly_wifi_rssi", d) == -58
    debut = _valeur("shelly_demarrage", d)
    assert debut.second == 0 and debut.microsecond == 0   # arrondi : pas de bruit
    par_cle = {b.key: b for b in binaires.BINAIRES}
    assert par_cle["script_erreur"].valeur(d) is False
    # Script planté : état, binaire de problème et message
    d.script = {"id": 1, "running": False, "errors": ["crashed"], "error_msg": "Uncaught Error"}
    assert _valeur("script_etat", d) == "En erreur"
    assert par_cle["script_erreur"].valeur(d) is True
    assert _valeur("script_cpu", d) == "INDISPONIBLE"   # absent du statut
    d.script = {"id": 1, "running": False}
    assert _valeur("script_etat", d) == "Arrêté"
    # Statut inconnu : rien d'affirmé
    d.script = None
    assert _valeur("script_etat", d) == "INDISPONIBLE"
    assert par_cle["script_erreur"].valeur(d) is None


def test_script_embarque_identique_a_la_reference():
    """HACS ne télécharge que custom_components/ : c'est la copie embarquée
    qui part sur le Shelly. Elle doit être exactement le script du dépôt."""
    embarque = os.path.join(DOSSIER, const.SCRIPT_EMBARQUE)
    with open(embarque, encoding="utf-8") as f:
        assert f.read() == _script(), (
            "copie scripts/zendure_solarflow_4000_mix_pro.js vers "
            f"custom_components/zendure_local_pilot/{const.SCRIPT_EMBARQUE}")


def test_version_du_script_verrouillee():
    """Le script a sa propre version : une release qui ne le touche pas ne
    doit pas le faire redéployer. Mais un code modifié sans nouvelle version
    ne serait jamais proposé à la mise à jour : le verrou l'interdit."""
    spec = importlib.util.spec_from_file_location(
        "verrou", os.path.join(RACINE, "tools", "verrouiller_script.py"))
    verrou = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verrou)
    actuel = verrou.version_et_empreinte(_script())
    assert verrou.lire_verrou() == actuel, (
        "le script a changé : monte SCRIPT_VERSION puis lance tools/verrouiller_script.py")
    assert coordinator.version_du_script(_script()) == actuel[0]
    assert coordinator.version_du_script("let x = 1;") is None


def test_mise_a_jour_automatique_une_fois_par_version():
    taches = []
    hass = types.SimpleNamespace(async_create_task=lambda coro: (taches.append(coro), coro.close()))

    def coord(version_shelly, options=None, id_script=1):
        c = types.SimpleNamespace(
            hass=hass, entree=types.SimpleNamespace(options=options or {}),
            version_embarquee="1.2.0", version_shelly=version_shelly,
            deploiement_en_cours=False, _id_script=id_script, _maj_tentee=None,
            _maj_auto=lambda: asyncio.sleep(0))
        c.script_a_jour = version_shelly == "1.2.0"
        return c

    import asyncio
    planifier = coordinator.CoordinateurZendure._planifier_maj_auto
    c = coord(None)                     # script antérieur, sans version publiée
    planifier(c)
    planifier(c)                        # pas de seconde tentative pour la même version
    assert len(taches) == 1
    planifier(coord("1.2.0"))           # déjà à jour
    planifier(coord("1.1.0", options={const.CONF_MAJ_AUTO: False}))   # désactivée
    planifier(coord("1.1.0", id_script=None))                         # script introuvable
    assert len(taches) == 1


def test_un_script_plus_recent_n_est_jamais_retrograde():
    """Un script déployé à la main avant sa release ne doit pas être remplacé
    par l'ancien que l'intégration embarque."""
    plus_recente = coordinator.version_plus_recente
    assert plus_recente("1.4.0", "1.3.1")
    assert plus_recente("1.10.0", "1.9.2")
    assert not plus_recente("1.3.1", "1.4.0")
    assert not plus_recente("1.3.1", "1.3.1")
    assert plus_recente("1.3.1", None)          # script antérieur à 1.2.0
    assert not plus_recente(None, "1.3.1")

    a_jour = coordinator.CoordinateurZendure.script_a_jour.fget
    def coord(shelly, embarquee="1.3.1"):
        return types.SimpleNamespace(version_embarquee=embarquee, version_shelly=shelly)
    assert a_jour(coord("1.3.1"))
    assert a_jour(coord("1.4.0"))               # plus récent : laissé en place
    assert not a_jour(coord("1.2.0"))
    assert not a_jour(coord(None))
    assert not a_jour(coord("1.4.0", embarquee=None))


def test_repli_a_zero_si_le_script_s_arrete():
    """Équivalent de l'automatisation YAML : script arrêté 30 s -> 0 W."""
    import asyncio

    class FauxZendure:
        def __init__(self):
            self.ecritures = []

        async def ecrire(self, sn, props):
            self.ecritures.append((sn, props))

    coord = types.SimpleNamespace(zendure=FauxZendure(), _script_arrete_depuis=None,
                                  _repli_fait=False)
    repli = coordinator.CoordinateurZendure._repli_si_script_arrete

    def releve(running, sortie=1500):
        d = _donnees({**RAPPORT_REEL, "properties": {**RAPPORT_REEL["properties"],
                                                     "outputLimit": sortie, "inputLimit": 0}})
        d.script = {"running": running}
        return d

    for t in (0, 10, 29):   # pas avant 30 s
        asyncio.run(repli(coord, releve(False), t))
    assert coord.zendure.ecritures == []
    asyncio.run(repli(coord, releve(False), 31))
    assert coord.zendure.ecritures == [
        ("EEE3NDXXXX00001", {"smartMode": 1, "outputLimit": 0, "inputLimit": 0})]
    asyncio.run(repli(coord, releve(False), 60))   # une seule fois par arrêt
    assert len(coord.zendure.ecritures) == 1
    # Le script repart puis s'arrête de nouveau : nouveau repli
    asyncio.run(repli(coord, releve(True), 70))
    asyncio.run(repli(coord, releve(False), 80))
    asyncio.run(repli(coord, releve(False), 111))
    assert len(coord.zendure.ecritures) == 2
    # État du script inconnu : on ne conclut rien
    coord2 = types.SimpleNamespace(zendure=FauxZendure(), _script_arrete_depuis=None,
                                   _repli_fait=False)
    inconnu = releve(False)
    inconnu.script = None
    for t in (0, 100):
        asyncio.run(repli(coord2, inconnu, t))
    assert coord2.zendure.ecritures == []
    # Batterie déjà au repos : aucune écriture inutile
    coord3 = types.SimpleNamespace(zendure=FauxZendure(), _script_arrete_depuis=None,
                                   _repli_fait=False)
    for t in (0, 40):
        asyncio.run(repli(coord3, releve(False, sortie=0), t))
    assert coord3.zendure.ecritures == []


# --------------------------------------------------------------------------
# Console locale de la batterie (POST /rpc) : réponses réelles, cumuls arrondis
# --------------------------------------------------------------------------
CONSOLE_REELLE = {
    "Sys.GetStatus": {"role": "unknown", "hemsRunning": False, "localMode": False,
                      "safetyReport": False, "registered": True, "uptimeS": 640, "code": 200},
    "HEMS.GetLcnStatus": {"running": False, "localMode": False, "lcnState": False,
                          "cloudCtrl": False, "hubPresent": False, "role": "unknown",
                          "sysState": 0, "code": 200},
    "HEMS.GetLcnTopology": {"state": False, "brand": 0, "totalPower": 0, "tsCount": 0,
                            "role": "unknown", "energyCount": 0, "onlineCount": 0,
                            "tasks": [], "code": 200},
    "Energy.GetLedger": {"sequence": 17881, "slotSeconds": 60, "ready": True, "channels": [
        {"index": 0, "name": "outputHome", "wattMinutes": "4800000"},
        {"index": 1, "name": "gridInput", "wattMinutes": "6000000"},
        {"index": 2, "name": "packDischarge", "wattMinutes": "4799990"},
        {"index": 3, "name": "packCharge", "wattMinutes": "5999990"},
        {"index": 4, "name": "solar1", "wattMinutes": "0"},
        {"index": 5, "name": "solar2", "wattMinutes": "0"},
        {"index": 6, "name": "offgridOutput", "wattMinutes": "2"},
        {"index": 8, "name": "offgrid2Output", "wattMinutes": "0"},
    ], "code": 200},
    "Device.GetVer": {"modules": [
        {"module": "MASTER", "version": 8463}, {"module": "AC", "version": 8492},
        {"module": "BMS_AB3600Pro", "version": 4147}, {"module": "ESP32", "version": 12322},
        {"module": "BMS_AB2000", "version": 65535},
    ], "code": 200},
}
LU_A = 1797497447.0


def _avec_console(console=CONSOLE_REELLE, proprietes=None):
    rapport = dict(RAPPORT_REEL)
    if proprietes:
        rapport["properties"] = {**RAPPORT_REEL["properties"], **proprietes}
    d = _donnees(rapport)
    d.console = dict(console)
    d.console_lue_a = {m: LU_A for m in console}
    return d


def _binaire(cle, d):
    for b in binaires.BINAIRES:
        if b.key == cle:
            return b.valeur(d) if b.present(d) else "INDISPONIBLE"
    raise AssertionError(f"binaire absent : {cle}")


def test_console_valeurs_reelles():
    from datetime import datetime, timezone
    d = _avec_console(proprietes={"slaveAddr": 1, "powerhubStatus": 1})
    assert _valeur("compteur_charge_reseau", d) == 100.0   # 6 000 000 Wmin
    assert _valeur("compteur_sortie_maison", d) == 80.0
    assert _valeur("compteur_pv", d) == 0
    assert _valeur("compteur_sortie_secours", d) == 0.0
    assert _valeur("hems", d) == "Hors HEMS"
    # 12322 = 0x3022 -> 3.0.34 ; 0xFFFF = BMS absent, non listé
    assert _valeur("firmware", d) == "3.0.34"
    assert capteurs.versions_modules(d) == {
        "MASTER": "2.1.15", "AC": "2.1.44", "BMS_AB3600Pro": "1.0.51", "ESP32": "3.0.34"}
    attendu = datetime.fromtimestamp(LU_A - 640, timezone.utc).replace(second=0, microsecond=0)
    assert _valeur("batterie_demarrage", d) == attendu
    assert _binaire("hems_actif", d) is False
    assert _binaire("mode_local", d) is False
    assert _binaire("esclave_powerhub", d) is True
    assert _binaire("esclave_powerhub", _avec_console(proprietes={"slaveAddr": 0})) is False


def test_console_absente_rend_indisponible():
    """Firmware sans console : indisponible, jamais 0 ni « Hors HEMS »."""
    d = _avec_console(console={})
    for cle in ("compteur_charge_reseau", "compteur_pv", "hems", "firmware",
                "batterie_demarrage"):
        assert _valeur(cle, d) == "INDISPONIBLE", cle
    for cle in ("hems_actif", "mode_local", "esclave_powerhub"):
        assert _binaire(cle, d) == "INDISPONIBLE", cle
    # Registre pas encore prêt : pas de compteur à 0 qui ferait plonger les statistiques
    pas_pret = dict(CONSOLE_REELLE)
    pas_pret["Energy.GetLedger"] = {**CONSOLE_REELLE["Energy.GetLedger"], "ready": False}
    assert _valeur("compteur_charge_reseau", _avec_console(pas_pret)) == "INDISPONIBLE"


def test_hems_maitre_avec_planning():
    console = dict(CONSOLE_REELLE)
    console["HEMS.GetLcnStatus"] = {"running": True, "sysState": 5, "role": "master",
                                    "lcnState": True, "hubPresent": True}
    console["HEMS.GetLcnTopology"] = {"brand": 13, "totalPower": 412, "onlineCount": 2,
                                      "energyCount": 2, "tasks": [
        {"startTs": 1797465600, "duration": 21600, "actionMode": 1, "actionValue": 1000,
         "socLimit": 800, "isRepeat": 1}]}
    d = _avec_console(console)
    assert _valeur("hems", d) == "Maître, planning (charge)"
    assert _binaire("hems_actif", d) is True
    a = capteurs.attributs_hems(d)
    assert a["compteur"] == "Shelly (CT1)" and a["compteur_puissance"] == 412
    assert a["planning"] == [{"debut": "2026-12-17T00:00:00+00:00",
                              "fin": "2026-12-17T06:00:00+00:00", "action": "charge",
                              "puissance": 1000, "soc_limite": 800, "repete": True}]
    console["HEMS.GetLcnStatus"] = {"sysState": 42}
    assert _valeur("hems", _avec_console(console)) == "Inconnu (42)"


def test_reglage_affiche_jusqu_a_confirmation_par_la_batterie():
    """Rapport de sécurité coupé depuis HA le 17/12/2026 : l'interrupteur
    revenait à ON, la relecture faite avant le redémarrage rendant l'ancienne
    valeur."""
    attendre = sys.modules["zlp.entity"].valeur_attendue
    delai = sys.modules["zlp.entity"].DELAI_APPLICATION
    attendu = (False, 1000 + delai)
    # Avant le redémarrage : la batterie rend encore True, on affiche False
    assert attendre(True, attendu, 1005) == (False, attendu)
    # La batterie confirme : on suit de nouveau la lecture
    assert attendre(False, attendu, 1060) == (False, None)
    # Jamais confirmé : la valeur lue reprend le dessus après le délai
    assert attendre(True, attendu, 1000 + delai) == (True, None)
    # Rien en attente : la lecture telle quelle
    assert attendre("local", None, 0) == ("local", None)


def test_hems_arrete_reste_hors_hems_quel_que_soit_sys_state():
    """Relevé réel du 17/12/2026 : sysState 1 ou 2 hors de tout groupe HEMS."""
    console = dict(CONSOLE_REELLE)
    for brut in (0, 1, 2):
        console["HEMS.GetLcnStatus"] = {
            "hemsId": 0, "running": False, "role": "unknown", "isMaster": False,
            "lcnState": True, "cloudCtrl": False, "energyCount": 0, "sysState": brut}
        d = _avec_console(console)
        assert _valeur("hems", d) == "Hors HEMS", brut
        assert _binaire("hems_actif", d) is False
        assert capteurs.attributs_hems(d)["etat_systeme"] == brut


CONSOLE_RESEAU = {
    "Device.GetInfo": {"ip": "10.0.0.38", "localApi": True, "ethSupported": True,
                       "ethConnected": True, "ethGotIp": True, "code": 200},
    "MQTT.GetConfig": {"connected": True, "url": "mqtts://broker:8884", "net": "ETH", "code": 200},
    "HA.Mqtt.GetStatus": {"connected": True, "code": 200},
    "Sys.GetMemory": {"internalFree": 27420, "internalLargest": 9216, "internalFragPct": 66,
                      "internalUsedPct": 86, "tlsContig": 18432, "code": 200},
    "OTA.GetStatus": {"otaStarted": False, "currentStepText": "IDLE", "totalProgress": 0,
                      "code": 200},
}


def test_etat_reseau_et_systeme():
    d = _avec_console({**CONSOLE_REELLE, **CONSOLE_RESEAU})
    assert _valeur("connexion_reseau", d) == "Ethernet"
    assert _valeur("memoire_libre", d) == 27420
    assert _binaire("cloud_zendure", d) is True
    assert _binaire("mqtt_ha", d) is True
    assert _binaire("mise_a_jour_batterie", d) is False
    wifi = dict(CONSOLE_RESEAU["Device.GetInfo"], ethGotIp=False, ip="10.0.0.39")
    assert _valeur("connexion_reseau", _avec_console({"Device.GetInfo": wifi})) == "Wi-Fi"
    rien = dict(wifi, ip="0.0.0.0")
    assert _valeur("connexion_reseau", _avec_console({"Device.GetInfo": rien})) == "Aucune"
    vide = _avec_console(console={})
    for cle in ("connexion_reseau", "memoire_libre"):
        assert _valeur(cle, vide) == "INDISPONIBLE", cle
    for cle in ("cloud_zendure", "mqtt_ha", "mise_a_jour_batterie"):
        assert _binaire(cle, vide) == "INDISPONIBLE", cle


def test_mode_de_connexion():
    lire = choix._lire_connexion
    assert lire(_avec_console()) == "cloud"
    local = dict(CONSOLE_REELLE, **{"Sys.GetStatus": {"localMode": True, "safetyReport": True}})
    assert lire(_avec_console(local)) == "local"
    assert lire(_avec_console(console={})) is None
    mode = next(c for c in choix.CHOIX if c.key == "mode_connexion")
    assert mode.options == ["cloud", "local"] and mode.console == "Sys.GetStatus"


def test_identite_retenue_contre_l_appareil_fantome():
    """Batterie muette au démarrage : on garde le dernier SN connu, sinon
    Home Assistant crée un appareil « Zendure SolarFlow » vide."""
    retenir = coordinator.identite_a_retenir
    d = _donnees(RAPPORT_REEL)
    assert retenir({}, d) == {"sn": "EEE3NDXXXX00001", "produit": "solarFlow4000MixPro"}
    assert retenir({"sn": "EEE3NDXXXX00001", "produit": "solarFlow4000MixPro"}, d) is None
    assert retenir({"sn": "A", "produit": "p"}, coordinator.Donnees()) is None
    muette = types.SimpleNamespace(data=coordinator.Donnees(),
                                   identite={"sn": "EEE3NDXXXX00001", "produit": "solarFlow4000MixPro"})
    assert coordinator.CoordinateurZendure.sn.fget(muette) == "EEE3NDXXXX00001"
    assert coordinator.CoordinateurZendure.produit.fget(muette) == "solarFlow4000MixPro"


def test_reponses_rpc():
    zendure = sys.modules["zlp.zendure"]
    lire = zendure.interpreter_reponse_rpc
    assert lire("Sys.GetStatus", 200, '{"uptimeS": 5, "code": 200}')["uptimeS"] == 5
    for statut, texte, attendue in (
        (400, '{"error":"Unknown method","code":404}', zendure.MethodeInconnue),
        (404, "Not Found", zendure.MethodeInconnue),                 # pas de console
        (400, '{"error":"Specified method is invalid"}', zendure.MethodeInconnue),
        (403, "", zendure.VerrouModbus),                             # PowerHub maître
        (500, "", zendure.ErreurRpc),
        (200, "pas du json", zendure.ErreurRpc),
    ):
        try:
            lire("X.Y", statut, texte)
        except attendue:
            continue
        raise AssertionError(f"{statut} {texte!r} : {attendue.__name__} attendue")
    assert issubclass(zendure.VerrouModbus, zendure.ErreurZendure)


class _FausseConsole:
    def __init__(self, reponses):
        self.reponses = reponses
        self.appels = []

    async def rpc(self, methode, params=None):
        self.appels.append((methode, params))
        r = self.reponses.get(methode)
        if isinstance(r, Exception):
            raise r
        return r if r is not None else {"code": 200}


async def _rien():
    return None


def _coord_console(reponses):
    return types.SimpleNamespace(
        zendure=_FausseConsole(reponses), _console={}, _console_lue_a={},
        _console_lue_mono={}, _console_duree_s={},
        _console_absente=set(), _console_echeances={}, _passeports={},
        _passeports_vides={}, data=None,
        async_request_refresh=_rien)


def test_lecture_console_economise_la_batterie():
    import asyncio
    zendure = sys.modules["zlp.zendure"]
    lire = coordinator.CoordinateurZendure._lire_console
    reponses = dict(CONSOLE_REELLE)
    reponses["HEMS.GetLcnTopology"] = zendure.MethodeInconnue("HEMS.GetLcnTopology", 404, "")
    c = _coord_console(reponses)
    asyncio.run(lire(c, 1000))
    lues = [m for m, _ in c.zendure.appels]
    assert lues == list(coordinator.CONSOLE_A_LIRE)
    assert "HEMS.GetLcnTopology" not in c._console
    # 30 s plus tard : rien n'est échu, aucune requête
    asyncio.run(lire(c, 1030))
    assert len(c.zendure.appels) == len(lues)
    # 61 s plus tard : tout sauf les versions (horaires) et la méthode absente
    asyncio.run(lire(c, 1061))
    nouvelles = [m for m, _ in c.zendure.appels[len(lues):]]
    assert nouvelles == [m for m, i in coordinator.CONSOLE_A_LIRE.items()
                         if i == 60 and m != "HEMS.GetLcnTopology"]
    assert "Device.GetVer" not in nouvelles
    # Ce qui est conservé est masqué : jamais de mot de passe dans les données
    c3 = _coord_console({"MQTT.GetConfig": {"connected": True, "password": "x"}})
    asyncio.run(lire(c3, 0))
    assert c3._console["MQTT.GetConfig"] == {"connected": True, "password": "***"}
    # Batterie occupée : on s'arrête au premier délai dépassé
    c2 = _coord_console({"Sys.GetStatus": zendure.ErreurZendure("délai")})
    asyncio.run(lire(c2, 0))
    assert [m for m, _ in c2.zendure.appels] == ["Sys.GetStatus"]


def test_reponses_de_la_console_horodatees_a_l_arrivee():
    """Chaque réponse est horodatée à son arrivée (heure murale et horloge
    monotone), avec la durée de sa requête ; pas au début de la boucle, qui
    avancerait l'instant de démarrage de toute l'attente."""
    import asyncio
    horloge = {"mur": 1_797_552_000.0, "mono": 100.0}

    class _Lente(_FausseConsole):
        async def rpc(self, methode, params=None):
            # Sys.GetStatus lent (batterie qui vient de redémarrer), le reste
            # rapide ; l'heure murale saute de 300 s pendant Device.GetInfo
            duree = 8.0 if methode == "Sys.GetStatus" else 0.25
            horloge["mono"] += duree
            horloge["mur"] += duree + (300 if methode == "Device.GetInfo" else 0)
            return await super().rpc(methode, params)

    anciennes = coordinator._horloge_murale, coordinator._horloge_mono
    coordinator._horloge_murale = lambda: horloge["mur"]
    coordinator._horloge_mono = lambda: horloge["mono"]
    try:
        c = _coord_console(dict(CONSOLE_REELLE))
        c.zendure = _Lente(dict(CONSOLE_REELLE))
        debut = horloge["mur"]
        asyncio.run(coordinator.CoordinateurZendure._lire_console(c, debut))
    finally:
        coordinator._horloge_murale, coordinator._horloge_mono = anciennes
    assert list(coordinator.CONSOLE_A_LIRE)[0] == "Sys.GetStatus"
    assert c._console_lue_a["Sys.GetStatus"] == debut + 8.0
    assert c._console_lue_mono["Sys.GetStatus"] == 108.0
    assert c._console_duree_s["Sys.GetStatus"] == 8.0
    assert c._console_duree_s["HEMS.GetLcnStatus"] == 0.25
    # Les échéances restent calées sur le début du relevé
    assert c._console_echeances["Sys.GetStatus"] == debut + 60
    # L'horloge monotone ne voit pas le saut de l'heure murale
    lues = c._console_lue_a
    mono = c._console_lue_mono
    assert lues["Sys.GetMemory"] - lues["Sys.GetStatus"] > 300
    assert mono["Sys.GetMemory"] - mono["Sys.GetStatus"] < 5


def test_mode_local_n_envoie_le_rapport_de_securite_qu_en_local():
    """Comme la console officielle : subEvent seulement pour passer en local."""
    import asyncio
    changer = coordinator.CoordinateurZendure.changer_mode_local
    for local, rs, attendu in (
        (False, None, {"runOffline": 0}),
        (False, True, {"runOffline": 0}),
        (True, None, {"runOffline": 1}),          # réglage actuel conservé
        (True, True, {"runOffline": 1, "subEvent": 1}),
        (True, False, {"runOffline": 1, "subEvent": 0}),
    ):
        c = _coord_console({})
        asyncio.run(changer(c, local, rs))
        assert c.zendure.appels == [("HEMS.SetLocal", attendu)], c.zendure.appels


def test_redemarrage_reecrit_la_config_mqtt_ha_a_l_identique():
    """Redémarrage constaté le 17/12/2026 en renvoyant cette configuration."""
    import asyncio
    erreur = sys.modules["zlp.zendure"].ErreurZendure
    config = coordinator.config_ha_mqtt_a_renvoyer
    lue = {"result": True, "code": 200, "data": {
        "enable": True, "server": "mqtt://10.0.0.62:1883", "username": "u", "password": "p"}}
    attendu = {"enable": True, "protocol": "mqtt", "server": "10.0.0.62", "port": 1883,
               "username": "u", "password": "p"}
    assert config(lue) == attendu
    # Désactivé, sans identifiants, mqtts sans port explicite
    assert config({"data": {"enable": False, "server": "mqtts://broker.lan"}}) == {
        "enable": False, "protocol": "mqtts", "server": "broker.lan", "port": 8883}
    # Refus plutôt que d'abîmer la configuration
    for donnees in ({"enable": False, "server": ""},
                    {"server": "mqtt://h:1883", "username": "u", "password": ""},
                    {"server": "mqtt://h:1883", "username": "u", "password": "***"}):
        try:
            config({"data": donnees})
        except erreur:
            continue
        raise AssertionError(f"{donnees} : refus attendu")

    redemarrer = coordinator.CoordinateurZendure.redemarrer_batterie
    c = _coord_console({"HA.Mqtt.GetConfig": lue,
                        "HA.Mqtt.SetConfig": {"success": True, "code": 200}})
    c._console_echeances = {"Sys.GetStatus": 9999}
    asyncio.run(redemarrer(c))
    assert c.zendure.appels == [("HA.Mqtt.GetConfig", None),
                                ("HA.Mqtt.SetConfig", {"config": attendu})]
    assert c._console_echeances == {}
    c2 = _coord_console({"HA.Mqtt.GetConfig": lue,
                         "HA.Mqtt.SetConfig": {"success": False, "code": 500}})
    try:
        asyncio.run(redemarrer(c2))
    except erreur:
        pass
    else:
        raise AssertionError("refus de HA.Mqtt.SetConfig passé sous silence")


def test_message_d_une_reponse_acceptee_n_est_pas_une_erreur():
    """Réponse réelle de HEMS.SetLocal sur une batterie hors groupe."""
    lire = sys.modules["zlp.zendure"].interpreter_reponse_rpc
    r = lire("HEMS.SetLocal", 200,
             '{"message":"mode switch requested (not master, this device only)","code":200}')
    assert r["code"] == 200


def test_commande_directe_garde_le_voyant():
    import asyncio
    commande = coordinator.CoordinateurZendure.commande_directe
    c = _coord_console({"Device.SetControl": {"success": True, "properties": {}}})
    c.data = _donnees({**RAPPORT_REEL, "properties": {**RAPPORT_REEL["properties"],
                                                      "lampSwitch": 0}})
    asyncio.run(commande(c, {"acMode": 1, "inputLimit": 750}))
    assert c.zendure.appels[-1] == (
        "Device.SetControl", {"properties": {"acMode": 1, "inputLimit": 750, "lampSwitch": 0}})
    c2 = _coord_console({"Device.SetControl": {"success": False, "code": 7}})
    try:
        asyncio.run(commande(c2, {"outputLimit": 100}))
    except sys.modules["zlp.zendure"].ErreurZendure:
        pass
    else:
        raise AssertionError("refus de Device.SetControl passé sous silence")
    services = sys.modules["zlp.services"]
    assert services.commande_depuis_appel({"ac_mode": "decharge", "output_limit": 300}) == {
        "acMode": 2, "outputLimit": 300}
    assert services.masquer_secrets({"server": "x", "password": "s3cret", "l": [{"psk": "k"}],
                                     "vide": {"password": ""}}) == {
        "server": "x", "password": "***", "l": [{"psk": "***"}], "vide": {"password": ""}}

# --------------------------------------------------------------------------
# Passeport batterie (Device.GetPack) : valeurs relevées sur la 4000 réelle le
# 17/12/2026 à 16:57, 42 min après un démarrage. Numéro de série fictif.
# --------------------------------------------------------------------------
PASSEPORT_VIDE = {
    "sn": "BEAAXXXXX000001", "packType": 70, "socLevel": 10, "maxTemp": 2850,
    "batSysSocPct": 11, "batInitRtePct": 94, "batRemRtePct": 48, "batRteFadePct": 100,
    "batCalendarLifeYears": 15, "batCapEndThrdPct": 70, "soc20InitPowerW": 4019,
    "batRateCapAh": 0, "batRemCapAh": 0, "batRateEngkWh": 0, "batRemAvlEngkWh": 0,
    "batSysRateVoltV": 0, "batCycleLifeNbr": 0, "batCycleNbr": 0,
    "batAccuChDischTotalEngkWh": 0, "batCapDegRatePct": 0,
}
PASSEPORT_REMPLI = {
    **PASSEPORT_VIDE, "socLevel": 11,
    "batRateCapAh": 314, "batRemCapAh": 314, "batRateEngkWh": 8, "batRemAvlEngkWh": 8,
    "batSysMinVoltV": 21.6, "batSysMaxVoltV": 29.2, "batSysRateVoltV": 25.6,
    "batAccuChDischTotalEngkWh": 589.2, "batAccuChDischTotalCapAh": 22433,
    "batCycleLifeNbr": 10000, "batCycleNbr": 44, "batTempInforDegC": 11,
    "staticTempLowLmtDegC": -20, "staticTempHighLmtDegC": 60,
    "deepDischCountNbr": 0, "overChCountNbr": 0,
}


def _avec_pack(pack, passeports=None):
    console = {**CONSOLE_REELLE, "Device.GetPack": {"packData": [pack], "code": 200}}
    d = _avec_console(console)
    d.passeports = passeports or {}
    return d


def test_passeport_lu_tel_que_le_bms_le_donne():
    retenir = coordinator.retenir_passeports
    passeports = {}
    # Juste après un démarrage : passeport vide, rien n'est retenu ni affiché
    retenir(passeports, {"packData": [PASSEPORT_VIDE]}, 100.0)
    assert passeports == {}
    d = _avec_pack(PASSEPORT_VIDE, passeports)
    assert _valeur("pack_1_passeport", d) == "En attente du BMS"
    for cle in ("pack_1_cycles", "pack_1_energie_echangee", "pack_1_degradation"):
        assert _valeur(cle, d) == "INDISPONIBLE", cle
    # Passeport complet : valeurs du BMS, sans calcul
    retenir(passeports, {"packData": [PASSEPORT_REMPLI]}, LU_A)
    d = _avec_pack(PASSEPORT_REMPLI, passeports)
    assert _valeur("pack_1_passeport", d) == "Vérifié"
    assert _valeur("pack_1_cycles", d) == 44
    assert _valeur("pack_1_energie_echangee", d) == 589.2
    assert _valeur("pack_1_degradation", d) == 0
    assert _valeur("pack_1_capacite_nominale_bms", d) == 314
    assert _valeur("pack_1_capacite_restante_bms", d) == 8
    attributs = capteurs.attributs_passeport(d, 0)
    assert attributs["anomalies"] == [] and attributs["a_jour"] is True
    assert attributs["charge_echangee_ah"] == 22433 and attributs["tension_nominale_v"] == 25.6
    # Les champs incohérents du BMS ne sont pas repris
    assert not any("rte" in k.lower() or "soc20" in k.lower() for k in attributs)
    # Batterie redémarrée : le BMS vide le passeport, le dernier relevé reste
    retenir(passeports, {"packData": [PASSEPORT_VIDE]}, LU_A + 600)
    d = _avec_pack(PASSEPORT_VIDE, passeports)
    assert _valeur("pack_1_cycles", d) == 44
    assert capteurs.attributs_passeport(d, 0)["a_jour"] is False
    # Sans console : rien
    assert _valeur("pack_1_passeport", _avec_console(console={})) == "INDISPONIBLE"


def test_passeport_incoherent_n_est_pas_affiche():
    diagnostic = sys.modules["zlp.diagnostic"]
    assert diagnostic.verifier_passeport(PASSEPORT_REMPLI, 8.0) == []
    for defaut, motif in (
        ({"batSysSocPct": 34, "socLevel": 10}, "SOC"),          # relevé du 17/12 au matin
        ({"batRateEngkWh": 2}, "kWh"),                           # Ah × V incohérent
        ({"batRemCapAh": 400}, "supérieure"),
        ({"batCapDegRatePct": 30}, "dégradation"),
        ({"batTempInforDegC": 45}, "température"),
        ({"batCycleNbr": 900}, "cycles"),
    ):
        anomalies = diagnostic.verifier_passeport({**PASSEPORT_REMPLI, **defaut}, 8.0)
        assert any(motif in a for a in anomalies), (defaut, anomalies)
    # Capacité contredite par la table de l'intégration
    assert diagnostic.verifier_passeport(PASSEPORT_REMPLI, 2.4)
    passeports = {}
    coordinator.retenir_passeports(
        passeports, {"packData": [{**PASSEPORT_REMPLI, "batSysSocPct": 34}]}, LU_A)
    d = _avec_pack(PASSEPORT_REMPLI, passeports)
    assert _valeur("pack_1_passeport", d) == "Incohérent"
    assert _valeur("pack_1_cycles", d) == "INDISPONIBLE"


def test_uptime_sens_autorises_et_limites_produit():
    d = _avec_console(proprietes={"faultLevel": 1})
    assert _valeur("batterie_uptime", d) == 10                  # 640 s
    assert _valeur("sens_autorises", d) == "Charge seule"
    assert _valeur("sens_autorises", _avec_console(proprietes={"faultLevel": 0})) \
        == "Charge et décharge"
    assert _valeur("sens_autorises", _avec_console()) == "INDISPONIBLE"
    assert _valeur("batterie_uptime", _avec_console(console={})) == "INDISPONIBLE"
    d.shelly = {"sys": {"uptime": 7265}}
    assert _valeur("shelly_uptime", d) == 121
    # Extrait réel de Sys.GetZenconfig, réduit aux clés utiles
    texte = ("CONFIG_IDF_TARGET_ESP32C3=y\nCONFIG_DEVELOPER=\"X\"\n"
             "CONFIG_SELECTED_PRODUCT_MODEL=\"solarFlow4000MixPro\"\n"
             "CONFIG_PV_PORT_COUNT=2\nCONFIG_CHARGE_MAX_LIMIT=4000\n"
             "CONFIG_DISCHARGE_MAX_LIMIT=5000\nCONFIG_OUTPUT_MIN_LIMIT=50\n"
             "CONFIG_RS485_PRESENT=y\n# CONFIG_ZEN_ETH_RECLAIM_WIFI is not set\n"
             "# CONFIG_PV_REVERSE_ENABLE is not set\nCONFIG_BATTERY_PASSPORT_ENABLE=y\n")
    config = sys.modules["zlp.diagnostic"].lire_zenconfig(texte)
    assert config == {"SELECTED_PRODUCT_MODEL": "solarFlow4000MixPro", "PV_PORT_COUNT": 2,
                      "CHARGE_MAX_LIMIT": 4000, "DISCHARGE_MAX_LIMIT": 5000,
                      "OUTPUT_MIN_LIMIT": 50, "RS485_PRESENT": True,
                      "BATTERY_PASSPORT_ENABLE": True}
    import asyncio
    c = _coord_console({"Sys.GetZenconfig": {"text": texte, "size": 8122, "code": 200}})
    asyncio.run(coordinator.CoordinateurZendure._lire_console(c, 0))
    assert c._console["Sys.GetZenconfig"] == {"config": config}
    d = _avec_console({**CONSOLE_REELLE, "Sys.GetZenconfig": {"config": config}})
    assert _valeur("produit_sortie_min", d) == 50
    assert _valeur("produit_charge_max", d) == 4000
    assert _valeur("produit_decharge_max", d) == 5000
    assert _valeur("produit_sortie_min", _avec_console()) == "INDISPONIBLE"



MEMOIRE_REELLE = {
    "internalFree": 37412, "internalLargest": 20480, "internalFragPct": 42,
    "internalUsedPct": 82, "dmaFree": 29656, "dmaTotal": 202240, "tlsContig": 18432,
    "arenaActive": True, "arenaTotal": 25600, "arenaFree": 22604, "arenaMin": 7540,
    "arenaLargest": 18432, "arenaFallback": 0, "code": 200,
}
REGISTRE_REEL = {
    "sequence": 18098, "slotSeconds": 60, "historyBatches": 0, "ready": True,
    "planRunning": True, "clockValid": True, "dataReady": True, "autoStartOnTime": True,
    "startPolicy": "time_ready", "notReadyReason": "ready", "code": 200,
}


def test_memoire_et_alarmes_de_la_console():
    d = _avec_console({**CONSOLE_REELLE, "Sys.GetMemory": MEMOIRE_REELLE})
    assert _valeur("dma_libre", d) == 29656
    assert _binaire("memoire_critique", d) is False
    libre = next(x for x in capteurs.CAPTEURS if x.key == "memoire_libre")
    attributs = libre.attributs(d)
    assert attributs["dma_libre"] == 29656 and attributs["arene_echecs"] == 0
    assert attributs["arene_min"] == 7540 and attributs["plus_grand_bloc"] == 20480
    critique = next(x for x in binaires.BINAIRES if x.key == "memoire_critique")
    d = _avec_console({**CONSOLE_REELLE, "Sys.GetMemory": {**MEMOIRE_REELLE, "arenaFallback": 2}})
    assert _binaire("memoire_critique", d) is True
    assert critique.attributs(d) == {"tls_bas": False, "echec_tls": True, "dma_bas": False}
    # Sans Sys.GetMemory : indisponibles
    assert _valeur("dma_libre", _avec_console()) == "INDISPONIBLE"
    assert _binaire("memoire_critique", _avec_console()) == "INDISPONIBLE"


def test_sante_du_registre_d_energie():
    d = _avec_console({**CONSOLE_REELLE, "Energy.GetLedger": REGISTRE_REEL})
    assert _binaire("plan_energie_actif", d) is True
    assert _valeur("registre_en_attente", d) == 0
    plan = next(x for x in binaires.BINAIRES if x.key == "plan_energie_actif")
    assert plan.attributs(d) == {"raison": "ready", "raison_libelle": "Prêt",
                                 "horloge_valide": True,
                                 "politique_demarrage": "time_ready", "sequence": 18098}
    arrete = {**REGISTRE_REEL, "ready": False, "planRunning": False,
              "notReadyReason": "plan_not_started", "historyBatches": 37}
    d = _avec_console({**CONSOLE_REELLE, "Energy.GetLedger": arrete})
    assert _binaire("plan_energie_actif", d) is False
    assert _valeur("registre_en_attente", d) == 37
    # Libellé lisible, valeur brute conservée à côté
    assert plan.attributs(d)["raison"] == "plan_not_started"
    assert plan.attributs(d)["raison_libelle"] == \
        "Heure fiable, démarrage du plan d'énergie en attente"
    diagnostic = sys.modules["zlp.diagnostic"]
    libelle = diagnostic.libelle_raison_registre
    assert set(diagnostic.RAISONS_REGISTRE) == {
        "ready", "waiting_time", "plan_not_started", "waiting_data",
        "ledger_not_ready", "energy_disabled"}
    assert libelle("waiting_data") == "En attente des données de la carte principale"
    assert libelle("nouvelle_raison") == "Inconnue (nouvelle_raison)"
    assert libelle(None) is None and libelle("") is None
    d = _avec_console({**CONSOLE_REELLE, "Energy.GetLedger": {
        **REGISTRE_REEL, "notReadyReason": None}})
    assert plan.attributs(d)["raison_libelle"] is None
    # Ancien registre sans ces champs (relevé du 17/12) : indisponibles
    d = _avec_console()
    assert _binaire("plan_energie_actif", d) == "INDISPONIBLE"
    assert _valeur("registre_en_attente", d) == "INDISPONIBLE"
    d = _avec_console({**CONSOLE_REELLE, "Energy.GetLedger": {}})
    assert _binaire("plan_energie_actif", d) == "INDISPONIBLE"


def _memoire_neuve():
    return sys.modules["zlp.memoire"].Memoire()


def _sondage(m, uptime, lu):
    """Un sondage : Sys.GetStatus lu à `lu`, passé à la mémoire."""
    from datetime import datetime, timezone
    console = {**CONSOLE_REELLE, "Sys.GetStatus": {**CONSOLE_REELLE["Sys.GetStatus"],
                                                   "uptimeS": uptime}}
    d = _avec_console(console)
    d.console_lue_a = {k: lu for k in console}
    d.memoire = m
    m.mettre_a_jour(d, datetime.fromtimestamp(lu, timezone.utc))
    return d


def test_phase_indisponible_sans_redemarrage_detecte():
    m = _memoire_neuve()
    d = _sondage(m, 640, LU_A)            # premier démarrage connu : référence
    assert m.dernier_demarrage == LU_A - 640 and m.redemarrages == []
    assert _valeur("phase_demarrage", d) == "INDISPONIBLE"
    assert _valeur("redemarrages_jour", d) == 0
    phase = next(x for x in capteurs.CAPTEURS if x.key == "phase_demarrage")
    assert phase.attributs(d) == {}
    # Sans mémoire ni console : indisponible aussi
    assert _valeur("phase_demarrage", _avec_console(console={})) == "INDISPONIBLE"
    jour = next(x for x in capteurs.CAPTEURS if x.key == "redemarrages_jour")
    assert jour.attributs(_avec_console()) == {}


def test_phase_figee_malgre_la_latence_des_sondages():
    """uptimeS tronqué à la seconde et latence variable : lecture − uptime
    oscille de une à deux secondes. La phase affichée ne doit pas bouger."""
    m = _memoire_neuve()
    _sondage(m, 5000, LU_A)
    demarrage = LU_A + 6000.7              # vrai démarrage, en cours de seconde
    latences = (0.05, 1.9, 0.3, 1.2, 0.08, 1.75, 0.6, 1.95, 0.02, 1.4, 0.9, 1.6)
    phases, instants, bruts = set(), set(), set()
    for k, latence in enumerate(latences):
        reponse = demarrage + 25.3 + 60 * k + (k % 4) * 0.21   # la batterie répond
        uptime = int(reponse - demarrage)                       # tronqué à la seconde
        lu = reponse + latence                                  # horodatage côté HA
        d = _sondage(m, uptime, lu)
        phases.add(_valeur("phase_demarrage", d))
        instants.add(capteurs.attributs_phase(d)["instant"])
        bruts.add(int(lu - uptime) % 180)
    # Le bruit existe bien dans la mesure brute...
    assert len(bruts) > 1, bruts
    # ... mais ni l'instant stocké ni la phase ne bougent d'une seconde
    assert m.redemarrages_total == 1 and len(m.redemarrages) == 1
    assert len(phases) == 1 and len(instants) == 1
    assert m.dernier_demarrage == m.redemarrages[0]
    assert abs(m.redemarrages[0] - demarrage) < 2.5


def test_ecart_a_la_mediane_sur_le_cercle():
    """Comportement du calcul seulement : phases synthétiques choisies pour
    le test, aucune affirmation sur les redémarrages réels."""
    d = _avec_console()
    d.memoire = _memoire_neuve()
    base = 1797552000.0                 # instant de phase 0 (multiple de 180)

    def instants(*phases, cycle_depart=0):
        return [base + 180 * (cycle_depart + k) + p for k, p in enumerate(phases)]

    # Un seul redémarrage : rien à comparer
    d.memoire.redemarrages = instants(10)
    assert capteurs.attributs_phase(d)["ecart_a_la_mediane_s"] is None
    # Précédents de part et d'autre de 0 (170, 175, 178, 2, 5) : la médiane
    # circulaire est 178, pas 5 ni 90. Nouveau à 10 → 12 s après.
    d.memoire.redemarrages = instants(170, 175, 178, 2, 5, 10)
    assert capteurs.phase_demarrage(d) == 10
    assert capteurs.attributs_phase(d)["ecart_a_la_mediane_s"] == 12
    # Nouveau à 100 → 78 s avant la médiane (le plus court chemin sur le cercle)
    d.memoire.redemarrages = instants(170, 175, 178, 2, 5, 100)
    assert capteurs.attributs_phase(d)["ecart_a_la_mediane_s"] == -78
    # Seuls les 20 précédents comptent : 30 anciens à 90 s n'y changent rien
    anciens = instants(*([90] * 30))
    d.memoire.redemarrages = anciens + instants(*([40] * 20 + [45]), cycle_depart=100)
    assert capteurs.attributs_phase(d)["ecart_a_la_mediane_s"] == 5
    # Écart de 90 s pile : borne du cercle, compté +90 (plage −89 à +90)
    d.memoire.redemarrages = instants(0, 0, 0, 90)
    assert capteurs.attributs_phase(d)["ecart_a_la_mediane_s"] == 90


def test_phase_avec_son_incertitude_et_les_sauts_d_horloge():
    """La durée de la requête qui a détecté le redémarrage borne la phase ;
    un saut d'horloge entre les redémarrages comparés est signalé."""
    d = _avec_console()
    m = d.memoire = _memoire_neuve()
    base = 1797552000.0
    m.redemarrages = [base + 180 * k + 40 for k in range(5)]
    m.redemarrages_duree_s = [None, 0.2, 0.3, 0.2, 7.9]
    attributs = capteurs.attributs_phase(d)
    assert attributs["duree_requete_s"] == 7.9
    assert attributs["sauts_horloge_dans_la_comparaison"] == 0
    # Saut entre le premier et le dernier : signalé
    m.sauts_horloge = [{"instant": base + 400, "saut_s": 300.0}]
    assert capteurs.attributs_phase(d)["sauts_horloge_dans_la_comparaison"] == 1
    # Saut postérieur au dernier redémarrage : hors de la comparaison
    m.sauts_horloge = [{"instant": base + 2000, "saut_s": 300.0}]
    assert capteurs.attributs_phase(d)["sauts_horloge_dans_la_comparaison"] == 0
    # Durées inconnues (instants seuls) : None
    m.redemarrages_duree_s = []
    assert capteurs.attributs_phase(d)["duree_requete_s"] is None


# Passeport relevé 2 min après un redémarrage (17/12/2026, BMS 1.0.51) : les
# 43 champs sont là, les constantes d'usine à 0. Les valeurs non nulles sont
# celles du relevé réel. Numéro de série fictif.
def _passeport_non_alimente():
    diagnostic = sys.modules["zlp.diagnostic"]
    pack = {"sn": "BEAAXXXXX000001", "packType": 70, "socLevel": 10, "maxTemp": 2850}
    pack.update({c: 0 for c in diagnostic.CHAMPS_PASSEPORT})
    pack.update({"batSysSocPct": 11, "batInitRtePct": 94, "batRemRtePct": 48,
                 "batRteFadePct": 100, "batCalendarLifeYears": 15, "batCapEndThrdPct": 70,
                 "soc20InitPowerW": 4019, "soc80InitPowerW": 4019})
    return pack


def test_passeport_retourne_mais_non_alimente():
    diagnostic = sys.modules["zlp.diagnostic"]
    coherence = diagnostic.coherence_packs
    assert len(diagnostic.CHAMPS_PASSEPORT) == len(set(diagnostic.CHAMPS_PASSEPORT)) == 43
    assert set(diagnostic.CHAMPS_REMPLIS) <= set(diagnostic.CHAMPS_PASSEPORT)
    reel = _passeport_non_alimente()
    attendu = ("passeport retourné mais non alimenté : 43 champs présents, "
               "toutes les constantes d'usine à 0")
    assert diagnostic.passeport_non_alimente(reel)
    assert coherence(1, [reel]) == attendu
    # Relevé partiel (fixture historique) : même signature, moins de champs
    assert diagnostic.passeport_non_alimente(PASSEPORT_VIDE)
    assert "16 champs présents" in coherence(1, [PASSEPORT_VIDE])
    # Constantes absentes plutôt qu'à 0 : même défaut
    sans = {k: v for k, v in reel.items() if k not in ("batRateCapAh", "batCycleLifeNbr")}
    assert diagnostic.passeport_non_alimente(sans)
    # Passeport alimenté : rien
    assert not diagnostic.passeport_non_alimente(PASSEPORT_REMPLI)
    assert coherence(1, [PASSEPORT_REMPLI]) is None
    # Une seule constante renseignée : ce n'est plus ce défaut
    partiel = {**reel, "batRateCapAh": 314}
    assert not diagnostic.passeport_non_alimente(partiel)
    assert coherence(1, [partiel]) is None
    # Pack sans aucun champ de passeport : non pris en charge, pas ce défaut
    nu = {"sn": "BEAAXXXXX000001", "socLevel": 10}
    assert not diagnostic.passeport_non_alimente(nu)
    assert coherence(1, [nu]) == \
        "Device.GetPack ne contient aucun champ de passeport : non pris en charge"
    # Cas rares conservés : packs annoncés mais non retournés
    assert coherence(1, []) == \
        "1 pack(s) annoncé(s) par le rapport, aucun retourné par Device.GetPack"
    assert coherence(1, None) is not None
    assert coherence(0, []) is None and coherence(None, []) is None
    # Plusieurs anomalies à la fois, et plusieurs packs
    double = coherence(2, [reel])
    assert double.startswith("2 pack(s) annoncé(s) par le rapport, 1 retourné(s)")
    assert double.endswith(attendu) and " ; " in double
    deux = {**reel, "sn": "BEAAXXXXX000002"}
    assert coherence(2, [PASSEPORT_REMPLI, deux]) == "pack 2 : " + attendu
    # packNum absent du rapport : le défaut du passeport reste signalé
    assert coherence(None, [reel]) == attendu


def test_duree_du_passeport_non_alimente():
    suivre = coordinator.suivre_passeports_vides
    reel = _passeport_non_alimente()
    vides = {}
    suivre(vides, {"packData": [reel]}, LU_A)
    suivre(vides, {"packData": [reel]}, LU_A + 300)
    assert vides == {"BEAAXXXXX000001": LU_A}          # premier relevé de la série
    d = _avec_pack(reel)
    d.passeports_vides = vides
    assert capteurs.vide_depuis_min(d, 0, LU_A + 47 * 60 + 30) == 47
    attributs = capteurs.attributs_passeport(d, 0)
    assert attributs["coherence"].startswith("passeport retourné mais non alimenté : 43")
    assert isinstance(attributs["vide_depuis_min"], int)
    # Passeport revenu : la durée s'efface
    suivre(vides, {"packData": [PASSEPORT_REMPLI]}, LU_A + 900)
    assert vides == {}
    # Ni packData vide, ni pack sans champ de passeport, ni passeport partiel
    for reponse in ({"packData": []}, {},
                    {"packData": [{"sn": "BEAAXXXXX000001", "socLevel": 10}]},
                    {"packData": [{**reel, "batRateCapAh": 314}]}):
        suivre(vides, reponse, LU_A + 1000)
        assert vides == {}, reponse
    # Packs annoncés par le rapport, Device.GetPack vide : signalé, sans durée
    console = {**CONSOLE_REELLE, "Device.GetPack": {"packData": [], "code": 200}}
    d = _avec_console(console)
    attributs = capteurs.attributs_passeport(d, 0)
    assert "aucun retourné" in attributs["coherence"]
    assert attributs["vide_depuis_min"] is None


def test_duree_du_passeport_ne_couvre_pas_une_absence_du_pack():
    """Pack retiré puis remis, toujours sans passeport : la durée repart de
    son retour, elle ne compte pas les heures d'absence."""
    suivre = coordinator.suivre_passeports_vides
    reel = _passeport_non_alimente()
    autre = {**PASSEPORT_REMPLI, "sn": "BEAAXXXXX000009"}
    vides = {}
    suivre(vides, {"packData": [reel]}, LU_A)                     # vide dès 10:00
    # Le pack n'est plus listé (un autre l'est) : la série est close
    suivre(vides, {"packData": [autre]}, LU_A + 1800)
    assert vides == {}
    # Revenu 7 h 30 plus tard, toujours vide : la durée repart de là
    suivre(vides, {"packData": [reel]}, LU_A + 8 * 3600)
    assert vides == {"BEAAXXXXX000001": LU_A + 8 * 3600}
    d = _avec_pack(reel)
    d.passeports_vides = vides
    assert capteurs.vide_depuis_min(d, 0, LU_A + 8 * 3600 + 600) == 10
    # Un packData vide (démarrage de la batterie) n'efface rien
    suivre(vides, {"packData": []}, LU_A + 9 * 3600)
    assert vides == {"BEAAXXXXX000001": LU_A + 8 * 3600}


def test_coherence_des_packs_attend_15_min_apres_un_demarrage():
    """Le BMS vide le passeport à chaque démarrage et ne le redonne que plus
    tard : pas d'anomalie pendant les 15 premières minutes."""
    from datetime import datetime, timezone
    diagnostic = sys.modules["zlp.diagnostic"]
    coherence = diagnostic.coherence_packs
    reel = _passeport_non_alimente()
    assert diagnostic.DELAI_PASSEPORT_S == 900
    for pack_data in ([], [reel], None):
        assert coherence(1, pack_data, 120) is None
        assert coherence(1, pack_data, 899) is None
        assert coherence(1, pack_data, 900) is not None
        assert coherence(1, pack_data, None) is not None       # inconnu : signalé
    # Temps depuis le démarrage, d'après la dernière lecture de l'uptime
    d = _avec_console()                                        # uptime 640 lu à LU_A
    assert capteurs.depuis_demarrage_s(d, LU_A) == 640
    assert capteurs.depuis_demarrage_s(d, LU_A + 300) == 940
    assert capteurs.depuis_demarrage_s(_avec_console(console={}), LU_A) is None
    # Branché dans l'attribut du capteur de passeport
    console = {**CONSOLE_REELLE, "Device.GetPack": {"packData": [], "code": 200},
               "Sys.GetStatus": {**CONSOLE_REELLE["Sys.GetStatus"], "uptimeS": 60}}
    d = _avec_console(console)
    d.console_lue_a = {k: datetime.now(timezone.utc).timestamp() for k in console}
    assert capteurs.attributs_passeport(d, 0)["coherence"] is None


def test_compteur_lu_par_le_hems():
    assert _valeur("compteur_hems", _avec_console()) == "INDISPONIBLE"     # brand 0
    topo = {**CONSOLE_REELLE["HEMS.GetLcnTopology"], "brand": 13, "meterIp": "10.0.0.9",
            "pollMs": 1000, "aPower": 120, "bPower": -15, "cPower": 40, "totalPower": 145}
    d = _avec_console({**CONSOLE_REELLE, "HEMS.GetLcnTopology": topo})
    assert _valeur("compteur_hems", d) == "Shelly (CT1)"
    attributs = capteurs.attributs_compteur_hems(d)
    assert attributs["marque_firmware"] == "METER_ZENDURE_SHELLY_CT1"
    assert attributs["periode_ms"] == 1000 and attributs["total"] == 145
    d = _avec_console({**CONSOLE_REELLE, "HEMS.GetLcnTopology": {**topo, "brand": 7}})
    assert _valeur("compteur_hems", d) == "UNKNOWN (7)"


def test_bloc_ticket_du_passeport_non_alimente():
    """Sortie de diagnostic collable dans un ticket fabricant : firmware,
    dernier démarrage, durée du défaut, champs concernés. Jamais de SN."""
    diagnostics = _charge("diagnostics")
    reel = _passeport_non_alimente()
    console = {**CONSOLE_REELLE, "Device.GetPack": {"packData": [reel], "code": 200}}
    d = _avec_console(console)
    d.passeports_vides = {"BEAAXXXXX000001": LU_A - 47 * 60}
    d.memoire = _memoire_neuve()
    d.memoire.dernier_demarrage = LU_A - 640
    sortie = diagnostics.diagnostics_depuis(d, LU_A)
    ticket = sortie["ticket_passeport"]
    assert ticket[0].startswith("Battery passport returned but not populated")
    assert ticket[1] == ("Firmware: MASTER 2.1.15, AC 2.1.44, BMS_AB3600Pro 1.0.51, "
                         "ESP32 3.0.34")
    assert ticket[2].startswith("Last boot (network module uptime): 2026-12-")
    assert ticket[3] == "Pack 1: 43/43 passport fields present"
    assert ticket[4].startswith("Pack 1: factory constants at 0 or missing since 47 min")
    assert ticket[4].endswith("batRateCapAh, batRateEngkWh, batSysRateVoltV, batCycleLifeNbr")
    assert ticket[5].startswith("Pack 1: other fields at 0 (31): ")
    assert "batCycleNbr" in ticket[5] and "batInitRtePct" not in ticket[5]
    # Aucun numéro de série, même fictif, ni adresse
    texte = "\n".join(ticket)
    assert "BEAA" not in texte and "EEE3" not in texte and "192." not in texte
    # Passeport alimenté, ou pas encore de relevé : rien
    console_ok = {**CONSOLE_REELLE, "Device.GetPack": {"packData": [PASSEPORT_REMPLI]}}
    assert diagnostics.diagnostics_depuis(_avec_console(console_ok), LU_A) == \
        {"ticket_passeport": None}
    assert diagnostics.diagnostics_depuis(None, LU_A) == {"ticket_passeport": None}
    # Durée inconnue (relance de Home Assistant) et mémoire absente
    d.passeports_vides, d.memoire = {}, None
    ticket = diagnostics.diagnostics_depuis(d, LU_A)["ticket_passeport"]
    assert ticket[2].endswith("unknown") and "since unknown" in ticket[4]


def test_attribut_des_intervalles_courts():
    """La limite de fusion sous 30 s est visible dans les données."""
    d = _avec_console()
    d.memoire = _memoire_neuve()
    b = 1797552000.0
    d.memoire.redemarrages = [b, b + 45, b + 400, b + 431.5]
    d.memoire.redemarrages_total = 4
    jour = next(x for x in capteurs.CAPTEURS if x.key == "redemarrages_jour")
    attributs = jour.attributs(d)
    assert attributs["intervalles_sous_60s"] == [45.0, 31.5]
    d.memoire.redemarrages = [b, b + 180, b + 400]
    assert jour.attributs(d)["intervalles_sous_60s"] == []
    # Variation, latence et sauts d'horloge exposés tels quels, chacun sous
    # son nom (valeurs choisies pour le test)
    assert attributs["variation_instant_max_s"] is None and attributs["variation_mesures"] == 0
    assert attributs["variations_instant_plus_grandes_s"] == []
    assert attributs["latence_s"] is None and attributs["latences_plus_longues_s"] == []
    assert attributs["sauts_horloge"] == [] and attributs["sauts_horloge_total"] == 0
    m = d.memoire
    m.variations_max, m.variation_mesures = [25.4, 2.9, 2.6, 2.3, 2.1], 1440
    m.latences_max, m.latence_mesures, m.derniere_latence_s = [8.0, 1.2], 1441, 0.3
    m.sauts_horloge, m.sauts_horloge_total = [{"instant": b + 50, "saut_s": 300.0}], 1
    attributs = jour.attributs(d)
    assert (attributs["variation_instant_max_s"], attributs["variation_mesures"]) == (25.4, 1440)
    assert attributs["variations_instant_plus_grandes_s"] == [25.4, 2.9, 2.6, 2.3, 2.1]
    assert attributs["latence_s"] == 0.3 and attributs["latences_plus_longues_s"] == [8.0, 1.2]
    assert attributs["latence_mesures"] == 1441
    assert attributs["sauts_horloge"][0]["saut_s"] == 300.0
    assert attributs["sauts_horloge"][0]["instant"].startswith("2026-12-")
    assert "gigue_max_s" not in attributs



def test_capteur_des_reculs_du_registre():
    memoire = sys.modules["zlp.memoire"]
    d = _avec_console()
    d.memoire = memoire.Memoire()
    # Rien relevé encore : indisponible plutôt que 0
    assert _valeur("registre_reculs", d) == "INDISPONIBLE"
    d.memoire.cumuls_registre = {"gridInput": {"valueMs": 0}}
    assert _valeur("registre_reculs", d) == 0
    d.memoire.reculs_registre = [
        {"instant": LU_A, "canal": "gridInput", "avant_wh": 5.0, "apres_wh": 0.0,
         "recul_wh": 5.0, "a_zero": True, "pret": True, "sequence_avant": 7,
         "sequence_apres": 0},
        {"instant": LU_A + 60, "canal": "outputHome", "avant_wh": 9.0, "apres_wh": 8.0,
         "recul_wh": 1.0, "a_zero": False, "pret": True, "sequence_avant": 0,
         "sequence_apres": 1},
    ]
    d.memoire.reculs_registre_total = 2
    assert _valeur("registre_reculs", d) == 2
    capteur = next(x for x in capteurs.CAPTEURS if x.key == "registre_reculs")
    attributs = capteur.attributs(d)
    assert attributs["dont_a_zero"] == 1
    assert attributs["derniers"][0]["instant"].startswith("2026-12-")
    assert attributs["derniers"][1]["canal"] == "outputHome"
    assert capteur.attributs(_avec_console()) == {}


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    echecs = 0
    for t in tests:
        try:
            t()
            print(f"  OK     {t.__name__}")
        except AssertionError as err:
            echecs += 1
            print(f"  ECHEC  {t.__name__}\n           {err}")
        except Exception as err:  # noqa: BLE001
            echecs += 1
            print(f"  ERREUR {t.__name__}\n           {type(err).__name__}: {err}")
    print(f"\n{len(_toutes_descriptions())} capteurs declares")
    print(f"RESULTAT : {len(tests) - echecs}/{len(tests)} tests au vert")
    sys.exit(1 if echecs else 0)
