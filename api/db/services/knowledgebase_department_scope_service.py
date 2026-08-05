from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from api.apps.services.ruoyi_directory_service import list_department_ids
from api.db.services.user_service import UserService


KNOWLEDGE_DEPT_READ_PERMISSION = "ragflow:knowledge:dept:read"
APPROVED = "approved"


def _clean_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, list):
            value = parsed
        else:
            value = text.split(",")
    if not isinstance(value, (list, tuple, set, frozenset)):
        value = [value]
    return list(dict.fromkeys(str(item).strip() for item in value if str(item).strip()))


def _scope_items(value: Any) -> list[Mapping[str, Any]]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return []
    if not isinstance(value, (list, tuple)):
        return []
    return [item for item in value if isinstance(item, Mapping)]


@dataclass(frozen=True)
class DepartmentReadScope:
    enabled: bool = False
    all_departments: bool = False
    department_ids: frozenset[str] = frozenset()

    def allows(self, department_id: Any) -> bool:
        department_id = str(department_id or "").strip()
        if not self.enabled or not department_id:
            return False
        return self.all_departments or department_id in self.department_ids


class KnowledgebaseDepartmentScopeService:
    @classmethod
    def get_scope_for_user_id(cls, user_id: str) -> DepartmentReadScope:
        ok, user = UserService.get_by_id(user_id)
        if not ok or not user:
            return DepartmentReadScope()
        return cls.get_scope_for_user(user)

    @classmethod
    def get_scope_for_user(cls, user) -> DepartmentReadScope:
        permissions = set(_clean_list(getattr(user, "ruoyi_permissions", None)))
        if KNOWLEDGE_DEPT_READ_PERMISSION not in permissions:
            return DepartmentReadScope()

        own_department_id = str(getattr(user, "org_code", "") or "").strip()
        department_ids: set[str] = set()
        has_effective_role = False

        for item in _scope_items(getattr(user, "ruoyi_role_data_scopes", None)):
            status = str(item.get("status") or "").strip()
            if status not in {"", "0"}:
                continue
            data_scope = str(item.get("data_scope") or item.get("dataScope") or "").strip()
            if data_scope not in {"1", "2", "3", "4", "5"}:
                continue
            has_effective_role = True
            if data_scope == "1":
                return DepartmentReadScope(enabled=True, all_departments=True)
            if data_scope == "2":
                department_ids.update(
                    _clean_list(item.get("department_ids") or item.get("dept_ids") or item.get("deptIds"))
                )
            elif data_scope == "3" and own_department_id:
                department_ids.add(own_department_id)
            elif data_scope == "4" and own_department_id:
                try:
                    department_ids.update(
                        list_department_ids(own_department_id, include_children=True)
                    )
                except Exception as exc:
                    logging.warning(
                        "Unable to expand RuoYi department descendants for user=%s dept=%s: %s",
                        getattr(user, "id", ""),
                        own_department_id,
                        exc,
                    )
                    department_ids.add(own_department_id)
            # dataScope=5 is self-only and intentionally adds no department visibility.

        return DepartmentReadScope(
            enabled=has_effective_role,
            department_ids=frozenset(department_ids),
        )

    @staticmethod
    def _department_filter(field, scope: DepartmentReadScope):
        if not scope.enabled:
            return None
        if scope.all_departments:
            return field.is_null(False) & (field != "")
        if not scope.department_ids:
            return None
        return field.in_(sorted(scope.department_ids))

    @classmethod
    def knowledgebase_filter(cls, model, user_id: str):
        scope = cls.get_scope_for_user_id(user_id)
        department_filter = cls._department_filter(model.department_id, scope)
        if department_filter is None:
            return None
        return department_filter & (model.approval_status == APPROVED)

    @classmethod
    def document_filter(cls, model, user_id: str, *, approved_only: bool = True):
        scope = cls.get_scope_for_user_id(user_id)
        department_filter = cls._department_filter(model.department_id, scope)
        if department_filter is None:
            return None
        if approved_only:
            department_filter = department_filter & (model.approval_status == APPROVED)
        return department_filter

    @classmethod
    def allows_department(cls, user_id: str, department_id: Any) -> bool:
        return cls.get_scope_for_user_id(user_id).allows(department_id)

    @classmethod
    def filter_department_ids(cls, user_id: str, department_ids: Iterable[Any]) -> list[str]:
        scope = cls.get_scope_for_user_id(user_id)
        return [
            str(department_id).strip()
            for department_id in department_ids
            if scope.allows(department_id)
        ]
