import base64
import json
import logging
import os
import re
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

    def get_role_department_ids(self, role_id: str, token: str) -> list[str]:
        encoded_role_id = quote(str(role_id or "").strip(), safe="")
        if not encoded_role_id:
            return []
        response = self.session.get(
            self._url(f"/system/role/deptTree/{encoded_role_id}"),
            headers=self._headers(token),
            timeout=self.timeout,
        )
        payload = self._decode_response(response)
        checked_keys = payload.get("checkedKeys") or []
        return [str(item).strip() for item in checked_keys if str(item).strip()]

    def logout(self, token: str) -> None:
        response = self.session.delete(
            self._url(self.logout_path),
            headers=self._headers(token),
            timeout=self.timeout,
        )
        self._decode_response(response)


def get_ruoyi_auth_client() -> RuoyiAuthClient:
    return RuoyiAuthClient.from_settings()


def _decode_jwt_claims(token: str) -> dict[str, Any]:
    parts = strip_bearer_prefix(token).split(".")
    if len(parts) != 3:
        return {}
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        decoded = base64.urlsafe_b64decode(payload.encode()).decode("utf-8")
        claims = json.loads(decoded)
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return claims if isinstance(claims, dict) else {}


def _parse_login_cache_role_scopes(raw_value: Any) -> tuple[str, list[dict[str, Any]]]:
    if isinstance(raw_value, bytes):
        raw_value = raw_value.decode("utf-8", errors="replace")
    if not isinstance(raw_value, str) or not raw_value.strip():
        return "", []

    normalized = raw_value.replace("Set[", "[")
    normalized = re.sub(r"(?<=[:\[,])(-?\d+)L(?=[,\]}])", r"\1", normalized)
    try:
        login_user = json.loads(normalized)
    except json.JSONDecodeError:
        logging.warning("Unable to parse RuoYi login cache while resolving role data scopes")
        return "", []

    sys_user = login_user.get("sysUser") if isinstance(login_user, dict) else None
    if not isinstance(sys_user, dict):
        return "", []
    user_id = str(sys_user.get("userId") or "").strip()
    scopes = []
    for role in sys_user.get("roles") or []:
        if not isinstance(role, dict):
            continue
        data_scope = str(role.get("dataScope") or "").strip()
        if data_scope not in {"1", "2", "3", "4", "5"}:
            continue
        scopes.append(
            {
                "roleId": str(role.get("roleId") or "").strip(),
                "roleKey": str(role.get("roleKey") or "").strip(),
                "dataScope": data_scope,
                "status": str(role.get("status") or "").strip(),
                "deptIds": [str(item).strip() for item in role.get("deptIds") or [] if str(item).strip()],
            }
        )
    return user_id, scopes


def _payload_roles_and_user_id(payload: Mapping[str, Any]) -> tuple[set[str], str]:
    data = payload.get("data") if isinstance(payload.get("data"), Mapping) else payload
    sys_user = data.get("sysUser") or data.get("user") or payload.get("user") or data
    roles = payload.get("roles") or data.get("roles") or []
    role_keys = {str(role).strip() for role in roles if str(role).strip()}
    user_id = str(sys_user.get("userId") or "").strip() if isinstance(sys_user, Mapping) else ""
    return role_keys, user_id


def enrich_ruoyi_role_data_scopes(
    payload: Mapping[str, Any],
    token: str,
    *,
    client: RuoyiAuthClient,
    cache_getter=None,
) -> Mapping[str, Any]:
    data = payload.get("data") if isinstance(payload.get("data"), Mapping) else payload
    if payload.get("roleDataScopes") or data.get("roleDataScopes"):
        return payload

    claims = _decode_jwt_claims(token)
    user_key = str(claims.get("user_key") or "").strip()
    if not user_key:
        return payload
    if cache_getter is None:
        from rag.utils.redis_conn import REDIS_CONN

        cache_getter = REDIS_CONN.get

    cache_user_id, scopes = _parse_login_cache_role_scopes(cache_getter(f"login_tokens:{user_key}"))
    role_keys, payload_user_id = _payload_roles_and_user_id(payload)
    if not scopes or (payload_user_id and cache_user_id != payload_user_id):
        return payload

    filtered_scopes = []
    for scope in scopes:
        if role_keys and scope["roleKey"] not in role_keys:
            continue
        if scope["dataScope"] == "2" and not scope["deptIds"]:
            try:
                scope["deptIds"] = client.get_role_department_ids(scope["roleId"], token)
            except RuoyiAuthError as exc:
                logging.warning("Unable to load custom departments for RuoYi role %s: %s", scope["roleId"], exc)
        filtered_scopes.append(scope)

    if not filtered_scopes:
        return payload
    enriched = dict(payload)
    enriched["roleDataScopes"] = filtered_scopes
    return enriched


def resolve_ruoyi_user_from_token(token: str, *, client: RuoyiAuthClient | None = None, sync_user_func=sync_ruoyi_user_info):
    auth_client = client or get_ruoyi_auth_client()
    user_payload = auth_client.get_current_user(token)
    user_payload = enrich_ruoyi_role_data_scopes(user_payload, token, client=auth_client)
    user = sync_user_func(user_payload)
    try:
        from api.apps.services.ruoyi_directory_service import list_department_tree

        list_department_tree(token)
    except Exception as exc:
        logging.warning("Unable to warm RuoYi department tree cache: %s", exc)
    return user, user_payload
