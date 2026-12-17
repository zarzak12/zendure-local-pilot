"""Intégration Zendure Local Pilot.

Pilotage 100 % local d'une batterie Zendure SolarFlow. La régulation
autoconsommation ne vit PAS ici : elle tourne dans le script du Shelly
Pro 3EM, et continue si Home Assistant s'arrête. Cette intégration sert au
réglage, à la supervision et au repli de sécurité.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .const import CONF_MIGRER, CONF_NB_PACKS, DEFAUT_NB_PACKS, DOMAIN
from .coordinator import CoordinateurZendure
from .migration import liberer_anciennes_entites, verifier_migration
from .services import enregistrer_services, retirer_services

_LOGGER = logging.getLogger(__name__)

PLATEFORMES: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Met en place une installation."""
    # La libération doit précéder la création des entités, sinon les
    # identifiants d'origine sont déjà pris et les nôtres prendraient un
    # suffixe « _2 ».
    # Une seule fois : à chaque démarrage, elle supprimerait sinon les entités
    # d'un package YAML encore chargé, qui les recréerait aussitôt.
    if entry.data.get(CONF_MIGRER, False):
        nb_packs = int(entry.options.get(CONF_NB_PACKS, entry.data.get(CONF_NB_PACKS, DEFAUT_NB_PACKS)))
        await liberer_anciennes_entites(hass, nb_packs)
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_MIGRER: False})

    coordinateur = CoordinateurZendure(hass, entry)
    await coordinateur.async_charger_memoire()
    await coordinateur.async_charger_script_embarque()
    await coordinateur.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinateur
    enregistrer_services(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATEFORMES)

    entry.async_on_unload(entry.add_update_listener(_recharger))

    # Après coup seulement : c'est la création des entités qui révèle si un
    # package YAML encore chargé nous a soufflé les identifiants.
    verifier_migration(hass, entry.entry_id)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Décharge une installation."""
    decharge = await hass.config_entries.async_unload_platforms(entry, PLATEFORMES)
    if decharge:
        coordinateur = hass.data[DOMAIN].pop(entry.entry_id, None)
        if coordinateur is not None:
            # Les cumuls ne sont sinon écrits qu'en différé : un rechargement
            # perdrait la dernière minute.
            await coordinateur.async_sauver_memoire()
        retirer_services(hass)
    return decharge


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ConfigEntry, appareil: dr.DeviceEntry
) -> bool:
    """Autorise la suppression d'un appareil depuis l'interface.

    Tout sauf la batterie en service : typiquement l'appareil « Zendure
    SolarFlow » vide créé par les versions antérieures à 1.5.1 quand Home
    Assistant démarrait sans réponse de la batterie.
    """
    coordinateur = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    sn = coordinateur.sn if coordinateur is not None else ""
    return not (sn and (DOMAIN, sn) in appareil.identifiers)


async def _recharger(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
