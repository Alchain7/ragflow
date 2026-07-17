import os
from dataclasses import asdict, dataclass
from typing import Any, Callable, TypeVar

from api.apps.services.ruoyi_auth_service import RuoyiAuthError, get_ruoyi_auth_client
from api.db.services.document_service import DocumentService
from api.db.services.user_service import UserService
from rag.utils.redis_conn import RedisDistributedLock


COMMON_KB_STORAGE_QUOTA_CONFIG_KEY = "ragflow.common.kb.storage.limit.bytes"
KNOWLEDGE_STORAGE_QUOTA_ENABLED_ENV = "KNOWLEDGE_STORAGE_QUOTA_ENABLED"
EXEMPT_ROLES = {"admin", "editor"}
T = TypeVar("T")


@dataclass(frozen=True)
class KnowledgeStorageQuotaStatus:
    owner_id: str
    limited: bool
    used_bytes: int
    limit_bytes: int | None
    remaining_bytes: int | None
    roles: list[str]
    config_key: str = COMMON_KB_STORAGE_QUOTA_CONFIG_KEY

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class KnowledgeStorageQuotaError(RuntimeError):
    pass


class KnowledgeStorageQuotaConfigError(KnowledgeStorageQuotaError):
    pass


class KnowledgeStorageQuotaBusyError(KnowledgeStorageQuotaError):
    pass


class KnowledgeStorageQuotaExceededError(KnowledgeStorageQuotaError):
    def __init__(self, status: KnowledgeStorageQuotaStatus, incoming_bytes: int):
        self.status = status
        self.incoming_bytes = incoming_bytes
        super().__init__(
            "普通用户自建知识库总空间不足："
            f"已使用 {_format_bytes(status.used_bytes)}，"
            f"本次上传 {_format_bytes(incoming_bytes)}，"
            f"上限 {_format_bytes(status.limit_bytes or 0)}。请删除部分文件后重试。"
        )


def _format_bytes(size: int) -> str:
    value = max(0, int(size or 0))
    if value < 1024:
        return f"{value} B"
    if value < 1024**2:
        return f"{value / 1024:.2f} KiB"
    if value < 1024**3:
        return f"{value / 1024**2:.2f} MiB"
    return f"{value / 1024**3:.2f} GiB"


class KnowledgeStorageQuotaService:
    lock_factory = RedisDistributedLock
    auth_client_factory = staticmethod(get_ruoyi_auth_client)
    user_service = UserService
    document_service = DocumentService

    @staticmethod
    def is_enabled() -> bool:
        return os.getenv(KNOWLEDGE_STORAGE_QUOTA_ENABLED_ENV, "false").strip().lower() in {
            "1",
            "true",
            "yes",
            "y",
        }

    @classmethod
    def get_status(cls, owner_id: str, ruoyi_token: str) -> KnowledgeStorageQuotaStatus:
        if not cls.is_enabled():
            return KnowledgeStorageQuotaStatus(
                owner_id=owner_id,
                limited=False,
                used_bytes=0,
                limit_bytes=None,
                remaining_bytes=None,
                roles=[],
            )

        user = cls._get_owner(owner_id)
        roles = cls._normalized_roles(user)
        used_bytes = cls.document_service.get_total_size_by_owner_id(owner_id)
        if cls._is_exempt(user, roles):
            return KnowledgeStorageQuotaStatus(
                owner_id=owner_id,
                limited=False,
                used_bytes=used_bytes,
                limit_bytes=None,
                remaining_bytes=None,
                roles=roles,
            )

        limit_bytes = cls._get_limit_bytes(ruoyi_token)
        return cls._build_limited_status(owner_id, roles, used_bytes, limit_bytes)

    @classmethod
    def run_with_quota(
        cls,
        owner_id: str,
        incoming_bytes: int,
        ruoyi_token: str,
        operation: Callable[[], T],
    ) -> T:
        if not cls.is_enabled():
            return operation()

        incoming_bytes = max(0, int(incoming_bytes or 0))
        user = cls._get_owner(owner_id)
        roles = cls._normalized_roles(user)
        if cls._is_exempt(user, roles) or incoming_bytes == 0:
            return operation()

        limit_bytes = cls._get_limit_bytes(ruoyi_token)
        lock = cls.lock_factory(
            f"knowledge_storage_quota:{owner_id}",
            timeout=900,
            blocking_timeout=10,
        )
        acquired = lock.acquire()
        if not acquired:
            raise KnowledgeStorageQuotaBusyError("知识库正在处理其他上传任务，请稍后重试。")

        try:
            used_bytes = cls.document_service.get_total_size_by_owner_id(owner_id)
            status = cls._build_limited_status(owner_id, roles, used_bytes, limit_bytes)
            if used_bytes + incoming_bytes > limit_bytes:
                raise KnowledgeStorageQuotaExceededError(status, incoming_bytes)
            return operation()
        finally:
            lock.release()

    @classmethod
    def _get_owner(cls, owner_id: str):
        found, user = cls.user_service.get_by_id(owner_id)
        if not found:
            raise KnowledgeStorageQuotaConfigError("知识库创建人不存在，无法校验存储空间。")
        return user

    @staticmethod
    def _normalized_roles(user) -> list[str]:
        raw_roles = getattr(user, "ruoyi_roles", None) or []
        if isinstance(raw_roles, str):
            raw_roles = [raw_roles]
        return sorted({str(role).strip().lower() for role in raw_roles if str(role).strip()})

    @staticmethod
    def _is_exempt(user, roles: list[str]) -> bool:
        return bool(getattr(user, "is_superuser", False)) or bool(EXEMPT_ROLES.intersection(roles))

    @classmethod
    def _get_limit_bytes(cls, ruoyi_token: str) -> int:
        if not str(ruoyi_token or "").strip():
            raise KnowledgeStorageQuotaConfigError("无法获取当前登录凭证，不能校验知识库存储空间。")
        try:
            raw_value = cls.auth_client_factory().get_system_config(COMMON_KB_STORAGE_QUOTA_CONFIG_KEY, ruoyi_token)
            limit_bytes = int(str(raw_value).strip())
        except (RuoyiAuthError, TypeError, ValueError) as exc:
            raise KnowledgeStorageQuotaConfigError(
                f"无法读取知识库空间配置 {COMMON_KB_STORAGE_QUOTA_CONFIG_KEY}，请联系管理员。"
            ) from exc
        if limit_bytes <= 0:
            raise KnowledgeStorageQuotaConfigError(
                f"知识库空间配置 {COMMON_KB_STORAGE_QUOTA_CONFIG_KEY} 必须大于 0。"
            )
        return limit_bytes

    @staticmethod
    def _build_limited_status(
        owner_id: str,
        roles: list[str],
        used_bytes: int,
        limit_bytes: int,
    ) -> KnowledgeStorageQuotaStatus:
        return KnowledgeStorageQuotaStatus(
            owner_id=owner_id,
            limited=True,
            used_bytes=used_bytes,
            limit_bytes=limit_bytes,
            remaining_bytes=max(0, limit_bytes - used_bytes),
            roles=roles,
        )
