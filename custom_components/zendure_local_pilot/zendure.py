"""Client de l'API locale zenSDK de la batterie Zendure."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import aiohttp

from .const import DELAI_HTTP, DELAI_RPC

_LOGGER = logging.getLogger(__name__)

# L'appareil rejette les corps de requête trop gros. L'implémentation de
# référence annonce 512 octets ; on garde une marge et on refuse plus tôt,
# pour échouer franchement plutôt que de laisser passer une écriture tronquée
# qui serait silencieusement ignorée par la batterie.
TAILLE_MAX_ECRITURE = 480


class ErreurZendure(Exception):
    """La batterie est injoignable ou répond quelque chose d'inattendu."""


class ErreurRpc(ErreurZendure):
    """La console locale a répondu, mais par un refus."""

    def __init__(self, methode: str, code: int | None, message: str) -> None:
        super().__init__(f"{methode} : {message}")
        self.methode = methode
        self.code = code


class MethodeInconnue(ErreurRpc):
    """Méthode absente de ce firmware (« Unknown method »)."""


class VerrouModbus(ErreurRpc):
    """Écriture refusée (HTTP 403) : un maître Modbus tient la batterie.

    C'est le cas d'un PowerHub raccordé en RS485 : il prend le contrôle
    exclusif de la batterie, qui refuse alors toute commande venue d'ailleurs.
    """


# Clés masquées dans tout ce qui vient de la console : HA.Mqtt.GetConfig et
# Wifi.GetConfig renvoient par exemple leur mot de passe en clair.
_SECRETS = re.compile(r"password|passwd|secret|token|psk", re.IGNORECASE)


def masquer_secrets(valeur: Any) -> Any:
    if isinstance(valeur, dict):
        return {k: ("***" if _SECRETS.search(str(k)) and v not in (None, "") else masquer_secrets(v))
                for k, v in valeur.items()}
    if isinstance(valeur, list):
        return [masquer_secrets(v) for v in valeur]
    return valeur


# Méthodes de la console locale (firmware du module réseau 3.x), toutes en
# POST /rpc. Lecture seule : aucune ne modifie la batterie.
RPC_LECTURE = (
    "Device.GetStatus", "Device.GetInfo", "Device.GetVer", "Device.GetPack",
    "Device.GetError", "Sys.GetStatus", "Sys.GetMemory", "Sys.GetZenconfig",
    "HEMS.GetLcnStatus", "HEMS.GetLcnTopology", "HEMS.GetConfig",
    "HEMS.GetPriceTimeList", "Energy.GetLedger", "Energy.ExportJson",
    "OTA.GetStatus", "Wifi.GetConfig", "MQTT.GetConfig", "HA.Mqtt.GetStatus",
    "HA.Mqtt.GetConfig",
)


class ClientZendure:
    """Lit et écrit les propriétés de la batterie en HTTP local."""

    def __init__(self, session: aiohttp.ClientSession, hote: str) -> None:
        self._session = session
        self._hote = hote

    @property
    def hote(self) -> str:
        return self._hote

    @hote.setter
    def hote(self, valeur: str) -> None:
        self._hote = valeur

    async def rapport(self) -> dict[str, Any]:
        """Retourne le rapport complet : sn, product, properties, packData."""
        if not self._hote:
            raise ErreurZendure("adresse de la batterie inconnue")
        url = f"http://{self._hote}/properties/report"
        try:
            async with self._session.get(
                url, timeout=aiohttp.ClientTimeout(total=DELAI_HTTP)
            ) as rep:
                rep.raise_for_status()
                # La batterie n'annonce pas toujours application/json :
                # on force l'interprétation plutôt que de la croire sur parole.
                donnees = json.loads(await rep.text())
        except asyncio.TimeoutError as err:
            raise ErreurZendure(f"{self._hote} n'a pas répondu à temps") from err
        except (aiohttp.ClientError, json.JSONDecodeError) as err:
            raise ErreurZendure(f"lecture de {self._hote} impossible : {err}") from err

        if not isinstance(donnees, dict) or "properties" not in donnees:
            raise ErreurZendure("réponse inattendue : pas de bloc « properties »")
        return donnees

    async def ecrire(self, sn: str, proprietes: dict[str, Any]) -> None:
        """Écrit des propriétés. Le numéro de série est exigé par l'API."""
        if not self._hote:
            raise ErreurZendure("adresse de la batterie inconnue")
        if not sn:
            raise ErreurZendure("numéro de série inconnu, écriture refusée")

        corps = json.dumps({"sn": sn, "properties": proprietes},
                           separators=(",", ":"))
        if len(corps.encode()) > TAILLE_MAX_ECRITURE:
            raise ErreurZendure(
                f"écriture de {len(corps.encode())} octets : au-delà de ce que "
                f"l'appareil accepte ({TAILLE_MAX_ECRITURE}), découpe la demande"
            )

        url = f"http://{self._hote}/properties/write"
        try:
            async with self._session.post(
                url,
                data=corps,
                headers={"Content-Type": "application/json"},
                timeout=aiohttp.ClientTimeout(total=DELAI_HTTP),
            ) as rep:
                rep.raise_for_status()
        except asyncio.TimeoutError as err:
            raise ErreurZendure("la batterie n'a pas accusé réception") from err
        except aiohttp.ClientError as err:
            raise ErreurZendure(f"écriture refusée : {err}") from err
        _LOGGER.debug("écrit sur %s : %s", self._hote, proprietes)

    async def rpc(self, methode: str, params: dict[str, Any] | None = None,
                  delai: float = DELAI_RPC) -> dict[str, Any]:
        """Appelle une méthode de la console locale (POST /rpc).

        Le numéro de série n'est pas exigé. Le serveur web de la batterie n'a
        que deux connexions simultanées : ne pas l'interroger en rafale.
        """
        if not self._hote:
            raise ErreurZendure("adresse de la batterie inconnue")
        demande: dict[str, Any] = {"method": methode}
        if params is not None:
            demande["params"] = params
        corps = json.dumps(demande, separators=(",", ":"))
        if len(corps.encode()) > TAILLE_MAX_ECRITURE:
            raise ErreurZendure(
                f"{methode} : {len(corps.encode())} octets, au-delà de ce que "
                f"l'appareil accepte ({TAILLE_MAX_ECRITURE})")
        try:
            async with self._session.post(
                f"http://{self._hote}/rpc",
                data=corps,
                headers={"Content-Type": "application/json"},
                timeout=aiohttp.ClientTimeout(total=delai),
            ) as rep:
                statut = rep.status
                texte = await rep.text()
        except asyncio.TimeoutError as err:
            raise ErreurZendure(f"{methode} : pas de réponse à temps") from err
        except aiohttp.ClientError as err:
            raise ErreurZendure(f"{methode} : {err}") from err
        return interpreter_reponse_rpc(methode, statut, texte)


def interpreter_reponse_rpc(methode: str, statut: int, texte: str) -> dict[str, Any]:
    """Traduit la réponse HTTP de la console en données ou en exception.

    Formes constatées : 200 avec un objet JSON (« code »: 200) ; 400 avec
    {"error": "Unknown method", "code": 404} pour une méthode absente ; 403
    sans message quand un maître Modbus (PowerHub en RS485) tient la batterie.
    """
    try:
        donnees = json.loads(texte) if texte else {}
    except json.JSONDecodeError:
        donnees = {}
    if not isinstance(donnees, dict):
        donnees = {}
    # « error » signale un refus ; « message » seul accompagne aussi des
    # réponses acceptées (HEMS.SetLocal : « mode switch requested (not
    # master, this device only) »). La console officielle ne juge que le
    # statut HTTP.
    message = str(donnees.get("error") or (donnees.get("message") if statut >= 400 else "") or "")
    if statut == 403:
        raise VerrouModbus(methode, 403,
                           "refusé : la batterie est pilotée par un maître Modbus "
                           "(PowerHub en RS485)")
    # 404 nu : firmware sans console du tout (pas de route /rpc).
    if (statut == 404 or "unknown method" in message.lower()
            or "method is invalid" in message.lower()):
        raise MethodeInconnue(methode, donnees.get("code"), "méthode inconnue de ce firmware")
    if statut >= 400 or message:
        raise ErreurRpc(methode, statut, message or f"HTTP {statut}")
    if not donnees:
        raise ErreurRpc(methode, statut, "réponse vide ou illisible")
    return donnees
