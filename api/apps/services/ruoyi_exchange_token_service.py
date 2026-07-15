import hashlib
import json
import os
import secrets
from dataclasses import dataclass
from typing import Any

from api.db.services.user_service import UserService
from common.constants import StatusEnum
from rag.utils.redis_conn import REDIS_CONN


EXCHANGE_TOKEN_PREFIX = "rfx_"
EXCHANGE_TOKEN_KEY_PREFIX = "ragflow:auth:exchange:"
DEFAULT_EXCHANGE_TOKEN_TTL_SECONDS = 300
MIN_EXCHANGE_TOKEN_TTL_SECONDS = 60
MAX_EXCHANGE_TOKEN_TTL_SECONDS = 1800


class ExchangeTokenError(Exception):
    error_code = "TOKEN_EXCHANGE_FAILED"


class ExchangeTokenExpiredError(ExchangeTokenError):
    error_code = "TOKEN_EXPIRED"


class ExchangeTokenUserDisabledError(ExchangeTokenError):
    error_code = "USER_DISABLED"


@dataclass(frozen=True)
class IssuedExchangeToken:
    access_token: str
    expires_in: int


def get_exchange_token_ttl_seconds() -> int:
    raw_value = os.getenv("RAGFLOW_EXCHANGE_TOKEN_TTL_SECONDS", str(DEFAULT_EXCHANGE_TOKEN_TTL_SECONDS))
    try:
        ttl = int(raw_value)
    except (TypeError, ValueError):
        ttl = DEFAULT_EXCHANGE_TOKEN_TTL_SECONDS
    return max(MIN_EXCHANGE_TOKEN_TTL_SECONDS, min(ttl, MAX_EXCHANGE_TOKEN_TTL_SECONDS))


def is_exchange_token(token: str) -> bool:
    return str(token or "").startswith(EXCHANGE_TOKEN_PREFIX)


def _token_key(token: str) -> str:
    digest = hashlib.sha256(str(token).encode("utf-8")).hexdigest()
    return f"{EXCHANGE_TOKEN_KEY_PREFIX}{digest}"


def issue_exchange_token(user: Any) -> IssuedExchangeToken:
    ttl = get_exchange_token_ttl_seconds()
    token = f"{EXCHANGE_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
    payload = json.dumps(
        {
            "user_id": str(user.id),
            "ruoyi_user_id": str(getattr(user, "ruoyi_user_id", "") or ""),
        },
        ensure_ascii=True,
        separators=(",", ":"),
    )
    if REDIS_CONN.set(_token_key(token), payload, ttl) is False:
        raise ExchangeTokenError("Unable to persist the exchange token")
    return IssuedExchangeToken(access_token=token, expires_in=ttl)


def resolve_exchange_token(token: str):
    if not is_exchange_token(token):
        return None

    raw_payload = REDIS_CONN.get(_token_key(token))
    if not raw_payload:
        raise ExchangeTokenExpiredError("The RAGFlow exchange token has expired")

    try:
        payload = json.loads(raw_payload)
        user_id = str(payload["user_id"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ExchangeTokenExpiredError("The RAGFlow exchange token is invalid") from exc

    found, user = UserService.get_by_id(user_id)
    if not found or user is None:
        raise ExchangeTokenUserDisabledError("The RAGFlow user no longer exists")
    if str(getattr(user, "status", StatusEnum.VALID.value)) != str(StatusEnum.VALID.value):
        raise ExchangeTokenUserDisabledError("The RAGFlow user is disabled")
    if str(getattr(user, "is_active", "1")) == "0":
        raise ExchangeTokenUserDisabledError("The RAGFlow user is disabled")
    return user


def revoke_exchange_token(token: str) -> bool:
    if not is_exchange_token(token):
        return False
    return REDIS_CONN.delete(_token_key(token))
