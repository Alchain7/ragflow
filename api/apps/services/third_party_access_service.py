import base64
import hashlib
import ipaddress
import logging
import re
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping

from cryptography.fernet import Fernet, InvalidToken
from peewee import fn
from werkzeug.security import check_password_hash, generate_password_hash

from api.apps.services.ruoyi_directory_service import RuoyiDirectoryClient
from api.apps.services.ruoyi_exchange_token_service import issue_exchange_token
from api.apps.services.ruoyi_user_sync_service import sync_ruoyi_user_info
from api.db.db_models import KnowledgebaseAcl, ThirdPartyApiApplication, ThirdPartyApiAuditLog
from api.db.services.third_party_api_service import (
    ThirdPartyApiApplicationService,
    ThirdPartyApiAuditLogService,
)
from api.db.services.user_service import UserService
from common import settings
from common.constants import StatusEnum
from common.misc_utils import get_uuid
from common.time_utils import current_timestamp, datetime_format
from rag.utils.redis_conn import REDIS_CONN


CLIENT_ID_PREFIX = "rfc_"
CLIENT_SECRET_PREFIX = "rfs_"
DEFAULT_RATE_LIMIT = 60
DEFAULT_CONCURRENCY_LIMIT = 5
MAX_RATE_LIMIT = 10000
MAX_CONCURRENCY_LIMIT = 100
EXTERNAL_AUTH_RATE_LIMIT = 20
THIRD_PARTY_ACCESS_TOKEN_TTL_SECONDS = 12 * 60 * 60


class ThirdPartyAccessError(Exception):
    def __init__(self, message: str, *, error_code: str, http_status: int, business_code: int):
        super().__init__(message)
        self.error_code = error_code
        self.http_status = http_status
        self.business_code = business_code


@dataclass(frozen=True)
class ThirdPartyRequestLease:
    application_id: str
    client_id: str
    bound_user_id: str
    client_ip: str
    method: str
    path: str
    request_id: str
    concurrency_key: str
    started_at: float


def is_platform_admin(user: Any) -> bool:
    return UserService.is_platform_admin(str(getattr(user, "id", "") or ""))


def require_platform_admin(user: Any) -> None:
    if not is_platform_admin(user):
        raise ThirdPartyAccessError(
            "Only administrators can manage third-party access",
            error_code="FORBIDDEN",
            http_status=403,
            business_code=40301,
        )


def _now_utc_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("有效期格式不正确") from exc
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    if parsed <= _now_utc_naive():
        raise ValueError("有效期必须晚于当前时间")
    return parsed


def _normalize_ip_whitelist(values: Any) -> list[str]:
    if values in (None, ""):
        return []
    if isinstance(values, str):
        values = re.split(r"[,\s]+", values)
    if not isinstance(values, (list, tuple, set)):
        raise ValueError("IP 白名单必须是 IP 或 CIDR 列表")

    result: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if not text:
            continue
        try:
            network = ipaddress.ip_network(text, strict=False)
        except ValueError as exc:
            raise ValueError(f"无效的 IP 或 CIDR：{text}") from exc
        normalized = str(network.network_address) if network.prefixlen == network.max_prefixlen else str(network)
        if normalized not in result:
            result.append(normalized)
    return result


def is_ip_allowed(client_ip: str, whitelist: list[str] | None) -> bool:
    if not whitelist:
        return True
    try:
        address = ipaddress.ip_address(str(client_ip or "").strip())
    except ValueError:
        return False
    return any(address in ipaddress.ip_network(item, strict=False) for item in whitelist)


def is_external_endpoint_allowed(method: str, path: str) -> bool:
    method = str(method or "").upper()
    normalized_path = "/" + str(path or "").strip("/")
    if method == "GET" and normalized_path == "/api/v1/external/datasets":
        return True
    if method == "GET" and re.fullmatch(r"/api/v1/datasets/[0-9a-fA-F]{32}", normalized_path):
        return True
    return method == "POST" and normalized_path == "/api/v1/datasets/search"


def serialize_external_dataset(dataset: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(dataset.get("id") or ""),
        "name": str(dataset.get("name") or ""),
        "description": str(dataset.get("description") or ""),
        "share_description": str(dataset.get("share_description") or ""),
        "document_count": int(dataset.get("document_count") or 0),
        "chunk_count": int(dataset.get("chunk_count") or 0),
        "created_at": dataset.get("create_date") or dataset.get("create_time"),
        "updated_at": dataset.get("update_date") or dataset.get("update_time"),
    }


def list_external_datasets(user_id: str, args: dict[str, Any]) -> dict[str, Any]:
    from api.apps.services import dataset_api_service

    success, result = dataset_api_service.list_datasets(str(user_id), args, None)
    if not success:
        raise ThirdPartyAccessError(
            str(result),
            error_code="INVALID_REQUEST",
            http_status=400,
            business_code=40001,
        )
    return {
        "items": [serialize_external_dataset(item) for item in result.get("data", [])],
        "page": int(args.get("page", 1)),
        "page_size": int(args.get("page_size", 30)),
        "total": int(result.get("total", 0)),
    }


def _positive_int(value: Any, default: int, maximum: int, label: str) -> int:
    try:
        result = int(value if value not in (None, "") else default)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}必须是整数") from exc
    if result < 1 or result > maximum:
        raise ValueError(f"{label}范围为 1-{maximum}")
    return result


def _generate_credentials() -> tuple[str, str]:
    return (
        f"{CLIENT_ID_PREFIX}{secrets.token_urlsafe(18)}",
        f"{CLIENT_SECRET_PREFIX}{secrets.token_urlsafe(36)}",
    )


def _secret_hash(secret: str) -> str:
    return generate_password_hash(secret, method="pbkdf2:sha256:600000")


def _secret_cipher() -> Fernet:
    secret_key = str(settings.get_secret_key() or "").encode("utf-8")
    if not secret_key:
        raise RuntimeError("RAGFlow secret key is unavailable")
    derived_key = base64.urlsafe_b64encode(hashlib.sha256(secret_key).digest())
    return Fernet(derived_key)


def _encrypt_client_secret(secret: str) -> str:
    return _secret_cipher().encrypt(secret.encode("utf-8")).decode("ascii")


def _decrypt_client_secret(encrypted_secret: str | None) -> str:
    if not encrypted_secret:
        return ""
    try:
        return _secret_cipher().decrypt(encrypted_secret.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError, ValueError) as exc:
        raise ThirdPartyAccessError(
            "The stored client secret cannot be decrypted; generate a new secret",
            error_code="SECRET_DECRYPTION_FAILED",
            http_status=500,
            business_code=50001,
        ) from exc


def _serialize_datetime(value: datetime | None) -> str:
    return value.isoformat(timespec="seconds") + "Z" if value else ""


def _knowledgebase_count(ruoyi_user_id: str) -> int:
    query = (
        KnowledgebaseAcl.select(fn.COUNT(fn.DISTINCT(KnowledgebaseAcl.kb_id)))
        .where(
            KnowledgebaseAcl.target_type == "user",
            KnowledgebaseAcl.target_id == ruoyi_user_id,
        )
    )
    return int(query.scalar() or 0)


def serialize_application(application: ThirdPartyApiApplication) -> dict[str, Any]:
    return {
        "id": application.id,
        "name": application.name,
        "organization": application.organization,
        "client_id": application.client_id,
        "secret_hint": application.secret_hint,
        "bound_user_id": application.bound_user_id,
        "bound_ruoyi_user_id": application.bound_ruoyi_user_id,
        "bound_user_name": application.bound_user_name,
        "expires_at": _serialize_datetime(application.expires_at),
        "ip_whitelist": list(application.ip_whitelist or []),
        "rate_limit_per_minute": application.rate_limit_per_minute,
        "concurrency_limit": application.concurrency_limit,
        "enabled": bool(application.enabled),
        "last_used_at": _serialize_datetime(application.last_used_at),
        "created_by": application.created_by,
        "updated_by": application.updated_by,
        "create_time": application.create_time,
        "update_time": application.update_time,
        "knowledgebase_count": _knowledgebase_count(application.bound_ruoyi_user_id),
    }


def list_applications(*, keyword: str = "", page: int = 1, page_size: int = 20) -> dict[str, Any]:
    page = max(int(page or 1), 1)
    page_size = max(1, min(int(page_size or 20), 100))
    query = ThirdPartyApiApplication.select()
    keyword = str(keyword or "").strip()
    if keyword:
        pattern = f"%{keyword}%"
        query = query.where(
            (ThirdPartyApiApplication.name ** pattern)
            | (ThirdPartyApiApplication.organization ** pattern)
            | (ThirdPartyApiApplication.client_id ** pattern)
            | (ThirdPartyApiApplication.bound_user_name ** pattern)
        )
    total = query.count()
    rows = query.order_by(ThirdPartyApiApplication.create_time.desc()).paginate(page, page_size)
    return {
        "items": [serialize_application(item) for item in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def get_application_secret(application_id: str) -> dict[str, Any]:
    application = ThirdPartyApiApplicationService.get_or_none(id=application_id)
    if not application:
        raise ThirdPartyAccessError(
            "Third-party application not found",
            error_code="NOT_FOUND",
            http_status=404,
            business_code=40401,
        )
    encrypted_secret = getattr(application, "client_secret_encrypted", None)
    secret = _decrypt_client_secret(encrypted_secret)
    return {
        "application_id": application.id,
        "client_id": application.client_id,
        "client_secret": secret,
        "recoverable": bool(secret),
    }


def list_binding_users(*, token: str, keyword: str = "", page: int = 1, page_size: int = 50) -> dict[str, Any]:
    return RuoyiDirectoryClient.from_settings().search_options(
        "user",
        token,
        keyword=keyword,
        page=page,
        page_size=min(max(int(page_size or 50), 1), 100),
        all_departments=False,
    )


def _resolve_bound_user(ruoyi_user_id: str, *, token: str):
    ruoyi_user_id = str(ruoyi_user_id or "").strip()
    if not ruoyi_user_id:
        raise ValueError("请选择绑定用户")
    users = list(UserService.query(ruoyi_user_id=ruoyi_user_id, status=StatusEnum.VALID.value))
    if users:
        return users[0]

    payload = RuoyiDirectoryClient.from_settings().get(f"/system/user/{ruoyi_user_id}", token)
    return sync_ruoyi_user_info(payload)


def _application_values(payload: Mapping[str, Any], *, token: str, include_user: bool) -> dict[str, Any]:
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("请输入应用名称")
    values: dict[str, Any] = {
        "name": name[:128],
        "organization": str(payload.get("organization") or "").strip()[:128],
        "expires_at": _parse_datetime(payload.get("expires_at")),
        "ip_whitelist": _normalize_ip_whitelist(payload.get("ip_whitelist")),
        "rate_limit_per_minute": _positive_int(
            payload.get("rate_limit_per_minute"), DEFAULT_RATE_LIMIT, MAX_RATE_LIMIT, "每分钟调用上限"
        ),
        "concurrency_limit": _positive_int(
            payload.get("concurrency_limit"), DEFAULT_CONCURRENCY_LIMIT, MAX_CONCURRENCY_LIMIT, "最大并发数"
        ),
        "enabled": bool(payload.get("enabled", True)),
    }
    if include_user:
        user = _resolve_bound_user(str(payload.get("bound_ruoyi_user_id") or ""), token=token)
        values.update(
            {
                "bound_user_id": str(user.id),
                "bound_ruoyi_user_id": str(user.ruoyi_user_id),
                "bound_user_name": str(user.name or user.nickname or user.id_card or user.ruoyi_user_id),
            }
        )
    return values


def create_application(payload: Mapping[str, Any], *, admin_user: Any, token: str) -> dict[str, Any]:
    values = _application_values(payload, token=token, include_user=True)
    client_id, client_secret = _generate_credentials()
    now = _now_utc_naive()
    application = ThirdPartyApiApplication.create(
        id=get_uuid(),
        client_id=client_id,
        client_secret_hash=_secret_hash(client_secret),
        client_secret_encrypted=_encrypt_client_secret(client_secret),
        secret_hint=client_secret[-6:],
        created_by=str(admin_user.id),
        updated_by=str(admin_user.id),
        create_time=current_timestamp(),
        create_date=datetime_format(now),
        update_time=current_timestamp(),
        update_date=datetime_format(now),
        **values,
    )
    return {**serialize_application(application), "client_secret": client_secret}


def update_application(application_id: str, payload: Mapping[str, Any], *, admin_user: Any, token: str) -> dict[str, Any]:
    application = ThirdPartyApiApplicationService.get_or_none(id=application_id)
    if not application:
        raise ThirdPartyAccessError(
            "Third-party application not found",
            error_code="NOT_FOUND",
            http_status=404,
            business_code=40401,
        )
    include_user = "bound_ruoyi_user_id" in payload and str(payload.get("bound_ruoyi_user_id")) != application.bound_ruoyi_user_id
    values = _application_values(
        {**application.to_dict(), **dict(payload)},
        token=token,
        include_user=include_user,
    )
    values["updated_by"] = str(admin_user.id)
    ThirdPartyApiApplicationService.update_by_id(application_id, values)
    return serialize_application(ThirdPartyApiApplicationService.get(id=application_id))


def reset_application_secret(application_id: str, *, admin_user: Any) -> dict[str, Any]:
    application = ThirdPartyApiApplicationService.get_or_none(id=application_id)
    if not application:
        raise ThirdPartyAccessError(
            "Third-party application not found",
            error_code="NOT_FOUND",
            http_status=404,
            business_code=40401,
        )
    secret = f"{CLIENT_SECRET_PREFIX}{secrets.token_urlsafe(36)}"
    ThirdPartyApiApplicationService.update_by_id(
        application_id,
        {
            "client_secret_hash": _secret_hash(secret),
            "client_secret_encrypted": _encrypt_client_secret(secret),
            "secret_hint": secret[-6:],
            "updated_by": str(admin_user.id),
        },
    )
    return {**serialize_application(ThirdPartyApiApplicationService.get(id=application_id)), "client_secret": secret}


def delete_application(application_id: str) -> bool:
    application = ThirdPartyApiApplicationService.get_or_none(id=application_id)
    if not application:
        return False
    return bool(ThirdPartyApiApplicationService.delete_by_id(application_id))


def _serialize_audit(row: ThirdPartyApiAuditLog) -> dict[str, Any]:
    return {
        "id": row.id,
        "application_id": row.application_id,
        "client_id": row.client_id,
        "request_id": row.request_id or "",
        "client_ip": row.client_ip,
        "method": row.method,
        "path": row.path,
        "status_code": row.status_code,
        "success": bool(row.success),
        "duration_ms": row.duration_ms,
        "error_message": row.error_message or "",
        "create_time": row.create_time,
    }


def list_audit_logs(*, application_id: str = "", page: int = 1, page_size: int = 20) -> dict[str, Any]:
    page = max(int(page or 1), 1)
    page_size = max(1, min(int(page_size or 20), 100))
    query = ThirdPartyApiAuditLog.select()
    if application_id:
        query = query.where(ThirdPartyApiAuditLog.application_id == application_id)
    total = query.count()
    rows = query.order_by(ThirdPartyApiAuditLog.create_time.desc()).paginate(page, page_size)
    return {"items": [_serialize_audit(row) for row in rows], "total": total, "page": page, "page_size": page_size}


def _record_audit(
    application: ThirdPartyApiApplication,
    *,
    client_ip: str,
    method: str,
    path: str,
    request_id: str = "",
    status_code: int = 200,
    duration_ms: int = 0,
    error_message: str = "",
) -> None:
    try:
        ThirdPartyApiAuditLogService.insert(
            application_id=application.id,
            client_id=application.client_id,
            bound_user_id=application.bound_user_id,
            request_id=str(request_id or "")[:128],
            client_ip=str(client_ip or "")[:64],
            method=str(method or "")[:16],
            path=str(path or "")[:512],
            status_code=int(status_code or 0),
            success=200 <= int(status_code or 0) < 400 and not error_message,
            duration_ms=max(0, int(duration_ms or 0)),
            error_message=str(error_message or "")[:2000],
        )
    except Exception:
        logging.exception("Failed to persist third-party API audit log")


def _ensure_application_available(application: ThirdPartyApiApplication, client_ip: str) -> None:
    if not application.enabled:
        raise ThirdPartyAccessError(
            "The third-party application is disabled",
            error_code="APPLICATION_DISABLED",
            http_status=401,
            business_code=40103,
        )
    if application.expires_at and application.expires_at <= _now_utc_naive():
        raise ThirdPartyAccessError(
            "The third-party application has expired",
            error_code="APPLICATION_EXPIRED",
            http_status=401,
            business_code=40102,
        )
    if not is_ip_allowed(client_ip, application.ip_whitelist):
        raise ThirdPartyAccessError(
            "The client IP is not allowed",
            error_code="IP_NOT_ALLOWED",
            http_status=403,
            business_code=40301,
        )


def _increment_with_expiry(key: str, ttl: int) -> int:
    value = int(REDIS_CONN.incrby(key, 1))
    if value == 1:
        REDIS_CONN.REDIS.expire(key, ttl)
    return value


def _check_auth_rate_limit(client_id: str, client_ip: str) -> None:
    minute = int(time.time() // 60)
    key = f"ragflow:third-party:auth:{client_id}:{client_ip}:{minute}"
    if _increment_with_expiry(key, 120) > EXTERNAL_AUTH_RATE_LIMIT:
        raise ThirdPartyAccessError(
            "Too many token requests",
            error_code="RATE_LIMITED",
            http_status=429,
            business_code=42901,
        )


def authenticate_external_client(client_id: str, client_secret: str, *, client_ip: str, request_id: str = "") -> dict[str, Any]:
    client_id = str(client_id or "").strip()
    _check_auth_rate_limit(client_id or "unknown", client_ip)
    application = ThirdPartyApiApplicationService.get_or_none(client_id=client_id)
    if not application or not client_secret or not check_password_hash(application.client_secret_hash, str(client_secret)):
        raise ThirdPartyAccessError(
            "Invalid client credentials",
            error_code="INVALID_CLIENT",
            http_status=401,
            business_code=40101,
        )
    started_at = time.perf_counter()
    try:
        _ensure_application_available(application, client_ip)
        found, user = UserService.get_by_id(application.bound_user_id)
        if not found or not user or str(getattr(user, "is_active", "1")) == "0":
            raise ThirdPartyAccessError(
                "The bound user is unavailable",
                error_code="USER_DISABLED",
                http_status=401,
                business_code=40103,
            )
        issued = issue_exchange_token(
            user,
            metadata={"third_party_application_id": application.id},
            ttl_seconds=THIRD_PARTY_ACCESS_TOKEN_TTL_SECONDS,
        )
        ThirdPartyApiApplicationService.update_by_id(application.id, {"last_used_at": _now_utc_naive()})
        _record_audit(
            application,
            client_ip=client_ip,
            method="POST",
            path="/api/v1/external/auth/token",
            request_id=request_id,
            duration_ms=int((time.perf_counter() - started_at) * 1000),
        )
        return {"access_token": issued.access_token, "token_type": "Bearer", "expires_in": issued.expires_in}
    except ThirdPartyAccessError as exc:
        _record_audit(
            application,
            client_ip=client_ip,
            method="POST",
            path="/api/v1/external/auth/token",
            request_id=request_id,
            status_code=exc.http_status,
            duration_ms=int((time.perf_counter() - started_at) * 1000),
            error_message=str(exc),
        )
        raise


def begin_external_request(
    application_id: str,
    *,
    method: str,
    path: str,
    client_ip: str,
    request_id: str = "",
) -> ThirdPartyRequestLease:
    application = ThirdPartyApiApplicationService.get_or_none(id=application_id)
    if not application:
        raise ThirdPartyAccessError(
            "The third-party application no longer exists",
            error_code="APPLICATION_DISABLED",
            http_status=401,
            business_code=40103,
        )
    _ensure_application_available(application, client_ip)
    if not is_external_endpoint_allowed(method, path):
        raise ThirdPartyAccessError(
            "This token can only access knowledgebase list, detail and search APIs",
            error_code="ENDPOINT_NOT_ALLOWED",
            http_status=403,
            business_code=40301,
        )

    minute = int(time.time() // 60)
    rate_key = f"ragflow:third-party:rate:{application.id}:{minute}"
    if _increment_with_expiry(rate_key, 120) > application.rate_limit_per_minute:
        raise ThirdPartyAccessError(
            "The per-minute request limit has been exceeded",
            error_code="RATE_LIMITED",
            http_status=429,
            business_code=42901,
        )

    concurrency_key = f"ragflow:third-party:concurrency:{application.id}"
    concurrency = _increment_with_expiry(concurrency_key, 600)
    if concurrency > application.concurrency_limit:
        REDIS_CONN.decrby(concurrency_key, 1)
        raise ThirdPartyAccessError(
            "The concurrent request limit has been exceeded",
            error_code="CONCURRENCY_LIMITED",
            http_status=429,
            business_code=42901,
        )
    return ThirdPartyRequestLease(
        application_id=application.id,
        client_id=application.client_id,
        bound_user_id=application.bound_user_id,
        client_ip=client_ip,
        method=str(method or "").upper(),
        path=path,
        request_id=request_id,
        concurrency_key=concurrency_key,
        started_at=time.perf_counter(),
    )


def complete_external_request(
    lease: ThirdPartyRequestLease,
    *,
    status_code: int,
    error_message: str = "",
) -> None:
    try:
        REDIS_CONN.decrby(lease.concurrency_key, 1)
    except Exception:
        logging.exception("Failed to release third-party concurrency lease")
    application = ThirdPartyApiApplicationService.get_or_none(id=lease.application_id)
    if application:
        _record_audit(
            application,
            client_ip=lease.client_ip,
            method=lease.method,
            path=lease.path,
            request_id=lease.request_id,
            status_code=status_code,
            duration_ms=int((time.perf_counter() - lease.started_at) * 1000),
            error_message=error_message,
        )


def record_rejected_external_request(
    application_id: str,
    *,
    method: str,
    path: str,
    client_ip: str,
    request_id: str,
    error: ThirdPartyAccessError,
) -> None:
    application = ThirdPartyApiApplicationService.get_or_none(id=application_id)
    if application:
        _record_audit(
            application,
            client_ip=client_ip,
            method=method,
            path=path,
            request_id=request_id,
            status_code=error.http_status,
            error_message=str(error),
        )
