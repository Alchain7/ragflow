import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Mapping

from peewee import IntegrityError

from api.db import FileType, UserTenantRole
from api.db.db_models import DB
from api.db.services.file_service import FileService
from api.db.services.user_service import TenantService, UserService, UserTenantService
from common import settings
from common.constants import StatusEnum
from common.misc_utils import get_uuid
from common.time_utils import current_timestamp, datetime_format
from common.user_identity import build_internal_email, normalize_id_card


class RuoyiIdentityConflictError(Exception):
    """Raised when a RuoYi user maps to two different local RAGFlow users."""


@dataclass(frozen=True)
class RuoyiUserProfile:
    ruoyi_user_id: str
    id_card: str
    name: str = ""
    org_code: str = ""
    org_name: str = ""
    jh: str = ""
    phone: str = ""
    email: str = ""
    roles: list[str] = field(default_factory=list)
    permissions: list[str] = field(default_factory=list)
    role_data_scopes: list[dict[str, Any]] = field(default_factory=list)
    dept_ancestors: list[str] = field(default_factory=list)
    permission_dept_id: str = ""
    permission_dept_name: str = ""


def _str_or_empty(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _list_or_empty(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [_str_or_empty(item) for item in value if _str_or_empty(item)]
    text = _str_or_empty(value)
    return [text] if text else []


def _split_list_or_empty(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return _list_or_empty(value)


def _role_data_scopes_or_empty(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, (list, tuple)):
        return []
    result = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        data_scope = _str_or_empty(_get_first(item, "dataScope", "data_scope"))
        if data_scope not in {"1", "2", "3", "4", "5"}:
            continue
        result.append(
            {
                "role_id": _str_or_empty(_get_first(item, "roleId", "role_id")),
                "role_key": _str_or_empty(_get_first(item, "roleKey", "role_key")),
                "data_scope": data_scope,
                "status": _str_or_empty(item.get("status")),
                "department_ids": _split_list_or_empty(_get_first(item, "deptIds", "dept_ids", "department_ids")),
            }
        )
    return result


def _get_first(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping:
            return mapping[key]
    return None


def _extract_container(payload: Mapping[str, Any]) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    data = payload.get("data")
    container = data if isinstance(data, Mapping) else payload
    sys_user = container.get("sysUser") or container.get("user") or payload.get("user") or container
    if not isinstance(sys_user, Mapping):
        sys_user = {}
    return container, sys_user


def extract_ruoyi_user_profile(payload: Mapping[str, Any]) -> RuoyiUserProfile:
    """Normalize supported RuoYi user-info response shapes into one profile."""

    container, sys_user = _extract_container(payload)
    roles = payload.get("roles") or container.get("roles")
    permissions = payload.get("permissions") or container.get("permissions")
    role_data_scopes = payload.get("roleDataScopes") or container.get("roleDataScopes")
    dept = sys_user.get("dept") if isinstance(sys_user.get("dept"), Mapping) else {}
    ancestors = _get_first(sys_user, "ancestors", "deptAncestors", "dept_ancestors")
    if ancestors is None:
        ancestors = _get_first(dept, "ancestors", "deptAncestors", "dept_ancestors")

    id_card = normalize_id_card(
        _get_first(
            sys_user,
            "idcard",
            "idCard",
            "id_card",
            "userName",
            "user_name",
            "username",
        )
    )
    profile = RuoyiUserProfile(
        ruoyi_user_id=_str_or_empty(_get_first(sys_user, "userId", "user_id", "userid")),
        id_card=id_card,
        name=_str_or_empty(_get_first(sys_user, "nickName", "nick_name", "name")),
        org_code=_str_or_empty(_get_first(sys_user, "deptId", "dept_id", "orgCode", "org_code")),
        org_name=_str_or_empty(_get_first(dept, "deptName", "dept_name") or _get_first(sys_user, "permissionDeptName", "permission_dept_name")),
        jh=_str_or_empty(_get_first(sys_user, "policeNo", "police_no", "jh")),
        phone=_str_or_empty(_get_first(sys_user, "phonenumber", "phoneNumber", "phone")),
        email=_str_or_empty(_get_first(sys_user, "email")),
        roles=_list_or_empty(roles),
        permissions=_list_or_empty(permissions),
        role_data_scopes=_role_data_scopes_or_empty(role_data_scopes),
        dept_ancestors=_split_list_or_empty(ancestors),
        permission_dept_id=_str_or_empty(_get_first(sys_user, "permissionDeptId", "permission_dept_id")),
        permission_dept_name=_str_or_empty(_get_first(sys_user, "permissionDeptName", "permission_dept_name")),
    )
    if not profile.ruoyi_user_id:
        raise ValueError("RuoYi userId is required")
    if not profile.id_card:
        raise ValueError("RuoYi userName is required")
    return profile


def _find_one(users):
    users = list(users or [])
    return users[0] if users else None


def _build_update_dict(user, profile: RuoyiUserProfile) -> dict[str, Any]:
    desired = {
        "ruoyi_user_id": profile.ruoyi_user_id,
        "id_card": profile.id_card,
        "nickname": profile.name or profile.id_card,
        "name": profile.name,
        "org_code": profile.org_code,
        "org_name": profile.org_name,
        "jh": profile.jh,
        "phone": profile.phone,
        "ruoyi_roles": profile.roles,
        "ruoyi_permissions": profile.permissions,
        "ruoyi_role_data_scopes": profile.role_data_scopes,
        "ruoyi_dept_ancestors": profile.dept_ancestors,
        "login_channel": "ruoyi",
    }
    return {key: value for key, value in desired.items() if getattr(user, key, None) != value}


def _find_existing_user(user_service, profile: RuoyiUserProfile):
    user_by_ruoyi_id = _find_one(
        user_service.query(ruoyi_user_id=profile.ruoyi_user_id, status=StatusEnum.VALID.value)
    )
    user_by_id_card = _find_one(user_service.query_user_by_id_card(profile.id_card))

    if user_by_ruoyi_id and user_by_id_card and user_by_ruoyi_id.id != user_by_id_card.id:
        raise RuoyiIdentityConflictError(
            f"RuoYi user_id {profile.ruoyi_user_id} and idCard {profile.id_card} map to different RAGFlow users"
        )
    return user_by_ruoyi_id or user_by_id_card


def _update_existing_user(user_service, user, profile: RuoyiUserProfile):
    update_dict = _build_update_dict(user, profile)
    if update_dict:
        user_service.update_by_id(user.id, update_dict)
        for key, value in update_dict.items():
            setattr(user, key, value)
    return user


def sync_ruoyi_user_info(
    payload: Mapping[str, Any],
    *,
    user_service=UserService,
    create_user_func: Callable[[RuoyiUserProfile], Any] | None = None,
):
    """Bind a RuoYi identity to the correct local RAGFlow shadow user."""

    profile = extract_ruoyi_user_profile(payload)
    user = _find_existing_user(user_service, profile)
    if user:
        return _update_existing_user(user_service, user, profile)

    creator = create_user_func or provision_ruoyi_shadow_user
    try:
        return creator(profile)
    except IntegrityError:
        # Another request may have provisioned the same identity after our
        # initial lookup. Re-read both unique keys and reuse that user.
        user = _find_existing_user(user_service, profile)
        if not user:
            raise
        logging.info(
            "Recovered concurrent RuoYi shadow user provisioning: ruoyi_user_id=%s",
            profile.ruoyi_user_id,
        )
        return _update_existing_user(user_service, user, profile)


def _insert_shadow_record(service, values: Mapping[str, Any]):
    record = dict(values)
    record.setdefault("id", get_uuid())
    timestamp = current_timestamp()
    current_date = datetime_format(datetime.now())
    record.update(
        {
            "create_time": timestamp,
            "create_date": current_date,
            "update_time": timestamp,
            "update_date": current_date,
        }
    )
    return service.model.create(**record)


def provision_ruoyi_shadow_user(profile: RuoyiUserProfile):
    user_id = get_uuid()
    nickname = profile.name or profile.id_card
    email = profile.email or build_internal_email(profile.id_card)
    user = {
        "id": user_id,
        "access_token": get_uuid(),
        "email": email,
        "nickname": nickname,
        "name": profile.name,
        "id_card": profile.id_card,
        "org_code": profile.org_code,
        "org_name": profile.org_name,
        "jh": profile.jh,
        "phone": profile.phone,
        "ruoyi_user_id": profile.ruoyi_user_id,
        "ruoyi_roles": profile.roles,
        "ruoyi_permissions": profile.permissions,
        "ruoyi_role_data_scopes": profile.role_data_scopes,
        "ruoyi_dept_ancestors": profile.dept_ancestors,
        "login_channel": "ruoyi",
        "last_login_time": datetime_format(datetime.now()),
        "is_superuser": False,
    }
    tenant = {
        "id": user_id,
        "name": f"{nickname}'s Kingdom",
        "llm_id": settings.CHAT_MDL,
        "embd_id": settings.EMBEDDING_MDL,
        "asr_id": settings.ASR_MDL,
        "parser_ids": settings.PARSERS,
        "img2txt_id": settings.IMAGE2TEXT_MDL,
        "rerank_id": settings.RERANK_MDL,
    }
    usr_tenant = {
        "tenant_id": user_id,
        "user_id": user_id,
        "invited_by": user_id,
        "role": UserTenantRole.OWNER,
    }
    file_id = get_uuid()
    file = {
        "id": file_id,
        "parent_id": file_id,
        "tenant_id": user_id,
        "created_by": user_id,
        "name": "/",
        "type": FileType.FOLDER.value,
        "size": 0,
        "location": "",
    }

    try:
        with DB.atomic():
            _insert_shadow_record(UserService, user)
            _insert_shadow_record(TenantService, tenant)
            _insert_shadow_record(UserTenantService, usr_tenant)
            _insert_shadow_record(FileService, file)
    except IntegrityError:
        logging.info(
            "RuoYi shadow user already exists during provisioning: ruoyi_user_id=%s",
            profile.ruoyi_user_id,
        )
        raise
    except Exception:
        logging.exception("Failed to provision RuoYi shadow user: ruoyi_user_id=%s", profile.ruoyi_user_id)
        rollback_ruoyi_shadow_user(user_id)
        raise

    users = UserService.query(id=user_id)
    if not users:
        raise RuntimeError(f"Created RAGFlow shadow user cannot be loaded: {user_id}")
    return users[0]


def rollback_ruoyi_shadow_user(user_id: str):
    for service in (UserService, TenantService):
        try:
            service.delete_by_id(user_id)
        except Exception:
            pass
    try:
        rels = UserTenantService.query(tenant_id=user_id)
        for rel in rels:
            UserTenantService.delete_by_id(rel.id)
    except Exception:
        pass
