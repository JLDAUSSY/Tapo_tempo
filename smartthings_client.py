"""
Client SmartThings REST API v1 pour piloter à distance les prises Tapo liées à SmartThings.
"""

import base64
import logging
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode
import httpx

logger = logging.getLogger("smartthings_client")

SMARTTHINGS_API_BASE = "https://api.smartthings.com/v1"
SMARTTHINGS_OAUTH_AUTH_URL = "https://api.smartthings.com/oauth/authorize"
SMARTTHINGS_OAUTH_TOKEN_URL = "https://api.smartthings.com/oauth/token"
SMARTTHINGS_OAUTH_SCOPES = "r:devices:* x:devices:*"


class SmartThingsError(Exception):
    """Erreur retournée par l'API SmartThings."""


class SmartThingsClient:
    """Client asynchrone léger pour SmartThings API v1."""

    def __init__(self):
        self._client: Optional[httpx.AsyncClient] = None

    async def _get_http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=15.0)
        return self._client

    async def close(self):
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    @staticmethod
    def _headers(token: str) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {token.strip()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    @staticmethod
    def build_oauth_authorize_url(client_id: str, redirect_uri: str, state: str) -> str:
        params = urlencode({
            "client_id": client_id.strip(),
            "scope": SMARTTHINGS_OAUTH_SCOPES,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "state": state,
        })
        return f"{SMARTTHINGS_OAUTH_AUTH_URL}?{params}"

    @staticmethod
    def _basic_auth_header(client_id: str, client_secret: str) -> str:
        raw = f"{client_id.strip()}:{client_secret.strip()}".encode("utf-8")
        return "Basic " + base64.b64encode(raw).decode("ascii")

    async def exchange_code(
        self, client_id: str, client_secret: str, redirect_uri: str, code: str
    ) -> Dict[str, Any]:
        http = await self._get_http()
        resp = await http.post(
            SMARTTHINGS_OAUTH_TOKEN_URL,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Authorization": self._basic_auth_header(client_id, client_secret),
            },
            data={
                "grant_type": "authorization_code",
                "client_id": client_id.strip(),
                "client_secret": client_secret.strip(),
                "redirect_uri": redirect_uri,
                "code": code,
            },
        )
        if resp.status_code != 200:
            raise SmartThingsError(f"Échec échange OAuth SmartThings ({resp.status_code}): {resp.text}")
        return resp.json()

    async def refresh_tokens(
        self, client_id: str, client_secret: str, refresh_token: str
    ) -> Dict[str, Any]:
        http = await self._get_http()
        resp = await http.post(
            SMARTTHINGS_OAUTH_TOKEN_URL,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Authorization": self._basic_auth_header(client_id, client_secret),
            },
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token.strip(),
                "client_id": client_id.strip(),
            },
        )
        if resp.status_code != 200:
            raise SmartThingsError(f"Échec renouvellement token SmartThings ({resp.status_code}): {resp.text}")
        return resp.json()

    async def get_devices(self, token: str) -> List[Dict[str, Any]]:
        if not token or not token.strip():
            raise SmartThingsError("Token SmartThings manquant.")

        http = await self._get_http()
        resp = await http.get(f"{SMARTTHINGS_API_BASE}/devices", headers=self._headers(token))
        if resp.status_code == 401:
            raise SmartThingsError("Token SmartThings invalide ou expiré (401).")
        if resp.status_code != 200:
            raise SmartThingsError(f"Erreur SmartThings HTTP {resp.status_code}: {resp.text}")

        items = resp.json().get("items", [])
        devices: List[Dict[str, Any]] = []
        for d in items:
            # Vérifie si l'appareil possède la capacité 'switch'
            has_switch = False
            for comp in d.get("components", []):
                for cap in comp.get("capabilities", []):
                    if cap.get("id") == "switch":
                        has_switch = True
                        break
            devices.append({
                "provider": "smartthings",
                "device_id": d.get("deviceId", ""),
                "alias": d.get("label") or d.get("name") or "Appareil SmartThings",
                "model": d.get("deviceManufacturerCode") or d.get("name") or "SmartThings",
                "device_type": "SMARTTHINGS.SWITCH",
                "app_server_url": SMARTTHINGS_API_BASE,
                "online": True,
                "is_plug": has_switch,
            })
        return devices

    async def get_plug_state(self, token: str, device_id: str) -> Optional[bool]:
        if not token or not token.strip():
            raise SmartThingsError("Token SmartThings manquant.")

        http = await self._get_http()
        resp = await http.get(
            f"{SMARTTHINGS_API_BASE}/devices/{device_id}/status",
            headers=self._headers(token),
        )
        if resp.status_code == 401:
            raise SmartThingsError("Token SmartThings invalide ou expiré (401).")
        if resp.status_code != 200:
            raise SmartThingsError(f"Erreur lecture SmartThings HTTP {resp.status_code}: {resp.text}")

        data = resp.json()
        main = data.get("components", {}).get("main", {})
        sw_val = main.get("switch", {}).get("switch", {}).get("value")
        if sw_val == "on":
            return True
        if sw_val == "off":
            return False
        return None

    async def set_plug_state(self, token: str, device_id: str, turn_on: bool) -> bool:
        if not token or not token.strip():
            raise SmartThingsError("Token SmartThings manquant.")

        http = await self._get_http()
        payload = {
            "commands": [
                {
                    "component": "main",
                    "capability": "switch",
                    "command": "on" if turn_on else "off",
                }
            ]
        }
        resp = await http.post(
            f"{SMARTTHINGS_API_BASE}/devices/{device_id}/commands",
            json=payload,
            headers=self._headers(token),
        )
        if resp.status_code == 401:
            raise SmartThingsError("Token SmartThings invalide ou expiré (401).")
        if resp.status_code not in (200, 201, 202):
            raise SmartThingsError(f"Échec commande SmartThings HTTP {resp.status_code}: {resp.text}")
        return True
