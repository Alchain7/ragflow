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
import json
from dataclasses import dataclass, field
from functools import reduce
from typing import Any

from api.db.db_models import DB, Document, KnowledgebaseAcl, KnowledgebaseAclDocument
from api.db.services.common_service import CommonService
from api.db.services.user_service import UserService
from common.misc_utils import get_uuid


ACL_TARGET_USER = "user"
ACL_TARGET_ROLE = "role"
ACL_TARGET_DEPT = "dept"
ACL_ACCESS_VIEWER = "viewer"
ACL_ACCESS_EDITOR = "editor"
NO_DOCUMENT_MATCH_SENTINEL = "-999"
VALID_ACL_TARGET_TYPES = {ACL_TARGET_USER, ACL_TARGET_ROLE, ACL_TARGET_DEPT}
VALID_ACL_ACCESS_LEVELS = {ACL_ACCESS_VIEWER, ACL_ACCESS_EDITOR}


@dataclass(frozen=True)
class AclSubject:
    user_ids: set[str] = field(default_factory=set)
    role_ids: set[str] = field(default_factory=set)
    dept_id: str = ""
    ancestor_dept_ids: set[str] = field(default_factory=set)

    @property
    def dept_tree_ids(self) -> set[str]:
        return ({self.dept_id} if self.dept_id else set()) | self.ancestor_dept_ids


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _clean_list(value: Any, *, split_commas: bool = False) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                return _clean_list(parsed, split_commas=split_commas)
            except Exception:
                pass
        values = text.split(",") if split_commas else [text]
        return [item.strip() for item in values if item.strip()]
    if isinstance(value, (list, tuple, set)):
        return [_clean_text(item) for item in value if _clean_text(item)]
    return [_clean_text(value)] if _clean_text(value) else []


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


class KnowledgebaseAclService(CommonService):
    model = KnowledgebaseAcl

    @classmethod
    def build_subject(cls, user) -> AclSubject:
        user_ids = {
            value
            for value in (
                _clean_text(getattr(user, "id", "")),
                _clean_text(getattr(user, "ruoyi_user_id", "")),
            )
            if value
        }
        role_ids = set(_clean_list(getattr(user, "ruoyi_roles", [])))
        dept_id = _clean_text(getattr(user, "org_code", ""))
        ancestor_dept_ids = set(_clean_list(getattr(user, "ruoyi_dept_ancestors", []), split_commas=True))
        return AclSubject(
            user_ids=user_ids,
            role_ids=role_ids,
            dept_id=dept_id,
            ancestor_dept_ids=ancestor_dept_ids,
        )

    @classmethod
    def row_matches_subject(cls, row, subject: AclSubject) -> bool:
        target_type = _clean_text(getattr(row, "target_type", "")).lower()
        target_id = _clean_text(getattr(row, "target_id", ""))
        if not target_type or not target_id:
            return False
        if target_type == ACL_TARGET_USER:
            return target_id in subject.user_ids
        if target_type == ACL_TARGET_ROLE:
            return target_id in subject.role_ids
        if target_type == ACL_TARGET_DEPT:
            include_children = bool(getattr(row, "include_children", False))
            return target_id in (subject.dept_tree_ids if include_children else {subject.dept_id})
        return False

    @classmethod
    @DB.connection_context()
    def get_subject_for_user_id(cls, user_id: str) -> AclSubject:
        ok, user = UserService.get_by_id(user_id)
        if not ok or not user:
            return AclSubject()
        return cls.build_subject(user)

    @classmethod
    def _subject_filter(cls, subject: AclSubject):
        filters = []
        if subject.user_ids:
            filters.append((cls.model.target_type == ACL_TARGET_USER) & (cls.model.target_id.in_(list(subject.user_ids))))
        if subject.role_ids:
            filters.append((cls.model.target_type == ACL_TARGET_ROLE) & (cls.model.target_id.in_(list(subject.role_ids))))
        if subject.dept_id:
            filters.append(
                (cls.model.target_type == ACL_TARGET_DEPT)
                & (cls.model.include_children == False)  # noqa: E712
                & (cls.model.target_id == subject.dept_id)
            )
        if subject.dept_tree_ids:
            filters.append(
                (cls.model.target_type == ACL_TARGET_DEPT)
                & (cls.model.include_children == True)  # noqa: E712
                & (cls.model.target_id.in_(list(subject.dept_tree_ids)))
            )
        if not filters:
            return None
        return reduce(lambda left, right: left | right, filters)

    @classmethod
    @DB.connection_context()
    def accessible_kb_id_query(cls, user_id: str):
        subject_filter = cls._subject_filter(cls.get_subject_for_user_id(user_id))
        if subject_filter is None:
            return None
        return cls.model.select(cls.model.kb_id).where(
            (cls.model.access_level.in_(VALID_ACL_ACCESS_LEVELS)) & subject_filter
        )

    @classmethod
    def normalize_target_scope(cls, target_type: str | None, target_id: str | None) -> tuple[str | None, str | None]:
        target_type = _clean_text(target_type).lower()
        target_id = _clean_text(target_id)
        if bool(target_type) != bool(target_id):
            raise ValueError("acl_target_type and acl_target_id must be provided together")
        if not target_type and not target_id:
            return None, None
        if target_type not in VALID_ACL_TARGET_TYPES:
            raise ValueError(f"Invalid ACL target_type: {target_type}")
        return target_type, target_id

    @classmethod
    def target_kb_id_query(cls, target_type: str, target_id: str):
        target_type, target_id = cls.normalize_target_scope(target_type, target_id)
        return cls.model.select(cls.model.kb_id).where(
            (cls.model.target_type == target_type)
            & (cls.model.target_id == target_id)
            & (cls.model.access_level.in_(VALID_ACL_ACCESS_LEVELS))
        )

    @classmethod
    def shared_out_kb_id_query(cls, owner_user_id: str):
        return cls.model.select(cls.model.kb_id).where(
            (cls.model.created_by == owner_user_id)
            & (cls.model.access_level.in_(VALID_ACL_ACCESS_LEVELS))
        )

    @classmethod
    def shared_kb_id_query(cls):
        return cls.model.select(cls.model.kb_id).where(cls.model.access_level.in_(VALID_ACL_ACCESS_LEVELS))

    @classmethod
    @DB.connection_context()
    def has_view_access(cls, kb_id: str, user_id: str) -> bool:
        subject_filter = cls._subject_filter(cls.get_subject_for_user_id(user_id))
        if subject_filter is None:
            return False
        return cls.model.select(cls.model.id).where(
            (cls.model.kb_id == kb_id)
            & (cls.model.access_level.in_(VALID_ACL_ACCESS_LEVELS))
            & subject_filter
        ).count() > 0

    @classmethod
    @DB.connection_context()
    def has_edit_access(cls, kb_id: str, user_id: str) -> bool:
        subject_filter = cls._subject_filter(cls.get_subject_for_user_id(user_id))
        if subject_filter is None:
            return False
        return cls.model.select(cls.model.id).where(
            (cls.model.kb_id == kb_id)
            & (cls.model.access_level == ACL_ACCESS_EDITOR)
            & subject_filter
        ).count() > 0

    @classmethod
    @DB.connection_context()
    def get_effective_access_level(cls, kb_id: str, user_id: str) -> str | None:
        subject_filter = cls._subject_filter(cls.get_subject_for_user_id(user_id))
        if subject_filter is None:
            return None
        levels = {
            row.access_level
            for row in cls.model.select(cls.model.access_level).where(
                (cls.model.kb_id == kb_id)
                & (cls.model.access_level.in_(VALID_ACL_ACCESS_LEVELS))
                & subject_filter
            )
        }
        if ACL_ACCESS_EDITOR in levels:
            return ACL_ACCESS_EDITOR
        if ACL_ACCESS_VIEWER in levels:
            return ACL_ACCESS_VIEWER
        return None

    @classmethod
    @DB.connection_context()
    def get_effective_access_details_for_kbs(cls, kb_ids: list[str], user) -> dict[str, dict[str, str]]:
        """Resolve ACL level and share description for a page of datasets in one query."""
        kb_ids = list(dict.fromkeys(_clean_text(kb_id) for kb_id in kb_ids if _clean_text(kb_id)))
        if not kb_ids or not user:
            return {}

        subject = cls.build_subject(user)
        subject_filter = cls._subject_filter(subject)
        if subject_filter is None:
            return {}

        rows_by_kb: dict[str, list[Any]] = {}
        rows = cls.model.select().where(
            (cls.model.kb_id.in_(kb_ids))
            & (cls.model.access_level.in_(VALID_ACL_ACCESS_LEVELS))
            & subject_filter
        ).order_by(cls.model.create_time.asc())
        for row in rows:
            rows_by_kb.setdefault(_clean_text(getattr(row, "kb_id", "")), []).append(row)

        details: dict[str, dict[str, str]] = {}
        for kb_id, kb_rows in rows_by_kb.items():
            levels = {_clean_text(getattr(row, "access_level", "")) for row in kb_rows}
            access_level = ACL_ACCESS_EDITOR if ACL_ACCESS_EDITOR in levels else ACL_ACCESS_VIEWER
            ordered_rows = sorted(
                kb_rows,
                key=lambda row: 0
                if _clean_text(getattr(row, "target_type", "")).lower() == ACL_TARGET_USER
                and _clean_text(getattr(row, "target_id", "")) in subject.user_ids
                else 1,
            )
            share_description = next(
                (
                    description
                    for row in ordered_rows
                    if (description := _clean_text(getattr(row, "share_description", "")))
                ),
                "",
            )
            details[kb_id] = {
                "access_level": access_level,
                "share_description": share_description,
            }
        return details

    @classmethod
    @DB.connection_context()
    def get_effective_share_description(cls, kb_id: str, user_id: str) -> str:
        subject = cls.get_subject_for_user_id(user_id)
        subject_filter = cls._subject_filter(subject)
        if subject_filter is None:
            return ""
        rows = list(
            cls.model.select().where(
                (cls.model.kb_id == kb_id)
                & (cls.model.access_level.in_(VALID_ACL_ACCESS_LEVELS))
                & subject_filter
            ).order_by(cls.model.create_time.asc())
        )
        rows.sort(
            key=lambda row: 0
            if _clean_text(getattr(row, "target_type", "")).lower() == ACL_TARGET_USER
            and _clean_text(getattr(row, "target_id", "")) in subject.user_ids
            else 1
        )
        for row in rows:
            description = _clean_text(getattr(row, "share_description", ""))
            if description:
                return description
        return ""

    @classmethod
    @DB.connection_context()
    def list_by_kb_id(cls, kb_id: str) -> list[dict[str, Any]]:
        rows = cls.model.select().where(cls.model.kb_id == kb_id).order_by(cls.model.create_time.asc())
        row_list = list(rows)
        acl_ids = [row.id for row in row_list]
        doc_ids_by_acl_id: dict[str, list[str]] = {}
        if acl_ids:
            scope_rows = (
                KnowledgebaseAclDocument.select()
                .where(KnowledgebaseAclDocument.acl_id.in_(acl_ids))
                .order_by(KnowledgebaseAclDocument.create_time.asc())
            )
            for scope_row in scope_rows:
                doc_ids_by_acl_id.setdefault(scope_row.acl_id, []).append(scope_row.document_id)

        items = []
        for row in row_list:
            item = row.to_dict()
            document_ids = doc_ids_by_acl_id.get(row.id, [])
            item["document_ids"] = document_ids
            item["file_scope"] = "selected" if document_ids else "all"
            items.append(item)
        return items

    @classmethod
    @DB.connection_context()
    def delete_by_kb_id(cls, kb_id: str):
        with DB.atomic():
            KnowledgebaseAclDocument.delete().where(KnowledgebaseAclDocument.kb_id == kb_id).execute()
            return cls.model.delete().where(cls.model.kb_id == kb_id).execute()

    @classmethod
    def normalize_document_ids(cls, item: dict[str, Any] | None) -> list[str]:
        if not item:
            return []
        file_scope = _clean_text(item.get("file_scope") or item.get("fileScope")).lower()
        if file_scope == "all":
            return []
        raw_value = None
        for key in ("document_ids", "documentIds", "doc_ids", "docIds"):
            if key in item:
                raw_value = item.get(key)
                break

        document_ids = []
        seen = set()
        for doc_id in _clean_list(raw_value):
            if doc_id in seen:
                continue
            seen.add(doc_id)
            document_ids.append(doc_id)
        return document_ids

    @classmethod
    def merge_allowed_doc_ids(cls, allowed_doc_ids: list[str] | None, requested_doc_ids: list[str] | None) -> list[str] | None:
        requested = _clean_list(requested_doc_ids)
        if allowed_doc_ids is None:
            return requested if requested_doc_ids is not None else None

        allowed = cls._dedupe_doc_ids(allowed_doc_ids)
        if not allowed:
            return [NO_DOCUMENT_MATCH_SENTINEL]
        if not requested:
            return allowed

        allowed_set = set(allowed)
        merged = [doc_id for doc_id in requested if doc_id in allowed_set]
        return merged or [NO_DOCUMENT_MATCH_SENTINEL]

    @classmethod
    def _dedupe_doc_ids(cls, doc_ids: list[str]) -> list[str]:
        result = []
        seen = set()
        for doc_id in _clean_list(doc_ids):
            if doc_id in seen:
                continue
            seen.add(doc_id)
            result.append(doc_id)
        return result

    @classmethod
    @DB.connection_context()
    def get_document_ids_for_kbs(cls, kb_ids: list[str]) -> list[str]:
        kb_ids = _clean_list(kb_ids)
        if not kb_ids:
            return []
        rows = Document.select(Document.id).where(Document.kb_id.in_(kb_ids))
        return [row.id for row in rows]

    @classmethod
    def normalize_item(cls, item: dict[str, Any], *, kb_id: str, created_by: str) -> dict[str, Any]:
        target_type = _clean_text(item.get("target_type") or item.get("targetType")).lower()
        if target_type not in VALID_ACL_TARGET_TYPES:
            raise ValueError(f"Invalid ACL target_type: {target_type}")
        target_id = _clean_text(item.get("target_id") or item.get("targetId") or item.get("id"))
        if not target_id:
            raise ValueError("ACL target_id is required")
        access_level = _clean_text(item.get("access_level") or item.get("accessLevel") or ACL_ACCESS_VIEWER).lower()
        if access_level not in VALID_ACL_ACCESS_LEVELS:
            raise ValueError(f"Invalid ACL access_level: {access_level}")
        return {
            "id": item.get("id") or get_uuid(),
            "kb_id": kb_id,
            "target_type": target_type,
            "target_id": target_id,
            "target_name": _clean_text(item.get("target_name") or item.get("targetName") or item.get("label"))[:128] or None,
            "include_children": _to_bool(item.get("include_children", item.get("includeChildren"))) if target_type == ACL_TARGET_DEPT else False,
            "access_level": access_level,
            "share_description": _clean_text(
                item.get("share_description") or item.get("shareDescription")
            )[:500],
            "created_by": created_by,
        }

    @classmethod
    @DB.connection_context()
    def replace_by_kb_id(cls, kb_id: str, items: list[dict[str, Any]], created_by: str) -> list[dict[str, Any]]:
        normalized = []
        document_scopes = []
        seen_targets: set[tuple[str, str, bool]] = set()
        for item in items or []:
            normalized_item = cls.normalize_item(item, kb_id=kb_id, created_by=created_by)
            target_key = (
                normalized_item["target_type"],
                normalized_item["target_id"],
                bool(normalized_item["include_children"]),
            )
            if target_key in seen_targets:
                raise ValueError(
                    f"分享对象重复：{normalized_item['target_name'] or normalized_item['target_id']}"
                )
            seen_targets.add(target_key)
            normalized.append(normalized_item)
            document_ids = cls.normalize_document_ids(item) if normalized_item["access_level"] == ACL_ACCESS_VIEWER else []
            for document_id in document_ids:
                document_scopes.append(
                    {
                        "id": get_uuid(),
                        "acl_id": normalized_item["id"],
                        "kb_id": kb_id,
                        "document_id": document_id,
                        "created_by": created_by,
                    }
                )
        with DB.atomic():
            KnowledgebaseAclDocument.delete().where(KnowledgebaseAclDocument.kb_id == kb_id).execute()
            cls.model.delete().where(cls.model.kb_id == kb_id).execute()
            if normalized:
                cls.model.insert_many(normalized).execute()
            if document_scopes:
                KnowledgebaseAclDocument.insert_many(document_scopes).execute()
        return cls.list_by_kb_id(kb_id)

    @classmethod
    @DB.connection_context()
    def get_allowed_doc_ids_for_user(cls, kb_id: str, user_id: str) -> list[str] | None:
        subject_filter = cls._subject_filter(cls.get_subject_for_user_id(user_id))
        if subject_filter is None:
            return None

        acl_rows = list(
            cls.model.select().where(
                (cls.model.kb_id == kb_id)
                & (cls.model.access_level.in_(VALID_ACL_ACCESS_LEVELS))
                & subject_filter
            )
        )
        if not acl_rows:
            return None

        acl_ids = [row.id for row in acl_rows]
        scope_rows = KnowledgebaseAclDocument.select().where(KnowledgebaseAclDocument.acl_id.in_(acl_ids))
        doc_ids_by_acl_id: dict[str, list[str]] = {}
        for scope_row in scope_rows:
            doc_ids_by_acl_id.setdefault(scope_row.acl_id, []).append(scope_row.document_id)

        allowed_doc_ids = []
        for acl_row in acl_rows:
            if acl_row.access_level == ACL_ACCESS_EDITOR:
                return None
            document_ids = doc_ids_by_acl_id.get(acl_row.id)
            if not document_ids:
                return None
            allowed_doc_ids.extend(document_ids)
        return cls._dedupe_doc_ids(allowed_doc_ids)

    @classmethod
    def get_allowed_doc_ids_for_kbs(cls, kb_ids: list[str], user_id: str) -> list[str] | None:
        kb_ids = _clean_list(kb_ids)
        if not kb_ids:
            return None

        allowed_doc_ids = []
        unrestricted_kb_ids = []
        for kb_id in kb_ids:
            kb_allowed_doc_ids = cls.get_allowed_doc_ids_for_user(kb_id, user_id)
            if kb_allowed_doc_ids is None:
                unrestricted_kb_ids.append(kb_id)
            else:
                allowed_doc_ids.extend(kb_allowed_doc_ids)

        if len(unrestricted_kb_ids) == len(kb_ids):
            return None
        if unrestricted_kb_ids:
            allowed_doc_ids = cls.get_document_ids_for_kbs(unrestricted_kb_ids) + allowed_doc_ids
        return cls._dedupe_doc_ids(allowed_doc_ids)
