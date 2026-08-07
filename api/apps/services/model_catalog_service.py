#
#  Copyright 2026 The InfiniFlow Authors. All Rights Reserved.
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#
from collections import defaultdict
from typing import Any, Mapping

from api.apps.services import models_api_service
from api.apps.services.ruoyi_directory_service import (
    RuoyiDirectoryClient,
    list_department_ids,
    list_department_tree,
)
from api.db.db_models import TenantModel, TenantModelGrant, TenantModelInstance, TenantModelProvider, User
from api.db.services.tenant_model_grant_service import (
    MODEL_GRANT_PLATFORM,
    MODEL_GRANT_USER,
    TenantModelGrantService,
)


MODEL_CREATE_PERMISSION = "ragflow:models:create"
CATALOG_CATEGORIES = {"created", "shared_by_me", "shared_with_me", "all", "unified"}


def _clean_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()] if str(value).strip() else []


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def _find_department_subtree(
    nodes: list[dict[str, Any]], department_id: str
) -> dict[str, Any] | None:
    for node in nodes:
        if _clean_text(node.get("id")) == department_id:
            return node
        children = node.get("children")
        if isinstance(children, list):
            matched = _find_department_subtree(children, department_id)
            if matched:
                return matched
    return None


def get_model_share_department_scope(user, ruoyi_token: str = ""):
    department_id = _clean_text(getattr(user, "org_code", ""))
    if not department_id:
        return False, "当前用户未绑定 RuoYi 部门，无法分享模型"
    tree = list_department_tree(ruoyi_token)
    subtree = _find_department_subtree(tree, department_id)
    if not subtree:
        return False, "无法加载当前用户所属部门及下级部门"
    department_ids = list_department_ids(
        department_id,
        include_children=True,
        token=ruoyi_token,
    )
    return True, {
        "items": [subtree],
        "department_id": department_id,
        "department_ids": department_ids,
    }


def is_admin(user) -> bool:
    roles = {role.lower() for role in _clean_list(getattr(user, "ruoyi_roles", []))}
    return bool(getattr(user, "is_superuser", False)) or "admin" in roles


def can_create_models(user) -> bool:
    if is_admin(user):
        return True
    permissions = {permission.lower() for permission in _clean_list(getattr(user, "ruoyi_permissions", []))}
    return "*:*:*" in permissions or MODEL_CREATE_PERMISSION in permissions


def _display_user(user) -> str:
    if not user:
        return ""
    return str(
        getattr(user, "nickname", "")
        or getattr(user, "name", "")
        or getattr(user, "email", "")
        or getattr(user, "id_card", "")
        or getattr(user, "id", "")
    )


def _format_date(value) -> str:
    if value is None:
        return ""
    return value.isoformat(sep=" ", timespec="seconds") if hasattr(value, "isoformat") else str(value)


def _owner_ids_for_category(user, category: str) -> list[str]:
    user_id = str(getattr(user, "id", "") or "")
    if category in {"created", "shared_by_me"}:
        return [user_id] if user_id else []
    if category == "all":
        if is_admin(user):
            return list(
                dict.fromkeys(
                    row.tenant_id
                    for row in TenantModelProvider.select(TenantModelProvider.tenant_id)
                    if row.tenant_id
                )
            )
        incoming_owner_ids = [
            row.owner_tenant_id
            for row in TenantModelGrantService.list_incoming_for_user(user_id)
            if row.owner_tenant_id
        ]
        return list(dict.fromkeys(([user_id] if user_id else []) + incoming_owner_ids))
    if category == "unified":
        if not is_admin(user):
            raise PermissionError("Only admin can view unified model candidates")
        return list(dict.fromkeys(row.owner_tenant_id for row in TenantModelGrantService.list_platform_grants()))
    return list(dict.fromkeys(row.owner_tenant_id for row in TenantModelGrantService.list_incoming_for_user(user_id)))


def _model_key(owner_tenant_id: str, provider_id: str, instance_id: str, model_name: str):
    return owner_tenant_id, provider_id, instance_id, model_name


def _is_visible_in_all_category(user, current_user_id: str, owner_id: str, key, incoming_keys: set) -> bool:
    return is_admin(user) or owner_id == current_user_id or key in incoming_keys


def list_model_catalog(user, category: str = "created", keyword: str = ""):
    category = (category or "created").strip().lower()
    if category not in CATALOG_CATEGORIES:
        return False, f"category must be one of {', '.join(sorted(CATALOG_CATEGORIES))}"

    try:
        owner_ids = _owner_ids_for_category(user, category)
    except PermissionError as exc:
        return False, str(exc)

    current_user_id = str(getattr(user, "id", "") or "")
    current_subject_ids = TenantModelGrantService.subject_ids_for_user_id(current_user_id)
    users = {
        row.id: row
        for row in User.select().where(User.id.in_(owner_ids))
    } if owner_ids else {}
    providers = list(TenantModelProvider.select().where(TenantModelProvider.tenant_id.in_(owner_ids))) if owner_ids else []
    provider_map = {row.id: row for row in providers}
    provider_ids = list(provider_map)
    instances = list(TenantModelInstance.select().where(TenantModelInstance.provider_id.in_(provider_ids))) if provider_ids else []
    instance_map = {row.id: row for row in instances}
    instance_ids = list(instance_map)
    model_records = list(TenantModel.select().where(TenantModel.instance_id.in_(instance_ids))) if instance_ids else []

    model_dates = {}
    for record in model_records:
        key = (record.instance_id, record.model_name)
        current = model_dates.get(key)
        candidate = record.create_date
        if candidate and (current is None or candidate < current):
            model_dates[key] = candidate

    grants = list(TenantModelGrant.select().where(TenantModelGrant.owner_tenant_id.in_(owner_ids))) if owner_ids else []
    grants_by_model = defaultdict(list)
    incoming_keys = set()
    shared_out_keys = set()
    unified_keys = set()
    for grant in grants:
        key = _model_key(grant.owner_tenant_id, grant.provider_id, grant.instance_id, grant.model_name)
        grants_by_model[key].append(grant)
        if grant.target_type == MODEL_GRANT_USER:
            shared_out_keys.add(key)
            if grant.target_id in current_subject_ids:
                incoming_keys.add(key)
        elif grant.target_type == MODEL_GRANT_PLATFORM:
            unified_keys.add(key)

    keyword_value = (keyword or "").strip().lower()
    result = []
    for owner_id in owner_ids:
        success, models = models_api_service.list_tenant_added_models(owner_id)
        if not success:
            continue
        owner = users.get(owner_id)
        owner_name = _display_user(owner) or owner_id
        for model in models:
            key = _model_key(owner_id, model.get("provider_id", ""), model.get("instance_id", ""), model.get("name", ""))
            if category == "shared_by_me" and key not in shared_out_keys:
                continue
            if category == "shared_with_me" and key not in incoming_keys:
                continue
            if category == "unified" and key not in unified_keys:
                continue
            if category == "all" and not _is_visible_in_all_category(
                user,
                current_user_id,
                owner_id,
                key,
                incoming_keys,
            ):
                continue

            instance = instance_map.get(model.get("instance_id"))
            provider = provider_map.get(model.get("provider_id"))
            model_grants = grants_by_model.get(key, [])
            direct_grants = [
                grant for grant in model_grants if grant.target_type == MODEL_GRANT_USER
            ]
            incoming_grant = next(
                (
                    grant
                    for grant in direct_grants
                    if grant.target_id in current_subject_ids
                ),
                None,
            )
            can_manage = _can_manage_owner_model(user, owner_id)
            all_recipients = [
                {"target_id": grant.target_id, "target_name": grant.target_name or grant.target_id}
                for grant in model_grants
                if grant.target_type == MODEL_GRANT_USER
            ]
            recipients = all_recipients if can_manage else []
            configured_at = model_dates.get((model.get("instance_id"), model.get("name")))
            configured_at = configured_at or getattr(instance, "create_date", None) or getattr(provider, "create_date", None)
            item = {
                **model,
                "key": ":".join(key[1:]),
                "model_id": f"{model.get('name')}@{model.get('instance_name') or 'default'}@{model.get('provider_name')}",
                "owner_tenant_id": owner_id,
                "configured_by_id": owner_id,
                "configured_by": owner_name,
                "configured_at": _format_date(configured_at),
                "shared_with": recipients,
                "share_count": len(recipients),
                "share_description": str(
                    getattr(
                        incoming_grant or (direct_grants[0] if direct_grants else None),
                        "share_description",
                        "",
                    )
                    or ""
                ),
                "is_unified": key in unified_keys,
                "relationship": (
                    "shared_with_me"
                    if key in incoming_keys and owner_id != current_user_id
                    else "shared_by_me"
                    if key in shared_out_keys and owner_id == current_user_id
                    else "created"
                ),
                "can_edit": can_manage,
                "can_share": can_manage,
                "can_set_unified": is_admin(user),
            }
            searchable = " ".join(
                str(item.get(field) or "")
                for field in ("name", "provider_name", "instance_name", "configured_by")
            ).lower()
            if keyword_value and keyword_value not in searchable:
                continue
            result.append(item)

    result.sort(key=lambda item: (item.get("configured_at") or "", item.get("name") or ""), reverse=True)
    return True, result


def _get_model_owner(provider_id: str, instance_id: str, model_name: str):
    provider = TenantModelProvider.get_or_none(TenantModelProvider.id == provider_id)
    instance = TenantModelInstance.get_or_none(
        (TenantModelInstance.id == instance_id) & (TenantModelInstance.provider_id == provider_id)
    )
    if not provider or not instance:
        return None, None, "Model provider or instance does not exist"
    success, models = models_api_service.list_tenant_added_models(provider.tenant_id)
    if not success:
        return None, None, models
    exists = any(
        model.get("provider_id") == provider_id
        and model.get("instance_id") == instance_id
        and model.get("name") == model_name
        for model in models
    )
    if not exists:
        return None, None, "Model does not exist"
    return provider, instance, ""


def _can_manage_owner_model(user, owner_tenant_id: str) -> bool:
    return is_admin(user) or (
        str(getattr(user, "id", "") or "") == owner_tenant_id and can_create_models(user)
    )


def _user_by_share_target_id(target_id: str):
    target_id = str(target_id or "").strip()
    if not target_id:
        return None
    return User.get_or_none((User.id == target_id) | (User.ruoyi_user_id == target_id))


def _target_profile_from_ruoyi(target_id: str, ruoyi_token: str) -> dict[str, Any]:
    if not target_id or not ruoyi_token:
        return {}
    payload = RuoyiDirectoryClient.from_settings().get(
        f"/system/user/{target_id}", ruoyi_token
    )
    row = payload.get("data") or payload.get("user") or {}
    if not isinstance(row, Mapping):
        row = {}
    department = row.get("dept")
    if not isinstance(department, Mapping):
        department = {}
    role_rows = payload.get("roles") or row.get("roles") or []
    role_keys = set()
    for role in role_rows if isinstance(role_rows, list) else []:
        if isinstance(role, Mapping):
            role_key = _clean_text(role.get("roleKey") or role.get("role_key"))
        else:
            role_key = _clean_text(role)
        if role_key:
            role_keys.add(role_key.lower())
    return {
        "department_id": _clean_text(
            row.get("deptId")
            or row.get("dept_id")
            or department.get("deptId")
            or department.get("id")
        ),
        "roles": role_keys,
    }


def _target_share_scope(target_id: str, ruoyi_token: str) -> tuple[str, bool]:
    target_user = _user_by_share_target_id(target_id)
    if target_user:
        return (
            _clean_text(getattr(target_user, "org_code", "")),
            is_admin(target_user),
        )
    profile = _target_profile_from_ruoyi(target_id, ruoyi_token)
    return (
        _clean_text(profile.get("department_id")),
        "admin" in set(profile.get("roles") or []),
    )


def _admin_share_options(keyword: str, ruoyi_token: str) -> list[dict]:
    keyword_value = _clean_text(keyword).lower()
    if keyword_value and keyword_value not in "admin 管理员":
        return []

    result = RuoyiDirectoryClient.from_settings().search_options(
        "user",
        ruoyi_token,
        keyword="admin",
        page=1,
        page_size=100,
    )
    return [
        item
        for item in result.get("items") or []
        if _clean_text(item.get("description")).lower() == "admin"
    ]


def merge_model_share_admin_options(
    options: dict,
    *,
    keyword: str,
    page: int,
    ruoyi_token: str,
) -> dict:
    if page != 1:
        return options
    items = list(options.get("items") or [])
    seen = {_clean_text(item.get("id")) for item in items}
    admin_items = [
        item
        for item in _admin_share_options(keyword, ruoyi_token)
        if _clean_text(item.get("id")) not in seen
    ]
    return {
        **options,
        "items": admin_items + items,
        "total": int(options.get("total") or len(items)) + len(admin_items),
    }


def _share_conflict_message(conflicts: list[dict]) -> str:
    details = "；".join(
        f"{item['target_name']}（{item['reason']}）" for item in conflicts
    )
    return f"以下用户已经拥有该模型，无需重复分享：{details}"


def annotate_model_share_options(
    user,
    provider_id: str,
    instance_id: str,
    model_name: str,
    options: dict,
):
    provider, _, error = _get_model_owner(provider_id, instance_id, model_name)
    if error:
        return False, error
    if not _can_manage_owner_model(user, provider.tenant_id):
        return False, "Permission denied"

    grants = TenantModelGrantService.list_for_model(provider_id, instance_id, model_name)
    directly_shared_ids = {
        grant.target_id for grant in grants if grant.target_type == MODEL_GRANT_USER
    }
    is_unified = any(grant.target_type == MODEL_GRANT_PLATFORM for grant in grants)
    owner_subject_ids = TenantModelGrantService.subject_ids_for_user_id(provider.tenant_id)

    annotated_items = []
    for option in options.get("items") or []:
        item = dict(option)
        target_id = str(item.get("id") or "").strip()
        if target_id in owner_subject_ids:
            item.update(
                share_status="owner",
                share_status_label="模型创建者",
                share_disabled=True,
                share_reason="该用户是模型创建者，无需分享",
            )
        elif target_id in directly_shared_ids:
            item.update(
                share_status="direct",
                share_status_label="已分享",
                share_disabled=False,
                share_reason="该用户已经在当前分享名单中",
            )
        elif is_unified:
            item.update(
                share_status="unified",
                share_status_label="已分享",
                share_disabled=True,
                share_reason="该模型已设为统一模型，用户已经可以使用",
            )
        else:
            item.update(
                share_status="available",
                share_status_label="",
                share_disabled=False,
                share_reason="",
            )
        annotated_items.append(item)

    return True, {**options, "items": annotated_items}


def replace_model_shares(
    user,
    provider_id: str,
    instance_id: str,
    model_name: str,
    recipients: list[dict],
    share_description: str = "",
    ruoyi_token: str = "",
):
    provider, _, error = _get_model_owner(provider_id, instance_id, model_name)
    if error:
        return False, error
    if not _can_manage_owner_model(user, provider.tenant_id):
        return False, "Permission denied"
    existing_grants = TenantModelGrantService.list_for_model(provider_id, instance_id, model_name)
    existing_target_ids = {
        grant.target_id for grant in existing_grants if grant.target_type == MODEL_GRANT_USER
    }
    is_unified = any(grant.target_type == MODEL_GRANT_PLATFORM for grant in existing_grants)
    own_subject_ids = TenantModelGrantService.subject_ids_for_user_id(provider.tenant_id)
    scope_success, scope = get_model_share_department_scope(user, ruoyi_token)
    allowed_department_ids = set(scope.get("department_ids") or []) if scope_success else set()
    seen_target_ids = set()
    conflicts = []
    out_of_scope = []
    for recipient in recipients or []:
        target_id = str(recipient.get("target_id") or recipient.get("id") or "").strip()
        target_name = str(recipient.get("target_name") or recipient.get("label") or target_id).strip()
        if not target_id:
            return False, "分享对象不能为空"
        if target_id in seen_target_ids:
            return False, f"分享对象重复：{target_name}"
        seen_target_ids.add(target_id)
        if target_id in existing_target_ids:
            continue
        if target_id in own_subject_ids:
            conflicts.append({"target_name": target_name, "reason": "模型创建者"})
            continue
        if is_unified:
            conflicts.append({"target_name": target_name, "reason": "已有统一模型权限"})
            continue
        if not scope_success:
            return False, scope
        try:
            target_department_id, target_is_admin = _target_share_scope(
                target_id, ruoyi_token
            )
        except Exception:
            return False, f"无法校验分享对象：{target_name}"
        if not target_is_admin and target_department_id not in allowed_department_ids:
            out_of_scope.append(target_name)
    if conflicts:
        return False, _share_conflict_message(conflicts)
    if out_of_scope:
        return False, (
            "模型只能分享给当前用户所属部门及下级部门的人员，或 admin 用户："
            + "、".join(out_of_scope)
        )

    grants = TenantModelGrantService.replace_user_grants(
        owner_tenant_id=provider.tenant_id,
        provider_id=provider_id,
        instance_id=instance_id,
        model_name=model_name,
        recipients=recipients,
        share_description=share_description,
        created_by=str(getattr(user, "id", "") or ""),
    )
    return True, [
        {
            "target_id": grant.target_id,
            "target_name": grant.target_name or grant.target_id,
            "share_description": str(getattr(grant, "share_description", "") or ""),
        }
        for grant in grants
        if grant.target_type == MODEL_GRANT_USER
    ]


def set_model_unified(user, provider_id: str, instance_id: str, model_name: str, enabled: bool):
    if not is_admin(user):
        return False, "Permission denied"
    provider, _, error = _get_model_owner(provider_id, instance_id, model_name)
    if error:
        return False, error
    is_unified = TenantModelGrantService.set_platform_grant(
        owner_tenant_id=provider.tenant_id,
        provider_id=provider_id,
        instance_id=instance_id,
        model_name=model_name,
        enabled=bool(enabled),
        created_by=str(getattr(user, "id", "") or ""),
    )
    return True, {"is_unified": is_unified}


def list_shared_models_for_user(user, model_type_filter: str | None = None):
    # Admins can use every configured model. For normal users this remains an
    # explicit incoming-share lookup, so visibility never implies access.
    success, rows = list_model_catalog(user, "all" if is_admin(user) else "shared_with_me")
    if not success:
        return False, rows
    if model_type_filter:
        target = model_type_filter.lower()
        rows = [row for row in rows if target in {str(value).lower() for value in row.get("model_type", [])}]
    return True, rows


def find_unified_model_owners(model_id: str, model_type: str | None = None) -> list[str]:
    parts = str(model_id or "").split("@")
    if len(parts) != 3 or not all(parts):
        return []
    model_name, instance_name, provider_name = parts

    owners = []
    for grant in TenantModelGrantService.list_platform_grants():
        if grant.model_name != model_name:
            continue
        provider = TenantModelProvider.get_or_none(
            (TenantModelProvider.id == grant.provider_id)
            & (TenantModelProvider.tenant_id == grant.owner_tenant_id)
            & (TenantModelProvider.provider_name == provider_name)
        )
        instance = TenantModelInstance.get_or_none(
            (TenantModelInstance.id == grant.instance_id)
            & (TenantModelInstance.provider_id == grant.provider_id)
            & (TenantModelInstance.instance_name == instance_name)
        )
        if not provider or not instance:
            continue
        if model_type:
            expected_type = str(model_type).lower()
            has_type = TenantModel.select().where(
                (TenantModel.instance_id == grant.instance_id)
                & (TenantModel.provider_id == grant.provider_id)
                & (TenantModel.model_name == model_name)
                & (TenantModel.model_type == expected_type)
            ).exists()
            if not has_type and not models_api_service._get_model_info(
                grant.owner_tenant_id,
                model_id,
                expected_type,
            ):
                continue
        if grant.owner_tenant_id and grant.owner_tenant_id not in owners:
            owners.append(grant.owner_tenant_id)
    return owners


def find_unified_model_owner(model_id: str, model_type: str | None = None) -> str:
    owners = find_unified_model_owners(model_id, model_type)
    return owners[0] if owners else ""
