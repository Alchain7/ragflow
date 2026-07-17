import os
from typing import Any, Mapping
from urllib.parse import quote

import requests

from api.apps.services.ruoyi_user_sync_service import sync_ruoyi_user_info
from common import settings


SUCCESS_CODES = {0, 200}


class RuoyiAuthError(Exception):
    pass


def strip_bearer_prefix(token: str) -> str:
    token = str(token or "").strip()
    if token.lower().startswith("bearer "):
        return token.split(maxsplit=1)[1].strip()
    return token


def has_jwt_shape(token: str) -> bool:
    return strip_bearer_prefix(token).count(".") == 2


def get_ruoyi_auth_config() -> dict[str, Any]:
    configured = getattr(settings, "RUOYI_AUTH", None) or {}
    return {
        "base_url": os.getenv("RUOYI_AUTH_BASE_URL")
        or os.getenv("RUOYI_GATEWAY_BASE_URL")
        or configured.get("base_url")
        or "",
        "login_path": os.getenv("RUOYI_AUTH_LOGIN_PATH") or configured.get("login_path") or "/auth/login",
        "userinfo_path": os.getenv("RUOYI_AUTH_USERINFO_PATH") or configured.get("userinfo_path") or "/system/user/getInfo",
        "logout_path": os.getenv("RUOYI_AUTH_LOGOUT_PATH") or configured.get("logout_path") or "/auth/logout",
        "timeout": float(os.getenv("RUOYI_AUTH_TIMEOUT") or configured.get("timeout") or 5),
    }


def is_ruoyi_auth_enabled() -> bool:
    provider = os.getenv("AUTH_PROVIDER") or getattr(settings, "AUTH_PROVIDER", "") or ""
    return provider.strip().lower() == "ruoyi"


class RuoyiAuthClient:
    def __init__(
        self,
        *,
        base_url: str = "",
        login_path: str = "/auth/login",
        userinfo_path: str = "/system/user/getInfo",
        logout_path: str = "/auth/logout",
        timeout: float = 5,
        session=None,
    ):
        self.base_url = (base_url or "").rstrip("/")
        self.login_path = login_path or "/auth/login"
        self.userinfo_path = userinfo_path or "/system/user/getInfo"
        self.logout_path = logout_path or "/auth/logout"
        self.timeout = timeout
        self.session = session or requests

    @classmethod
    def from_settings(cls):
        return cls(**get_ruoyi_auth_config())

    def _url(self, path: str) -> str:
        if not self.base_url:
            raise RuoyiAuthError("RuoYi auth base_url is not configured")
        path = path if path.startswith("/") else f"/{path}"
        return f"{self.base_url}{path}"

    def _headers(self, token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {strip_bearer_prefix(token)}"}

    def _decode_response(self, response) -> Mapping[str, Any]:
        if response.status_code < 200 or response.status_code >= 300:
            raise RuoyiAuthError(f"RuoYi request failed with HTTP {response.status_code}: {response.text}")
        try:
            payload = response.json()
        except Exception as exc:
            raise RuoyiAuthError("RuoYi response is not valid JSON") from exc
        if not isinstance(payload, Mapping):
            raise RuoyiAuthError("RuoYi response must be a JSON object")
        code = payload.get("code")
        if code is not None and code not in SUCCESS_CODES:
            raise RuoyiAuthError(str(payload.get("msg") or payload.get("message") or "RuoYi authentication failed"))
        return payload

    def login(self, username: str, password: str) -> dict[str, Any]:
        response = self.session.post(
            self._url(self.login_path),
            json={"username": username, "password": password},
            timeout=self.timeout,
        )
        payload = self._decode_response(response)
        data = payload.get("data") if isinstance(payload.get("data"), Mapping) else payload
        token = data.get("access_token") or data.get("token")
        if not token:
            raise RuoyiAuthError("RuoYi login response does not contain access_token")
        return {**dict(data), "access_token": strip_bearer_prefix(token)}

    def get_current_user(self, token: str) -> Mapping[str, Any]:
        response = self.session.get(
            self._url(self.userinfo_path),
            headers=self._headers(token),
            timeout=self.timeout,
        )
        return self._decode_response(response)

    def get_system_config(self, config_key: str, token: str) -> Any:
        encoded_key = quote(str(config_key or "").strip(), safe="")
        if not encoded_key:
            raise RuoyiAuthError("RuoYi system config key cannot be empty")
        response = self.session.get(
            self._url(f"/system/config/configKey/{encoded_key}"),
            headers=self._headers(token),
            timeout=self.timeout,
        )
        payload = self._decode_response(response)
        if payload.get("data") is not None:
            return payload.get("data")
        return payload.get("msg")

    def logout(self, token: str) -> None:
        response = self.session.delete(
            self._url(self.logout_path),
            headers=self._headers(token),
            timeout=self.timeout,
        )
        self._decode_response(response)


def get_ruoyi_auth_client() -> RuoyiAuthClient:
    return RuoyiAuthClient.from_settings()


def resolve_ruoyi_user_from_token(token: str, *, client: RuoyiAuthClient | None = None, sync_user_func=sync_ruoyi_user_info):
    auth_client = client or get_ruoyi_auth_client()
    user_payload = auth_client.get_current_user(token)
    user = sync_user_func(user_payload)
    return user, user_payload
