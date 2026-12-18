"""Diagnostics Home Assistant (Paramètres → Appareils → Télécharger les
diagnostics) : défaut du passeport batterie, prêt pour un ticket fabricant.

Rien n'est relu sur la batterie : tout vient du dernier relevé. Aucun
numéro de série, aucune adresse, aucun secret.
"""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .diagnostic import ticket_passeport
from .sensor import versions_modules


def diagnostics_depuis(donnees: Any, maintenant: float) -> dict[str, Any]:
    if donnees is None:
        return {"ticket_passeport": None}
    m = donnees.memoire
    return {
        "ticket_passeport": ticket_passeport(
            versions_modules(donnees),
            m.dernier_demarrage if m is not None else None,
            donnees.rpc("Device.GetPack").get("packData"),
            donnees.passeports_vides,
            maintenant,
        ),
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    coordinateur = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    donnees = coordinateur.data if coordinateur is not None else None
    return diagnostics_depuis(donnees, dt_util.now().timestamp())
