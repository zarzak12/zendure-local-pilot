"""États binaires : veille, régulation en marche, erreur, liaisons, zéro soutirage."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .calculs import alarmes_memoire, memoire_critique
from .const import DOMAIN, VC_EN_VEILLE
from .coordinator import CoordinateurZendure, Donnees
from .diagnostic import libelle_raison_registre
from .entity import EntiteShelly, EntiteZendure


@dataclass(frozen=True, kw_only=True)
class DescriptionBinaire(BinarySensorEntityDescription):
    valeur: Callable[[Donnees], bool | None]
    shelly: bool = False
    attributs: Callable[[Donnees], dict[str, Any]] | None = None
    # Indisponible plutôt qu'« inconnu » quand la donnée n'existe pas
    # (firmware sans console locale, par exemple).
    present: Callable[[Donnees], bool] = lambda d: True


def _en_veille(d: Donnees) -> bool | None:
    valeur = d.vc(VC_EN_VEILLE)
    return bool(valeur) if valeur is not None else None


def _defaut(d: Donnees) -> bool | None:
    """Erreur signalée par la batterie : is_error seul, comme la version YAML.

    faultLevel n'est PAS un indicateur de défaut : une batterie saine, que
    l'application Zendure affiche sans aucun problème, renvoie faultLevel 1
    (constaté sur une SolarFlow 4000 MIX PRO). Sa signification n'est pas
    documentée ; il est exposé en attribut pour le diagnostic.
    """
    try:
        return int(d.proprietes["is_error"]) == 1
    except (KeyError, TypeError, ValueError):
        return None


def _reseau_connecte(d: Donnees) -> bool | None:
    try:
        return int(d.proprietes["gridState"]) == 1
    except (KeyError, TypeError, ValueError):
        return None


def _booleen(source: dict[str, Any], cle: str) -> bool | None:
    valeur = source.get(cle)
    return bool(valeur) if valeur is not None else None


def esclave_powerhub(d: Donnees) -> bool | None:
    """La batterie obéit-elle à un PowerHub (esclave Modbus du RS485) ?

    slaveAddr différent de 0 suffit, même RS485 débranché : la batterie
    n'exécute alors plus aucune consigne extérieure (constaté le 29/11/2026).
    Remède : slaveAddr à 0 puis redémarrage de la batterie.
    """
    try:
        return int(d.proprietes["slaveAddr"]) != 0
    except (KeyError, TypeError, ValueError):
        return None


BINAIRES: tuple[DescriptionBinaire, ...] = (
    DescriptionBinaire(
        key="script_shelly",
        name="Script Shelly",
        device_class=BinarySensorDeviceClass.RUNNING,
        valeur=lambda d: d.script_actif,
        shelly=True,
    ),
    DescriptionBinaire(
        # Le Shelly signale ici un plantage, une erreur de syntaxe, un manque
        # de mémoire… Le message exact est en attribut de « script état ».
        key="script_erreur",
        name="Script en erreur",
        device_class=BinarySensorDeviceClass.PROBLEM,
        valeur=lambda d: bool(d.script.get("errors")) if d.script is not None else None,
        shelly=True,
    ),
    DescriptionBinaire(
        key="en_veille",
        name="En veille",
        icon="mdi:power-sleep",
        valeur=_en_veille,
        shelly=True,
    ),
    DescriptionBinaire(
        key="batterie_joignable",
        name="Liaison batterie",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        valeur=lambda d: d.batterie_joignable,
        shelly=True,
    ),
    DescriptionBinaire(
        # « erreur » et non « défaut » : c'est l'identifiant de la version YAML,
        # dont l'historique est ainsi conservé à la migration.
        key="erreur",
        name="Erreur",
        device_class=BinarySensorDeviceClass.PROBLEM,
        valeur=_defaut,
        attributs=lambda d: {"is_error": d.proprietes.get("is_error"),
                             "fault_level": d.proprietes.get("faultLevel")},
    ),
    DescriptionBinaire(
        key="reseau_connecte",
        name="Réseau connecté",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        valeur=_reseau_connecte,
    ),
    DescriptionBinaire(
        key="zero_soutirage",
        name="Zéro soutirage",
        icon="mdi:transmission-tower-off",
        valeur=lambda d: (d.reseau <= 0) if d.reseau is not None else None,
        shelly=True,
    ),
    # ---- Qui pilote la batterie ? ----
    DescriptionBinaire(
        # Le HEMS réécrit les consignes à son rythme : tant qu'il tourne, ni
        # le script ni HA ne tiennent la batterie.
        key="hems_actif",
        name="HEMS actif",
        icon="mdi:home-lightning-bolt",
        valeur=lambda d: _booleen(d.rpc("HEMS.GetLcnStatus"), "running"),
        present=lambda d: "running" in d.rpc("HEMS.GetLcnStatus"),
    ),
    DescriptionBinaire(
        key="mode_local",
        name="Mode local",
        icon="mdi:cloud-off-outline",
        valeur=lambda d: _booleen(d.rpc("Sys.GetStatus"), "localMode"),
        present=lambda d: "localMode" in d.rpc("Sys.GetStatus"),
        attributs=lambda d: {"rapport_securite": d.rpc("Sys.GetStatus").get("safetyReport")},
    ),
    DescriptionBinaire(
        key="cloud_zendure",
        name="Cloud Zendure connecté",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=lambda d: _booleen(d.rpc("MQTT.GetConfig"), "connected"),
        present=lambda d: "connected" in d.rpc("MQTT.GetConfig"),
        attributs=lambda d: {"broker": d.rpc("MQTT.GetConfig").get("url"),
                             "liaison": d.rpc("MQTT.GetConfig").get("net")},
    ),
    DescriptionBinaire(
        key="mqtt_ha",
        name="MQTT vers HA connecté",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=lambda d: _booleen(d.rpc("HA.Mqtt.GetStatus"), "connected"),
        present=lambda d: "connected" in d.rpc("HA.Mqtt.GetStatus"),
    ),
    DescriptionBinaire(
        key="mise_a_jour_batterie",
        name="Mise à jour de la batterie",
        icon="mdi:update",
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=lambda d: _booleen(d.rpc("OTA.GetStatus"), "otaStarted"),
        present=lambda d: "otaStarted" in d.rpc("OTA.GetStatus"),
        attributs=lambda d: {"etape": d.rpc("OTA.GetStatus").get("currentStepText"),
                             "progression": d.rpc("OTA.GetStatus").get("totalProgress"),
                             "echec": d.rpc("OTA.GetStatus").get("failReasonText")},
    ),
    DescriptionBinaire(
        key="esclave_powerhub",
        name="Esclave du PowerHub",
        icon="mdi:lan-connect",
        valeur=esclave_powerhub,
        present=lambda d: "slaveAddr" in d.proprietes,
        attributs=lambda d: {"slave_addr": d.proprietes.get("slaveAddr"),
                             "liaison_rs485": d.proprietes.get("powerhubStatus")},
    ),
    # Seuils de la console Zendure elle-même (voir calculs.alarmes_memoire).
    # Les attributs disent laquelle des trois conditions a déclenché.
    DescriptionBinaire(
        key="memoire_critique",
        name="Mémoire critique",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=lambda d: memoire_critique(d.rpc("Sys.GetMemory")),
        present=lambda d: alarmes_memoire(d.rpc("Sys.GetMemory")) is not None,
        attributs=lambda d: alarmes_memoire(d.rpc("Sys.GetMemory")) or {},
    ),
    # Plan d'énergie : le sous-système d'où sort la remontée toutes les
    # 3 minutes. Un arrêt pendant un calme serait la trace du mécanisme.
    DescriptionBinaire(
        key="plan_energie_actif",
        name="Plan d'énergie actif",
        icon="mdi:calendar-sync",
        entity_category=EntityCategory.DIAGNOSTIC,
        valeur=lambda d: _booleen(d.rpc("Energy.GetLedger"), "planRunning"),
        present=lambda d: "planRunning" in d.rpc("Energy.GetLedger"),
        attributs=lambda d: {
            "raison": d.rpc("Energy.GetLedger").get("notReadyReason"),
            "raison_libelle": libelle_raison_registre(
                d.rpc("Energy.GetLedger").get("notReadyReason")),
            "horloge_valide": d.rpc("Energy.GetLedger").get("clockValid"),
            "politique_demarrage": d.rpc("Energy.GetLedger").get("startPolicy"),
            # N'avance que quand de l'énergie passe : ne date rien.
            "sequence": d.rpc("Energy.GetLedger").get("sequence"),
        },
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entree: ConfigEntry,
    ajouter: AddEntitiesCallback,
) -> None:
    coordinateur: CoordinateurZendure = hass.data[DOMAIN][entree.entry_id]
    ajouter(
        BinaireShelly(coordinateur, d) if d.shelly
        else BinaireBatterie(coordinateur, d)
        for d in BINAIRES
    )


class _LectureBinaire:
    """Lecture commune. Placée après EntiteZendure dans les bases, afin que
    l'initialisation (entity_id imposé) reste celle du socle commun."""

    entity_description: DescriptionBinaire

    @property
    def is_on(self) -> bool | None:
        if self.coordinator.data is None:
            return None
        return self.entity_description.valeur(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        lire = self.entity_description.attributs
        if lire is None or self.coordinator.data is None:
            return None
        return lire(self.coordinator.data)


class BinaireBatterie(EntiteZendure, _LectureBinaire, BinarySensorEntity):
    """État issu de la batterie : disparaît si elle ne répond plus."""

    def __init__(self, coordinateur: CoordinateurZendure,
                 description: DescriptionBinaire) -> None:
        super().__init__(coordinateur, description.key, "binary_sensor")
        self.entity_description = description

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        try:
            return self.entity_description.present(self.coordinator.data)
        except (TypeError, ValueError, KeyError):
            return False


class BinaireShelly(EntiteShelly, _LectureBinaire, BinarySensorEntity):
    """État issu du Shelly : reste lisible batterie muette.

    « Liaison batterie » en particulier n'aurait aucun intérêt s'il devenait
    indisponible au moment précis où la liaison tombe.
    """

    def __init__(self, coordinateur: CoordinateurZendure,
                 description: DescriptionBinaire) -> None:
        super().__init__(coordinateur, description.key, "binary_sensor")
        self.entity_description = description
