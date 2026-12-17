"""Boutons d'action : script de régulation du Shelly, redémarrage de la batterie."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.button import (
    ButtonDeviceClass,
    ButtonEntity,
    ButtonEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import CoordinateurZendure
from .entity import EntiteShelly, EntiteZendure
from .shelly import ErreurShelly
from .zendure import ErreurZendure


@dataclass(frozen=True, kw_only=True)
class DescriptionBouton(ButtonEntityDescription):
    action: Callable[[CoordinateurZendure], Awaitable[None]]


BOUTONS: tuple[DescriptionBouton, ...] = (
    DescriptionBouton(
        key="relancer_script",
        name="Relancer le script",
        icon="mdi:restart",
        entity_category=EntityCategory.CONFIG,
        action=lambda c: c.async_relancer_script(),
    ),
    DescriptionBouton(
        # Le même dépôt vérifié que la mise à jour : utile si le code du
        # Shelly a été abîmé (collage tronqué dans l'éditeur web, par exemple).
        key="redeployer_script",
        name="Redéployer le script",
        icon="mdi:upload",
        entity_category=EntityCategory.CONFIG,
        action=lambda c: c.async_deployer_script(),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entree: ConfigEntry,
    ajouter: AddEntitiesCallback,
) -> None:
    coordinateur: CoordinateurZendure = hass.data[DOMAIN][entree.entry_id]
    ajouter([*(BoutonScript(coordinateur, d) for d in BOUTONS),
             BoutonRedemarrage(coordinateur)])


class BoutonScript(EntiteShelly, ButtonEntity):
    entity_description: DescriptionBouton

    def __init__(self, coordinateur: CoordinateurZendure,
                 description: DescriptionBouton) -> None:
        super().__init__(coordinateur, description.key, domaine="button")
        self.entity_description = description

    @property
    def available(self) -> bool:
        return (super().available and self.coordinator.id_script is not None
                and not self.coordinator.deploiement_en_cours)

    async def async_press(self) -> None:
        try:
            await self.entity_description.action(self.coordinator)
        except ErreurShelly as err:
            raise HomeAssistantError(f"{self.entity_description.name} : {err}") from err


CLE_REDEMARRAGE = "redemarrer_batterie"


class BoutonRedemarrage(EntiteZendure, ButtonEntity):
    """Redémarre la batterie (réécriture à l'identique de sa config MQTT HA).

    La batterie est injoignable une dizaine de secondes. Seul le module réseau
    (ESP32) redémarre : essai du 17/12/2026, après une sortie du PowerHub
    (RS485 débranché, slaveAddr remis à 0), la batterie n'exécutait toujours
    aucune consigne après ce redémarrage, et obéissait 10 s après un
    redémarrage depuis l'application Zendure. L'état d'esclave est gardé
    ailleurs que dans le module réseau.
    """

    _attr_name = "Redémarrer la batterie"
    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinateur: CoordinateurZendure) -> None:
        super().__init__(coordinateur, CLE_REDEMARRAGE, domaine="button")

    @property
    def available(self) -> bool:
        # Il faut la console de la batterie, et la partie MQTT HA de celle-ci.
        return (super().available
                and bool(self.coordinator.data.rpc("HA.Mqtt.GetStatus")))

    async def async_press(self) -> None:
        try:
            await self.coordinator.redemarrer_batterie()
        except ErreurZendure as err:
            raise HomeAssistantError(f"Redémarrage de la batterie : {err}") from err
