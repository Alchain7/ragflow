from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Callable, Mapping, TypeVar

from api.apps.services.ruoyi_directory_service import list_department_ids
from api.db.db_models import DB, DepartmentStorageQuota
from api.db.services.document_service import DocumentService
from common.misc_utils import get_uuid
from common.time_utils import current_timestamp, datetime_format
from rag.utils.redis_conn import RedisDistributedLock


DEFAULT_DEPARTMENT_STORAGE_LIMIT_BYTES = 10 * 1024 * 1024 * 1024
STORAGE_QUOTA_MANAGE_PERMISSION = "ragflow:knowledge:storage"
T = TypeVar("T")


@dataclass(frozen=True)
class KnowledgeStorageQuotaStatus:
    department_id: str
    configured: bool
    allowed: bool
    used_bytes: int
    limit_bytes: int | None
    remaining_bytes: int | None
    quota_id: str | None = None
    root_department_id: str | None = None
    root_department_name: str | None = None
    department_ids: list[str] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class KnowledgeStorageQuotaError(RuntimeError):
    pass


class KnowledgeStorageQuotaConfigError(KnowledgeStorageQuotaError):
    pass


class KnowledgeStorageQuotaConflictError(KnowledgeStorageQuotaConfigError):
    def __init__(self, conflicts: list[dict[str, Any]]):
        self.conflicts = conflicts
        names = "、".join(
            str(item.get("root_department_name") or item.get("root_department_id") or "")
            for item in conflicts
        )
        super().__init__(f"所选部门已属于其他独立配额：{names}。如需调整，请明确执行合并。")


class KnowledgeStorageQuotaBusyError(KnowledgeStorageQuotaError):
    pass


class KnowledgeStorageQuotaUnconfiguredError(KnowledgeStorageQuotaError):
    def __init__(self, department_id: str):
        self.department_id = department_id
        super().__init__("当前知识库所属部门尚未配置存储空间，不能上传文件。请联系管理员配置后重试。")


class KnowledgeStorageQuotaExceededError(KnowledgeStorageQuotaError):
    def __init__(self, status: KnowledgeStorageQuotaStatus, incoming_bytes: int):
        self.status = status
        self.incoming_bytes = incoming_bytes
        super().__init__(
            "部门共享知识库存储空间不足："
            f"已使用 {_format_bytes(status.used_bytes)}，"
            f"本次上传 {_format_bytes(incoming_bytes)}，"
            f"上限 {_format_bytes(status.limit_bytes or 0)}。请释放空间或调整部门额度后重试。"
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


def _normalized_ids(values) -> list[str]:
    return list(
        dict.fromkeys(
            str(value).strip()
            for value in (values or [])
            if str(value).strip()
        )
    )


class KnowledgeStorageQuotaService:
    lock_factory = RedisDistributedLock
    document_service = DocumentService
    quota_model = DepartmentStorageQuota

    @staticmethod
    def has_manage_permission(user) -> bool:
        permissions = {
            str(permission).strip()
            for permission in (getattr(user, "ruoyi_permissions", None) or [])
            if str(permission).strip()
        }
        return "*:*:*" in permissions or STORAGE_QUOTA_MANAGE_PERMISSION in permissions

    @classmethod
    @DB.connection_context()
    def list_configurations(cls) -> dict[str, Any]:
        configurations = cls._active_configurations()
        all_department_ids = [
            department_id
            for configuration in configurations
            for department_id in _normalized_ids(configuration.department_ids)
        ]
        usage = cls.document_service.get_storage_usage_by_department_ids(all_department_ids)
        return {
            "items": [cls._configuration_to_dict(configuration, usage) for configuration in configurations],
            "default_limit_bytes": DEFAULT_DEPARTMENT_STORAGE_LIMIT_BYTES,
        }

    @classmethod
    @DB.connection_context()
    def get_status(cls, department_id: str) -> KnowledgeStorageQuotaStatus:
        department_id = str(department_id or "").strip()
        configuration = cls._configuration_for_department(department_id)
        if not department_id or configuration is None:
            return KnowledgeStorageQuotaStatus(
                department_id=department_id,
                configured=False,
                allowed=False,
                used_bytes=0,
                limit_bytes=None,
                remaining_bytes=None,
            )
        return cls._status_for_configuration(configuration, department_id)

    @classmethod
    @DB.connection_context()
    def save_configuration(
        cls,
        *,
        root_department_id: str,
        root_department_name: str,
        department_ids: list[str],
        department_names: Mapping[str, str] | None,
        limit_bytes: int,
        user_id: str,
        ruoyi_token: str | None = None,
        merge_conflicts: bool = False,
    ) -> dict[str, Any]:
        root_department_id = str(root_department_id or "").strip()
        root_department_name = str(root_department_name or root_department_id).strip()
        selected_ids = _normalized_ids(department_ids)
        if not root_department_id:
            raise KnowledgeStorageQuotaConfigError("请选择需要配置的部门。")
        if not selected_ids:
            raise KnowledgeStorageQuotaConfigError("请至少勾选一个可使用该配额的部门。")
        try:
            limit_bytes = int(limit_bytes)
        except (TypeError, ValueError) as exc:
            raise KnowledgeStorageQuotaConfigError("存储额度必须是有效的字节数。") from exc
        if limit_bytes <= 0:
            raise KnowledgeStorageQuotaConfigError("存储额度必须大于 0。")

        allowed_ids = set(
            list_department_ids(
                root_department_id,
                include_children=True,
                token=ruoyi_token,
            )
        )
        invalid_ids = [department_id for department_id in selected_ids if department_id not in allowed_ids]
        if invalid_ids:
            raise KnowledgeStorageQuotaConfigError("只能勾选当前部门及其下级部门。")

        name_map = {
            str(key).strip(): str(value or key).strip()
            for key, value in (department_names or {}).items()
            if str(key).strip()
        }
        name_map.setdefault(root_department_id, root_department_name)
        lock = cls.lock_factory(
            "knowledge_storage_quota:configuration",
            timeout=60,
            blocking_timeout=10,
        )
        if not lock.acquire():
            raise KnowledgeStorageQuotaBusyError("存储空间配置正在被其他管理员修改，请稍后重试。")

        quota_locks = []
        try:
            with DB.atomic():
                configurations = cls._active_configurations()
                existing = next(
                    (
                        item
                        for item in configurations
                        if str(item.root_department_id) == root_department_id
                    ),
                    None,
                )
                conflicts = [
                    item
                    for item in configurations
                    if (existing is None or item.id != existing.id)
                    and (
                        root_department_id in _normalized_ids(item.department_ids)
                        or set(_normalized_ids(item.department_ids)).intersection(selected_ids)
                    )
                ]
                if conflicts and not merge_conflicts:
                    raise KnowledgeStorageQuotaConflictError(
                        [cls._configuration_to_dict(item) for item in conflicts]
                    )

                affected_configurations = [
                    item
                    for item in [existing, *(conflicts if merge_conflicts else [])]
                    if item is not None
                ]
                for configuration in affected_configurations:
                    quota_lock = cls.lock_factory(
                        f"knowledge_storage_quota:{configuration.id}",
                        timeout=900,
                        blocking_timeout=10,
                    )
                    if not quota_lock.acquire():
                        raise KnowledgeStorageQuotaBusyError(
                            "相关部门正在处理上传任务，请稍后再修改存储空间配置。"
                        )
                    quota_locks.append(quota_lock)

                if merge_conflicts:
                    for conflict in conflicts:
                        selected_ids = _normalized_ids([*selected_ids, *conflict.department_ids])
                        name_map.update(
                            {
                                str(key): str(value)
                                for key, value in (conflict.department_names or {}).items()
                            }
                        )
                    if any(department_id not in allowed_ids for department_id in selected_ids):
                        raise KnowledgeStorageQuotaConfigError(
                            "不能把当前部门范围之外的独立配额合并到此配置。"
                        )
                    if conflicts:
                        cls.quota_model.delete().where(
                            cls.quota_model.id.in_([item.id for item in conflicts])
                        ).execute()

                timestamp = current_timestamp()
                date_value = datetime_format(datetime.now())
                values = {
                    "root_department_name": root_department_name,
                    "department_ids": selected_ids,
                    "department_names": name_map,
                    "limit_bytes": limit_bytes,
                    "updated_by": user_id,
                    "update_time": timestamp,
                    "update_date": date_value,
                    "status": "1",
                }
                if existing is None:
                    configuration_id = get_uuid()
                    cls.quota_model.create(
                        id=configuration_id,
                        root_department_id=root_department_id,
                        created_by=user_id,
                        create_time=timestamp,
                        create_date=date_value,
                        **values,
                    )
                else:
                    configuration_id = existing.id
                    cls.quota_model.update(values).where(
                        cls.quota_model.id == existing.id
                    ).execute()

            # DocumentService owns its connection context. Run this only after the
            # configuration transaction has committed so its cleanup cannot close
            # a connection that still has an open transaction.
            configuration = cls.quota_model.get_by_id(configuration_id)
            usage = cls.document_service.get_storage_usage_by_department_ids(selected_ids)
            return cls._configuration_to_dict(configuration, usage)
        finally:
            for quota_lock in reversed(quota_locks):
                quota_lock.release()
            lock.release()

    @classmethod
    @DB.connection_context()
    def run_with_quota(
        cls,
        department_id: str,
        incoming_bytes: int,
        operation: Callable[[], T],
    ) -> T:
        department_id = str(department_id or "").strip()
        configuration = cls._configuration_for_department(department_id)
        if configuration is None:
            raise KnowledgeStorageQuotaUnconfiguredError(department_id)

        incoming_bytes = max(0, int(incoming_bytes or 0))
        lock = cls.lock_factory(
            f"knowledge_storage_quota:{configuration.id}",
            timeout=900,
            blocking_timeout=10,
        )
        if not lock.acquire():
            raise KnowledgeStorageQuotaBusyError("该部门配额正在处理其他上传任务，请稍后重试。")

        try:
            configuration = cls._configuration_for_department(department_id)
            if configuration is None:
                raise KnowledgeStorageQuotaUnconfiguredError(department_id)
            status = cls._status_for_configuration(configuration, department_id)
            if status.used_bytes + incoming_bytes > int(status.limit_bytes or 0):
                raise KnowledgeStorageQuotaExceededError(status, incoming_bytes)
            return operation()
        finally:
            lock.release()

    @classmethod
    def _active_configurations(cls):
        return list(
            cls.quota_model.select()
            .where(cls.quota_model.status == "1")
            .order_by(cls.quota_model.root_department_name.asc())
        )

    @classmethod
    def _configuration_for_department(cls, department_id: str):
        if not department_id:
            return None
        return next(
            (
                configuration
                for configuration in cls._active_configurations()
                if department_id in _normalized_ids(configuration.department_ids)
            ),
            None,
        )

    @classmethod
    def _status_for_configuration(
        cls,
        configuration,
        department_id: str,
    ) -> KnowledgeStorageQuotaStatus:
        department_ids = _normalized_ids(configuration.department_ids)
        used_bytes = cls.document_service.get_total_size_by_department_ids(department_ids)
        limit_bytes = int(configuration.limit_bytes)
        return KnowledgeStorageQuotaStatus(
            department_id=department_id,
            configured=True,
            allowed=True,
            used_bytes=used_bytes,
            limit_bytes=limit_bytes,
            remaining_bytes=max(0, limit_bytes - used_bytes),
            quota_id=configuration.id,
            root_department_id=configuration.root_department_id,
            root_department_name=configuration.root_department_name,
            department_ids=department_ids,
        )

    @staticmethod
    def _configuration_to_dict(configuration, usage: Mapping[str, int] | None = None):
        department_ids = _normalized_ids(configuration.department_ids)
        usage = usage or {}
        department_usage = {
            department_id: int(usage.get(department_id, 0) or 0)
            for department_id in department_ids
        }
        used_bytes = sum(department_usage.values())
        limit_bytes = int(configuration.limit_bytes)
        return {
            "id": configuration.id,
            "root_department_id": str(configuration.root_department_id),
            "root_department_name": str(configuration.root_department_name or configuration.root_department_id),
            "department_ids": department_ids,
            "department_names": configuration.department_names or {},
            "department_usage": department_usage,
            "used_bytes": used_bytes,
            "limit_bytes": limit_bytes,
            "remaining_bytes": max(0, limit_bytes - used_bytes),
            "created_by": configuration.created_by,
            "updated_by": configuration.updated_by,
            "update_time": configuration.update_time,
        }
