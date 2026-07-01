#
#  Copyright 2026 The InfiniFlow Authors. All Rights Reserved.
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
from typing import Any

from api.db.db_models import DB
from api.db.services.user_service import UserService


MISSING_RUOYI_DEPARTMENT_MESSAGE = "当前用户未绑定 RuoYi 部门，不能创建知识库/上传文档，请联系管理员同步部门信息。"


class MissingDepartmentError(ValueError):
    """Raised when the current user has no synchronized RuoYi department."""


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


class UserDepartmentService:
    @classmethod
    def _normalize_fields(cls, department_fields: dict[str, Any] | None) -> dict[str, str] | None:
        if not department_fields:
            return None
        department_id = _clean_text(department_fields.get("department_id") or department_fields.get("departmentId"))
        if not department_id:
            return None
        return {
            "department_id": department_id,
            "department_name": _clean_text(department_fields.get("department_name") or department_fields.get("departmentName")),
        }

    @classmethod
    @DB.connection_context()
    def required_department_fields(cls, user_id: str, department_fields: dict[str, Any] | None = None) -> dict[str, str]:
        normalized = cls._normalize_fields(department_fields)
        if normalized:
            return normalized

        ok, user = UserService.get_by_id(user_id)
        if not ok or not user:
            raise MissingDepartmentError(MISSING_RUOYI_DEPARTMENT_MESSAGE)

        department_id = _clean_text(getattr(user, "org_code", ""))
        if not department_id:
            raise MissingDepartmentError(MISSING_RUOYI_DEPARTMENT_MESSAGE)

        return {
            "department_id": department_id,
            "department_name": _clean_text(getattr(user, "org_name", "")),
        }
