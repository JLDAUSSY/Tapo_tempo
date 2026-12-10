"""
Client TP-Link Cloud API pour piloter à distance les prises connectées Tapo / Kasa
sans nécessiter d'accès au réseau local.
"""

import json
import uuid
import base64
import logging
from typing import Any, Dict, List, Optional
import httpx

logger = logging.getLogger("tapo_cloud_client")

TPLINK_CLOUD_URLS = [
    "https://eu-wap.tplinkcloud.com",
    "https://wap.tplinkcloud.com",
]


class TapoCloudError(Exception):
    """Erreur retournée par l'API Cloud TP-Link."""


class TapoCloudClient:
    """Client asynchrone pour l'API Cloud TP-Link (Tapo & Kasa)."""

    def __init__(self):
        self.token: Optional[str] = None
        self.cloud_url: str = TPLINK_CLOUD_URLS[0]
        self.terminal_uuid: str = str(uuid.uuid4())
        self._client: Optional[httpx.AsyncClient] = None
        self._last_email: str = ""
        self._last_password: str = ""

    async def _get_http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=15.0)
        return self._client

    async def close(self):
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    @staticmethod
    def _decode_alias(raw_alias: str) -> str:
        if not raw_alias:
            return "Prise sans nom"
        try:
            decoded = base64.b64decode(raw_alias).decode("utf-8")
            if decoded.isprintable():
                return decoded
        except Exception:
            pass
        return raw_alias

    async def login(self, email: str, password: str) -> str:
        """Authentifie l'utilisateur sur le Cloud TP-Link et stocke le token."""
        if not email or not password:
            raise TapoCloudError("Identifiants Tapo manquants (email ou mot de passe).")

        http = await self._get_http()
        last_error = "Impossible de joindre le Cloud TP-Link."

        for base_url in TPLINK_CLOUD_URLS:
            for app_type in ("Tapo_Android", "Kasa_Android"):
                payload = {
                    "method": "login",
                    "params": {
                        "appType": app_type,
                        "cloudUserName": email.strip(),
                        "cloudPassword": password,
                        "terminalUUID": self.terminal_uuid,
                    },
                }
                try:
                    resp = await http.post(f"{base_url}/", json=payload)
                    data = resp.json()
                except Exception as e:
                    last_error = f"Erreur réseau ({base_url}): {e}"
                    continue

                err_code = data.get("error_code", -1)
                if err_code == 0 and data.get("result", {}).get("token"):
                    self.token = data["result"]["token"]
                    self.cloud_url = base_url
                    self._last_email = email
                    self._last_password = password
                    logger.info(f"Connexion Cloud TP-Link réussie ({app_type} @ {base_url}).")
                    return self.token

                msg = data.get("msg", f"error_code={err_code}")
                last_error = f"{msg} (code {err_code})"
                # Si mauvais mot de passe ou compte verrouillé, inutile de boucler sur d'autres appType
                if err_code in (-20601, -20602, -20600, -20661):
                    raise TapoCloudError(
                        f"Échec authentification Tapo : {last_error}. "
                        "Vérifiez vos identifiants (et désactivez la 2FA si activée)."
                    )

        raise TapoCloudError(f"Échec connexion Cloud TP-Link : {last_error}")

    async def _ensure_auth(self, email: str, password: str):
        if not self.token or email != self._last_email or password != self._last_password:
            await self.login(email, password)

    async def _post_cloud(
        self,
        url: str,
        payload: Dict[str, Any],
        email: str,
        password: str,
        retry_auth: bool = True,
    ) -> Dict[str, Any]:
        await self._ensure_auth(email, password)
        http = await self._get_http()
        full_url = f"{url.rstrip('/')}/?token={self.token}"
        resp = await http.post(full_url, json=payload)
        data = resp.json()
        err_code = data.get("error_code", 0)

        # Token expiré (-20651) : reconnexion automatique une fois
        if err_code == -20651 and retry_auth:
            logger.info("Token TP-Link expiré, reconnexion...")
            self.token = None
            await self.login(email, password)
            return await self._post_cloud(url, payload, email, password, retry_auth=False)

        if err_code != 0:
            raise TapoCloudError(f"Erreur Cloud TP-Link ({err_code}): {data.get('msg', '')}")
        return data.get("result", {})

    async def get_devices(self, email: str, password: str) -> List[Dict[str, Any]]:
        """Récupère la liste des appareils liés au compte Tapo/TP-Link."""
        result = await self._post_cloud(
            self.cloud_url,
            {"method": "getDeviceList"},
            email,
            password,
        )
        raw_list = result.get("deviceList", [])
        devices: List[Dict[str, Any]] = []
        for d in raw_list:
            dtype = d.get("deviceType", "")
            # On garde en priorité les prises (Tapo & Kasa), mais on liste aussi les autres appareils
            devices.append({
                "device_id": d.get("deviceId", ""),
                "alias": self._decode_alias(d.get("alias", "")),
                "model": d.get("deviceModel", ""),
                "device_type": dtype,
                "app_server_url": d.get("appServerUrl", self.cloud_url),
                "online": int(d.get("status", 0)) == 1,
                "is_plug": "PLUG" in dtype.upper() or "SMARTPLUG" in dtype.upper(),
            })
        return devices

    async def _passthrough(
        self,
        email: str,
        password: str,
        device_id: str,
        app_server_url: str,
        request_obj: Dict[str, Any],
    ) -> Dict[str, Any]:
        payload = {
            "method": "passthrough",
            "params": {
                "deviceId": device_id,
                "requestData": json.dumps(request_obj),
            },
        }
        result = await self._post_cloud(app_server_url or self.cloud_url, payload, email, password)
        resp_data = result.get("responseData", "{}")
        if isinstance(resp_data, str):
            try:
                return json.loads(resp_data)
            except Exception:
                return {"raw": resp_data}
        return resp_data if isinstance(resp_data, dict) else {}

    async def set_plug_state(
        self,
        email: str,
        password: str,
        device_id: str,
        app_server_url: str,
        device_type: str,
        turn_on: bool,
    ) -> bool:
        """Allume ou éteint la prise via passthrough Cloud."""
        if "KASA" in device_type.upper() or "IOT.SMARTPLUGSWITCH" in device_type.upper():
            req = {"system": {"set_relay_state": {"state": 1 if turn_on else 0}}}
        else:
            req = {"method": "set_device_info", "params": {"device_on": bool(turn_on)}}

        res = await self._passthrough(email, password, device_id, app_server_url, req)
        err = res.get("error_code")
        if err is not None and err != 0:
            raise TapoCloudError(f"Échec commande prise (error_code={err}): {res}")
        return True

    async def get_plug_state(
        self,
        email: str,
        password: str,
        device_id: str,
        app_server_url: str,
        device_type: str,
    ) -> Optional[bool]:
        """Lit l'état actuel (True=Allumée, False=Éteinte, None=Inconnu)."""
        if "KASA" in device_type.upper() or "IOT.SMARTPLUGSWITCH" in device_type.upper():
            req = {"system": {"get_sysinfo": {}}}
            res = await self._passthrough(email, password, device_id, app_server_url, req)
            relay = res.get("system", {}).get("get_sysinfo", {}).get("relay_state")
            return bool(relay) if relay is not None else None

        req = {"method": "get_device_info"}
        res = await self._passthrough(email, password, device_id, app_server_url, req)
        info = res.get("result", res)
        if "device_on" in info:
            return bool(info["device_on"])
        return None
