"""Sondage périodique de la batterie et du Shelly."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_EM_CANAL,
    CONF_MAJ_AUTO,
    CONF_SHELLY_HOST,
    DOMAIN,
    INTERVALLE_CONSOLE,
    INTERVALLE_SONDAGE,
    INTERVALLE_VERSIONS,
    KVS_VERSION_SCRIPT,
    PREFIXE,
    SCRIPT_EMBARQUE,
)
from .diagnostic import lire_zenconfig, passeport_non_alimente, passeport_rempli
from .memoire import NB_PACKS_MAX, Memoire
from .shelly import ClientShelly, ErreurShelly
from .zendure import ClientZendure, ErreurZendure, MethodeInconnue, masquer_secrets

_LOGGER = logging.getLogger(__name__)

# Méthodes de la console relues périodiquement, avec leur intervalle (s).
# Pas Device.GetStatus : il redit le rapport déjà lu. Pas HA.Mqtt.GetConfig :
# il renvoie le mot de passe du broker en clair.
INTERVALLE_PASSEPORT = 300

CONSOLE_A_LIRE: dict[str, int] = {
    "Sys.GetStatus": INTERVALLE_CONSOLE,
    "HEMS.GetLcnStatus": INTERVALLE_CONSOLE,
    "HEMS.GetLcnTopology": INTERVALLE_CONSOLE,
    "Energy.GetLedger": INTERVALLE_CONSOLE,
    "Device.GetInfo": INTERVALLE_CONSOLE,
    "MQTT.GetConfig": INTERVALLE_CONSOLE,
    "HA.Mqtt.GetStatus": INTERVALLE_CONSOLE,
    "Sys.GetMemory": INTERVALLE_CONSOLE,
    "OTA.GetStatus": INTERVALLE_CONSOLE,
    "Device.GetVer": INTERVALLE_VERSIONS,
    # Passeport batterie : évolue lentement, mais se vide à chaque démarrage
    # et revient plus tard : relu toutes les 5 min pour le récupérer tôt.
    "Device.GetPack": INTERVALLE_PASSEPORT,
    # Limites du produit (configuration de compilation) : ne changent qu'avec
    # le firmware. Réponse de 8 Ko, réduite aux clés utiles dès réception.
    "Sys.GetZenconfig": INTERVALLE_VERSIONS,
}

# Horloges des réponses de la console (remplaçables dans les bancs d'essai).
# time.time() est l'horodatage que donne dt_util.now().timestamp().
_horloge_murale = time.time
_horloge_mono = time.monotonic


def retenir_passeports(passeports: dict[str, dict[str, Any]],
                       reponse: dict[str, Any], maintenant: float) -> None:
    """Garde le dernier passeport complet de chaque pack (Device.GetPack).

    Le BMS vide le passeport à chaque démarrage de la batterie et ne le
    renvoie qu'un moment après : une réponse vide n'efface rien.
    """
    for pack in reponse.get("packData") or []:
        if isinstance(pack, dict) and pack.get("sn") and passeport_rempli(pack):
            passeports[str(pack["sn"])] = {"pack": dict(pack), "lu_a": maintenant}


def suivre_passeports_vides(vides: dict[str, float],
                            reponse: dict[str, Any], maintenant: float) -> None:
    """Retient depuis quand le passeport de chaque pack est non alimenté.

    « Non alimenté » : champs du passeport présents, constantes d'usine à 0
    (diagnostic.passeport_non_alimente). Un packData vide ou un pack sans
    aucun champ de passeport ne déclenche rien : ce n'est pas ce défaut.
    Premier relevé d'une série, effacé dès que le passeport revient, et
    aussi dès que le pack n'est plus listé par un packData non vide (pack
    retiré ou remplacé) : la durée annoncée ne couvre jamais une absence.
    Un packData vide n'efface rien : le BMS en renvoie un à chaque démarrage.
    Non sauvegardé : après une relance de Home Assistant, la durée repart
    du premier relevé suivant.
    """
    presents = set()
    for pack in reponse.get("packData") or []:
        if not isinstance(pack, dict) or not pack.get("sn"):
            continue
        sn = str(pack["sn"])
        presents.add(sn)
        if passeport_non_alimente(pack):
            vides.setdefault(sn, maintenant)
        else:
            vides.pop(sn, None)
    if presents:
        for sn in [s for s in vides if s not in presents]:
            del vides[sn]


# Script du Shelly arrêté depuis ce délai : batterie remise à 0 W.
DELAI_REPLI_S = 30


@dataclass
class Donnees:
    """Instantané de l'installation."""

    rapport: dict[str, Any] | None = None
    erreur_batterie: str | None = None
    shelly: dict[str, Any] = field(default_factory=dict)
    kvs: dict[str, Any] = field(default_factory=dict)
    script: dict[str, Any] | None = None
    memoire: Memoire | None = None
    # Dernières réponses de la console locale, par méthode (« Sys.GetStatus »…).
    # Vide si le firmware n'a pas de console.
    console: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Instant (horodatage) d'ARRIVÉE de chaque réponse : l'uptime n'a de sens
    # qu'avec lui. Le même instant à l'horloge monotone (insensible aux sauts
    # de l'heure murale), et la durée de la requête : la valeur lue a été
    # mesurée par la batterie quelque part dans cette durée.
    console_lue_a: dict[str, float] = field(default_factory=dict)
    console_lue_mono: dict[str, float] = field(default_factory=dict)
    console_duree_s: dict[str, float] = field(default_factory=dict)
    # Dernier passeport batterie complet de chaque pack, par numéro de série :
    # {"pack": champs de Device.GetPack, "lu_a": horodatage}. Conservé d'un
    # démarrage de la batterie à l'autre, le BMS le vidant un moment.
    passeports: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Pack (numéro de série) -> horodatage du premier relevé au passeport vide.
    passeports_vides: dict[str, float] = field(default_factory=dict)

    def rpc(self, methode: str) -> dict[str, Any]:
        """Dernière réponse connue d'une méthode de la console, ou {}."""
        return self.console.get(methode) or {}

    @property
    def console_disponible(self) -> bool:
        return bool(self.console)

    @property
    def proprietes(self) -> dict[str, Any]:
        return (self.rapport or {}).get("properties") or {}

    @property
    def packs(self) -> list[dict[str, Any]]:
        return (self.rapport or {}).get("packData") or []

    @property
    def sn(self) -> str:
        return (self.rapport or {}).get("sn") or ""

    @property
    def produit(self) -> str:
        return (self.rapport or {}).get("product") or ""

    @property
    def batterie_joignable(self) -> bool:
        return self.rapport is not None

    @property
    def script_actif(self) -> bool:
        return bool((self.script or {}).get("running"))

    def vc(self, composant: str) -> Any:
        """Valeur d'un composant virtuel du Shelly, p. ex. « number:200 »."""
        bloc = self.shelly.get(composant)
        if isinstance(bloc, dict):
            return bloc.get("value")
        return None

    @property
    def canal_em(self) -> int:
        """Pince du Shelly suivie par la régulation, d'après son propre réglage."""
        try:
            return min(2, max(0, int(self.kvs.get("zendure_em", 0))))
        except (TypeError, ValueError):
            return 0

    @property
    def reseau(self) -> float | None:
        """Puissance au point de livraison, en watts. Positif = soutirage.

        Lue sur la pince que la régulation suit réellement : en afficher une
        autre donnerait un tableau de bord cohérent en apparence et faux en
        pratique.
        """
        bloc = self.shelly.get(f"em1:{self.canal_em}")
        if not isinstance(bloc, dict):
            return None
        valeur = bloc.get("act_power")
        try:
            return round(float(valeur), 1)
        except (TypeError, ValueError):
            return None


class CoordinateurZendure(DataUpdateCoordinator[Donnees]):
    """Interroge le Shelly puis la batterie, à chaque cycle."""

    def __init__(self, hass: HomeAssistant, entree) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=INTERVALLE_SONDAGE),
        )
        session = async_get_clientsession(hass)
        self.entree = entree
        # L'adresse modifiée dans les options prime sur celle de l'installation.
        self.shelly = ClientShelly(
            session, entree.options.get(CONF_SHELLY_HOST, entree.data[CONF_SHELLY_HOST]))
        self.zendure = ClientZendure(session, "")
        self._id_script: int | None = None
        self.memoire = Memoire()
        self._store: Store = Store(hass, 1, f"{DOMAIN}.{entree.entry_id}")
        # Numéro de série et modèle retenus d'un démarrage à l'autre : si la
        # batterie ne répond pas au démarrage de Home Assistant, les entités
        # restent rattachées au bon appareil au lieu d'en créer un fantôme.
        self._store_identite: Store = Store(hass, 1, f"{DOMAIN}.{entree.entry_id}.identite")
        self.identite: dict[str, str] = {}
        self._script_arrete_depuis: float | None = None
        self._repli_fait = False
        self._code_embarque: str | None = None
        self.version_embarquee: str | None = None
        self._maj_tentee: str | None = None
        self.deploiement_en_cours = False
        # Console locale : réponses conservées d'un relevé à l'autre, méthodes
        # absentes de ce firmware (on cesse de les demander), échéances.
        self._console: dict[str, dict[str, Any]] = {}
        self._console_lue_a: dict[str, float] = {}
        self._console_lue_mono: dict[str, float] = {}
        self._console_duree_s: dict[str, float] = {}
        self._console_absente: set[str] = set()
        self._console_echeances: dict[str, float] = {}
        self._passeports: dict[str, dict[str, Any]] = {}
        self._passeports_vides: dict[str, float] = {}

    # -- script de régulation embarqué ---------------------------------------

    async def async_charger_script_embarque(self) -> None:
        chemin = os.path.join(os.path.dirname(__file__), SCRIPT_EMBARQUE)

        def lire() -> str:
            with open(chemin, encoding="utf-8") as fichier:
                return fichier.read()

        try:
            self._code_embarque = await self.hass.async_add_executor_job(lire)
        except OSError as err:
            _LOGGER.error("script embarqué illisible (%s) : pas de mise à jour du Shelly", err)
            return
        self.version_embarquee = version_du_script(self._code_embarque)

    @property
    def version_shelly(self) -> str | None:
        """Version du script installé, ou None s'il est antérieur à 1.2.0
        (il ne publiait pas encore sa version)."""
        if not self.data:
            return None
        v = self.data.kvs.get(KVS_VERSION_SCRIPT)
        return str(v) if v else None

    @property
    def script_a_jour(self) -> bool:
        """À jour, ou plus récent que le script embarqué (déployé à la main, par
        exemple pour l'essayer avant sa release) : on ne le rétrograde jamais."""
        return (bool(self.version_embarquee)
                and not version_plus_recente(self.version_embarquee, self.version_shelly))

    async def async_deployer_script(self) -> None:
        """Pousse le script embarqué sur le Shelly, vérifié par relecture.

        Les réglages ne bougent pas : ils vivent dans le KVS et les composants
        virtuels, que le script retrouve au démarrage. Pendant les quelques
        secondes d'écriture, la batterie garde sa consigne ; si le dépôt
        échoue, le script reste arrêté et le repli à 0 W prend le relais.
        """
        if self._code_embarque is None:
            raise ErreurShelly("script embarqué indisponible")
        if self._id_script is None:
            raise ErreurShelly("aucun script de régulation repéré sur le Shelly")
        self.deploiement_en_cours = True
        self.async_update_listeners()
        try:
            await self.shelly.script_deployer(self._id_script, self._code_embarque)
        finally:
            self.deploiement_en_cours = False
        ir.async_delete_issue(self.hass, DOMAIN, "maj_script_echec")
        await self.async_request_refresh()

    async def async_relancer_script(self) -> None:
        """Arrête puis redémarre le script, sans toucher à son code.

        L'interruption ne dure qu'un instant, bien en deçà des 30 s du repli
        à 0 W : la batterie garde sa consigne le temps du redémarrage.
        """
        if self._id_script is None:
            raise ErreurShelly("aucun script de régulation repéré sur le Shelly")
        await self.shelly.script_arreter(self._id_script)
        await self.shelly.script_demarrer(self._id_script)
        await self.async_request_refresh()

    def _planifier_maj_auto(self) -> None:
        """Une tentative par version et par démarrage : en cas d'échec, pas de
        boucle de redéploiement, une alerte de réparation à la place."""
        if not self.entree.options.get(CONF_MAJ_AUTO, True):
            return
        if (not self.version_embarquee or self.script_a_jour or self.deploiement_en_cours
                or self._id_script is None or self._maj_tentee == self.version_embarquee):
            return
        self._maj_tentee = self.version_embarquee
        self.hass.async_create_task(self._maj_auto())

    async def _maj_auto(self) -> None:
        avant = self.version_shelly or "antérieure à 1.2.0"
        _LOGGER.warning("mise à jour du script du Shelly : %s -> %s",
                        avant, self.version_embarquee)
        try:
            await self.async_deployer_script()
        except ErreurShelly as err:
            _LOGGER.error("mise à jour du script du Shelly impossible : %s", err)
            ir.async_create_issue(
                self.hass, DOMAIN, "maj_script_echec",
                is_fixable=False, severity=ir.IssueSeverity.ERROR,
                translation_key="maj_script_echec",
                translation_placeholders={"version": self.version_embarquee or "?",
                                          "erreur": str(err)})

    async def _repli_si_script_arrete(self, donnees: Donnees, maintenant: float) -> None:
        """Remet la batterie à 0 W si le script du Shelly est arrêté depuis 30 s.

        La batterie n'a aucun chien de garde : script arrêté (plantage, mise à
        jour du firmware, « Run on startup » oublié), elle garde sa dernière
        consigne indéfiniment, 3000 W de décharge injectés compris. C'est le
        filet de l'automatisation de la version YAML. Il ne couvre pas le
        script vivant mais muet : celui-là, le script le couvre lui-même.
        """
        if donnees.script is None:
            # État du script inconnu (Shelly qui n'a pas répondu à cet appel) :
            # ne rien conclure, comme le capteur YAML devenu indisponible.
            return
        if donnees.script_actif:
            self._script_arrete_depuis = None
            self._repli_fait = False
            return
        if self._script_arrete_depuis is None:
            self._script_arrete_depuis = maintenant
        if self._repli_fait or maintenant - self._script_arrete_depuis < DELAI_REPLI_S:
            return
        if not donnees.batterie_joignable or not donnees.sn:
            return   # réessayé au relevé suivant
        p = donnees.proprietes
        if not p.get("outputLimit") and not p.get("inputLimit"):
            self._repli_fait = True   # déjà au repos : rien à corriger
            return
        try:
            await self.zendure.ecrire(
                donnees.sn, {"smartMode": 1, "outputLimit": 0, "inputLimit": 0})
        except ErreurZendure as err:
            _LOGGER.warning("script du Shelly arrêté : remise à 0 W impossible (%s)", err)
            return
        self._repli_fait = True
        _LOGGER.warning(
            "script de régulation du Shelly arrêté depuis %d s : batterie remise à 0 W",
            DELAI_REPLI_S)

    # -- mémoire (compteurs, statistiques, santé) ----------------------------

    async def async_charger_memoire(self) -> None:
        """Recharge la mémoire ; à la première installation, reprend le YAML."""
        identite = await self._store_identite.async_load()
        if isinstance(identite, dict):
            self.identite = {k: str(v) for k, v in identite.items() if v}
        self.memoire = Memoire.depuis_dict(await self._store.async_load())
        if not self.memoire.amorcee:
            reprises = self.memoire.amorcer(await _anciennes_valeurs(self.hass))
            if reprises:
                _LOGGER.info("valeurs reprises de la version YAML : %s", ", ".join(reprises))
            await self._store.async_save(self.memoire.en_dict())

    async def async_sauver_memoire(self) -> None:
        await self._store.async_save(self.memoire.en_dict())

    def reinitialiser_sante(self) -> None:
        self.memoire.reinitialiser_sante()
        self._store.async_delay_save(self.memoire.en_dict, 1)
        self.async_update_listeners()

    @property
    def id_script(self) -> int | None:
        """Identifiant du script de régulation sur le Shelly, s'il est connu."""
        return self._id_script

    @property
    def canal_em(self) -> int:
        """Pince du Shelly à lire. Le réglage du Shelly fait foi.

        Il est aussi mémorisé dans l'entrée de configuration, mais c'est le
        script qui régule : afficher une autre pince que celle qu'il suit
        donnerait un tableau de bord cohérent en apparence et faux en réalité.
        """
        if self.data and "zendure_em" in self.data.kvs:
            return self.data.canal_em
        valeur = self.entree.options.get(
            CONF_EM_CANAL, self.entree.data.get(CONF_EM_CANAL, 0))
        try:
            return min(2, max(0, int(valeur)))
        except (TypeError, ValueError):
            return 0

    async def _async_update_data(self) -> Donnees:
        donnees = Donnees()

        # 1. Le Shelly d'abord : c'est lui qui sait où est la batterie.
        try:
            donnees.shelly = await self.shelly.etat_complet() or {}
            donnees.kvs = await self.shelly.kvs_lire_tout()
        except ErreurShelly as err:
            # Sans le Shelly, il n'y a plus ni régulation ni découverte :
            # inutile de prétendre que le reste est à jour.
            raise UpdateFailed(f"Shelly injoignable : {err}") from err

        try:
            if self._id_script is None:
                script = await self.shelly.trouver_script()
                self._id_script = script.get("id") if script else None
            if self._id_script is not None:
                donnees.script = await self.shelly.appel(
                    "Script.GetStatus", {"id": self._id_script})
        except ErreurShelly as err:
            _LOGGER.debug("état du script indisponible : %s", err)
            # Script supprimé puis recréé : il a changé d'identifiant. On le
            # recherchera par son nom au relevé suivant.
            self._id_script = None

        # 2. La batterie, dont l'adresse est publiée par le script.
        ip = str(donnees.kvs.get("zendure_ip") or "").strip()
        if ip:
            self.zendure.hote = ip
        if self.zendure.hote:
            try:
                donnees.rapport = await self.zendure.rapport()
            except ErreurZendure as err:
                # Une batterie momentanément muette ne doit pas faire
                # disparaître les entités du Shelly : on dégrade par partie.
                donnees.erreur_batterie = str(err)
                _LOGGER.debug("batterie injoignable : %s", err)
        else:
            donnees.erreur_batterie = "adresse de la batterie pas encore découverte"

        if donnees.batterie_joignable:
            await self._lire_console(dt_util.now().timestamp())
        donnees.console = dict(self._console)
        donnees.console_lue_a = dict(self._console_lue_a)
        donnees.console_lue_mono = dict(self._console_lue_mono)
        donnees.console_duree_s = dict(self._console_duree_s)
        donnees.passeports = dict(self._passeports)
        donnees.passeports_vides = dict(self._passeports_vides)

        await self._repli_si_script_arrete(donnees, dt_util.now().timestamp())

        self._retenir_identite(donnees)
        self.memoire.mettre_a_jour(donnees, dt_util.now())
        donnees.memoire = self.memoire
        # Sauvegarde différée : écrire sur disque toutes les 5 s userait la
        # carte SD pour rien. Au pire, une coupure perd une minute de cumul.
        self._store.async_delay_save(self.memoire.en_dict, 60)
        return donnees

    def _retenir_identite(self, donnees: Donnees) -> None:
        identite = identite_a_retenir(self.identite, donnees)
        if identite is not None:
            self.identite = identite
            self._store_identite.async_delay_save(lambda: dict(self.identite), 5)

    @property
    def sn(self) -> str:
        """Numéro de série courant, ou le dernier connu si la batterie se tait."""
        return (self.data.sn if self.data else "") or self.identite.get("sn", "")

    @property
    def produit(self) -> str:
        return (self.data.produit if self.data else "") or self.identite.get("produit", "")

    def async_update_listeners(self) -> None:
        super().async_update_listeners()
        # Après chaque relevé réussi, self.data est à jour : c'est le moment
        # de comparer la version du script à celle embarquée.
        if self.data is not None and self.last_update_success:
            self._planifier_maj_auto()

    async def ecrire_batterie(self, proprietes: dict[str, Any]) -> None:
        """Écrit des propriétés sur la batterie, numéro de série compris."""
        if not self.data or not self.data.sn:
            raise ErreurZendure("numéro de série inconnu : écriture refusée")
        await self.zendure.ecrire(self.data.sn, proprietes)
        await self.async_request_refresh()

    async def ecrire_batterie_persistant(self, proprietes: dict[str, Any]) -> None:
        """Écrit un réglage qui doit survivre à une coupure.

        La batterie n'enregistre en mémoire flash que lorsque smartMode vaut 0.
        On l'y place, on écrit, puis on rétablit smartMode à 1 : sans ce
        rétablissement, la batterie cesserait d'accepter les consignes rapides
        de la régulation. À réserver aux réglages rares (bornes SOC, plafonds) :
        la flash a un nombre de cycles d'écriture limité.
        """
        await self.ecrire_batterie({"smartMode": 0, **proprietes})
        await asyncio.sleep(2)
        await self.ecrire_batterie({"smartMode": 1})

    # -- console locale (POST /rpc) ------------------------------------------

    async def _lire_console(self, maintenant: float) -> None:
        """Relit les méthodes de la console dont l'échéance est passée.

        Une méthode absente du firmware n'est plus jamais redemandée. Au
        premier délai dépassé, on s'arrête là pour ce relevé : le serveur web
        de la batterie est occupé, inutile d'empiler les demandes.

        `maintenant` ne sert qu'aux échéances. Chaque réponse est horodatée à
        son arrivée (heure murale et horloge monotone), avec la durée de sa
        requête : horodater au début de la boucle avancerait l'instant de
        démarrage calculé de toute l'attente, la plus longue juste après un
        redémarrage, quand le serveur est le plus lent.
        """
        for methode, intervalle in CONSOLE_A_LIRE.items():
            if methode in self._console_absente:
                continue
            if maintenant < self._console_echeances.get(methode, 0):
                continue
            envoi = _horloge_mono()
            try:
                reponse = await self.zendure.rpc(methode)
            except MethodeInconnue:
                self._console_absente.add(methode)
                self._console.pop(methode, None)
                _LOGGER.debug("console : %s absente de ce firmware", methode)
                continue
            except ErreurZendure as err:
                _LOGGER.debug("console : %s illisible (%s)", methode, err)
                # Nouvel essai bientôt si la console a déjà répondu (simple
                # encombrement), beaucoup plus tard sinon (firmware sans
                # console qui ne répond pas proprement).
                attente = INTERVALLE_SONDAGE * 2 if self._console else INTERVALLE_CONSOLE * 5
                self._console_echeances[methode] = maintenant + attente
                return
            arrivee_mono, arrivee = _horloge_mono(), _horloge_murale()
            if methode == "Sys.GetZenconfig":
                reponse = {"config": lire_zenconfig(reponse.get("text"))}
            self._console[methode] = masquer_secrets(reponse)
            self._console_lue_a[methode] = arrivee
            self._console_lue_mono[methode] = arrivee_mono
            self._console_duree_s[methode] = round(arrivee_mono - envoi, 3)
            self._console_echeances[methode] = maintenant + intervalle
            if methode == "Device.GetPack":
                retenir_passeports(self._passeports, reponse, arrivee)
                suivre_passeports_vides(self._passeports_vides, reponse, arrivee)

    async def console_appeler(self, methode: str,
                              params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Appel direct à la console, pour les services et les boutons."""
        return await self.zendure.rpc(methode, params)

    async def changer_mode_local(self, local: bool, rapport_securite: bool | None = None) -> None:
        """Mode local (sans cloud Zendure) ou cloud, via HEMS.SetLocal.

        D'après le code de la console, la batterie redémarre pour appliquer un
        nouveau mode, et un maître de groupe HEMS entraîne tout le groupe.
        Renvoyer le mode déjà en place ne fait rien : constaté le 17/12/2026
        (réponse « not master, this device only », aucun redémarrage). Ce
        n'est donc PAS un moyen de redémarrer la batterie. Le rapport de sécurité (codes d'erreur envoyés
        au cloud malgré le mode local) n'a de sens qu'en mode local : comme la
        console officielle, on ne l'envoie pas pour un retour au cloud.
        """
        params: dict[str, Any] = {"runOffline": 1 if local else 0}
        if local and rapport_securite is not None:
            params["subEvent"] = 1 if rapport_securite else 0
        await self.zendure.rpc("HEMS.SetLocal", params)
        # La console répondra mal pendant le redémarrage : on la relira après.
        self._console_echeances.clear()

    async def redemarrer_batterie(self) -> None:
        """Redémarre la batterie en réécrivant à l'identique sa config MQTT HA.

        Le firmware n'a pas de commande de redémarrage, mais HA.Mqtt.SetConfig
        redémarre la batterie à chaque appel, même sans changement : constaté
        le 17/12/2026 (coupure une seconde après, de nouveau joignable 10 s
        plus tard, configuration relue identique). La config est relue juste
        avant ; le mot de passe du broker ne quitte jamais la mémoire.

        Seul le module réseau redémarre : ça ne suffit pas pour sortir du
        contrôle du PowerHub (vérifié le 17/12/2026), il faut alors
        redémarrer depuis l'application Zendure.
        """
        lue = await self.zendure.rpc("HA.Mqtt.GetConfig")
        config = config_ha_mqtt_a_renvoyer(lue)
        reponse = await self.zendure.rpc("HA.Mqtt.SetConfig", {"config": config})
        if reponse.get("success") is False:
            raise ErreurZendure(f"HA.Mqtt.SetConfig refusé (code {reponse.get('code')})")
        _LOGGER.warning("batterie : redémarrage demandé")
        # La console ne répondra pas pendant le redémarrage : on la relira après.
        self._console_echeances.clear()

    async def commande_directe(self, proprietes: dict[str, Any]) -> dict[str, Any]:
        """Device.SetControl : écrit des propriétés par la console.

        Différence utile avec /properties/write : un PowerHub maître du RS485
        provoque un refus explicite (VerrouModbus) au lieu d'une écriture
        acceptée puis effacée en silence. lampSwitch est toujours renvoyé avec
        sa valeur actuelle : absent, le firmware le remettrait à 1 (voyant
        allumé), comme le signale le code de la console officielle.
        """
        props = dict(proprietes)
        if "lampSwitch" not in props:
            actuel = (self.data.proprietes if self.data else {}).get("lampSwitch")
            props["lampSwitch"] = 0 if actuel == 0 else 1
        reponse = await self.zendure.rpc("Device.SetControl", {"properties": props})
        if reponse.get("success") is False:
            raise ErreurZendure(f"Device.SetControl refusé (code {reponse.get('code')})")
        await self.async_request_refresh()
        return reponse

    async def ecrire_composant_virtuel(self, composant: str, valeur: Any) -> None:
        await self.shelly.vc_ecrire(composant, valeur)
        await self.async_request_refresh()

    async def ecrire_kvs(self, cle: str, valeur: Any) -> None:
        await self.shelly.kvs_ecrire(cle, valeur)
        await self.async_request_refresh()


def identite_a_retenir(connue: dict[str, str], donnees: Donnees) -> dict[str, str] | None:
    """Nouvelle identité à mémoriser, ou None si rien n'a changé."""
    if not donnees.sn:
        return None
    nouvelle = {"sn": donnees.sn, "produit": donnees.produit or connue.get("produit", "")}
    return None if nouvelle == connue else nouvelle


_SERVEUR_MQTT = re.compile(r"^(mqtts?)://(\[[^\]]+\]|[^:/]+)(?::([0-9]+))?", re.IGNORECASE)


def config_ha_mqtt_a_renvoyer(lue: dict[str, Any]) -> dict[str, Any]:
    """Config MQTT HA à renvoyer telle quelle, d'après HA.Mqtt.GetConfig.

    Reproduit parseHaConfig puis haConfig de la console officielle : la
    lecture donne « server »: "mqtt://hôte:port", l'écriture attend protocol,
    server (l'hôte seul) et port séparés. Refuse plutôt que de risquer
    d'abîmer la configuration : broker absent, ou mot de passe non relu
    alors qu'un utilisateur est défini (l'écriture l'effacerait peut-être).
    """
    c = lue.get("data") if isinstance(lue.get("data"), dict) else lue
    brut = str(c.get("server") or "")
    protocole = "mqtts" if c.get("protocol") == "mqtts" else "mqtt"
    hote = str(c.get("host") or "")
    port = str(c.get("port") or "")
    trouve = _SERVEUR_MQTT.match(brut)
    if not hote and trouve:
        protocole = trouve.group(1).lower()
        hote = trouve.group(2)
        port = trouve.group(3) or port
    elif not hote:
        hote = brut
    if not hote:
        raise ErreurZendure(
            "MQTT vers Home Assistant non configuré sur la batterie : "
            "impossible de la redémarrer par ce moyen")
    config: dict[str, Any] = {
        "enable": bool(c.get("enable")),
        "protocol": protocole,
        "server": hote,
        "port": int(port) if port else (8883 if protocole == "mqtts" else 1883),
    }
    utilisateur = str(c.get("username") or "").strip()
    mot_de_passe = str(c.get("password") or "")
    # Un firmware qui masquerait le mot de passe (« *** ») le ferait écraser.
    masque = bool(mot_de_passe) and set(mot_de_passe) <= {"*", "•"}
    if masque or (utilisateur and not mot_de_passe):
        raise ErreurZendure(
            "mot de passe MQTT non relu : redémarrage refusé pour ne pas "
            "effacer la configuration MQTT de la batterie")
    if utilisateur:
        config["username"] = utilisateur
    if mot_de_passe:
        config["password"] = mot_de_passe
    return config


def version_du_script(code: str) -> str | None:
    """Lit « let SCRIPT_VERSION = "x.y.z"; » dans le code du script."""
    m = re.search(r'let\s+SCRIPT_VERSION\s*=\s*"([^"]+)"', code)
    return m.group(1) if m else None


def version_plus_recente(a: str | None, b: str | None) -> bool:
    """a est-elle plus récente que b ? Une version absente (script antérieur à
    1.2.0) est la plus ancienne ; une version illisible ne se compare pas, elle
    est seulement différente."""
    if not a:
        return False
    if not b:
        return True
    try:
        return tuple(int(x) for x in a.split(".")) > tuple(int(x) for x in b.split("."))
    except ValueError:
        return a != b


# Dernières valeurs de la version YAML, par grandeur de la mémoire.
def _sources_yaml() -> dict[str, str]:
    sources = {
        "energie_chargee": f"sensor.{PREFIXE}_energie_chargee",
        "energie_dechargee": f"sensor.{PREFIXE}_energie_dechargee",
        "energie_pv": f"sensor.{PREFIXE}_energie_pv",
        "rendement_charge": f"sensor.{PREFIXE}_rendement_charge",
        "rendement_decharge": f"sensor.{PREFIXE}_rendement_decharge",
        "derniere_calibration": f"sensor.{PREFIXE}_derniere_calibration",
    }
    for n in range(1, NB_PACKS_MAX + 1):
        sources[f"pack_{n}_energie_dc"] = f"sensor.{PREFIXE}_pack_{n}_energie_dc"
        sources[f"pack_{n}_capacite"] = f"input_number.{PREFIXE}_pack_{n}_capacite_estimee"
        sources[f"pack_{n}_ancre_soc"] = f"input_number.{PREFIXE}_pack_{n}_soh_ancre_soc"
        sources[f"pack_{n}_ancre_energie"] = f"input_number.{PREFIXE}_pack_{n}_soh_ancre_energie"
    return sources


ETATS_REMONTES = 50


def derniere_valeur_valide(etats: list[Any]) -> str | None:
    """La plus récente valeur exploitable d'une liste d'états enregistrés."""
    valides = [e for e in etats
               if getattr(e, "state", None) not in (None, "unknown", "unavailable", "")]
    if not valides:
        return None
    # L'ordre renvoyé par l'enregistreur a varié selon les versions : on
    # s'appuie sur l'horodatage quand il est là, sur la position sinon.
    if all(getattr(e, "last_updated", None) is not None for e in valides):
        return max(valides, key=lambda e: e.last_updated).state
    return valides[-1].state


async def _anciennes_valeurs(hass: HomeAssistant) -> dict[str, Any]:
    """État courant si les packages sont encore chargés, sinon l'enregistreur."""
    valeurs: dict[str, Any] = {}
    manquantes: dict[str, str] = {}
    for cle, entite in _sources_yaml().items():
        etat = hass.states.get(entite)
        if etat and etat.state not in ("unknown", "unavailable", ""):
            valeurs[cle] = etat.state
        else:
            manquantes[cle] = entite
    if not manquantes or "recorder" not in hass.config.components:
        return valeurs
    try:
        from homeassistant.components.recorder import get_instance, history

        for cle, entite in manquantes.items():
            # Plusieurs changements, pas seulement le dernier : pendant la
            # migration, le capteur YAML est souvent enregistré
            # « indisponible » juste avant son retrait. Constaté en réel : le
            # rendement de décharge n'était pas repris pour cette raison.
            derniers = await get_instance(hass).async_add_executor_job(
                history.get_last_state_changes, hass, ETATS_REMONTES, entite)
            v = derniere_valeur_valide(derniers.get(entite, []))
            if v is not None:
                valeurs[cle] = v
    except Exception as err:  # noqa: BLE001
        # La reprise est un confort : son échec ne doit pas bloquer l'installation.
        _LOGGER.warning("reprise des valeurs YAML impossible : %s", err)
    return valeurs

