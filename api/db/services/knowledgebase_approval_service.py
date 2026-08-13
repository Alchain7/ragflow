#
#  Copyright 2026 The InfiniFlow Authors. All Rights Reserved.
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
"""Knowledgebase approval policy, scope matching, and decision persistence."""

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from api.db.db_models import (
    DB,
    Document,
    Knowledgebase,
    KnowledgebaseApprovalRequest,
    KnowledgebaseApprovalReviewer,
    KnowledgebaseApprovalScope,
    User,
)
from api.db.services.common_service import CommonService
from common.constants import TaskStatus
from common.misc_utils import get_uuid
from common.time_utils import datetime_format

LOGGER = logging.getLogger(__name__)


APPROVAL_MANAGE_PERMISSION = "ragflow:knowledge:approval:manage"
APPROVAL_REVIEW_PERMISSION = "ragflow:knowledge:approval:review"
CITYWIDE_APPROVAL_ROLE_KEYS = {"admin", "superadmin", "super-admin", "city-leader"}
RESOURCE_DATASET = "dataset"
RESOURCE_DOCUMENT = "document"
PENDING = "pending"
APPROVED = "approved"
REJECTED = "rejected"
WITHDRAWN = "withdrawn"


def _list_department_ids(
    department_id: str,
    include_children: bool,
    token: str | None = None,
) -> list[str]:
    """Load the RuoYi directory lazily to avoid API registration cycles."""
    from api.apps.services.ruoyi_directory_service import list_department_ids

    return list_department_ids(
        department_id,
        include_children=include_children,
        token=token,
    )


class KnowledgebaseApprovalReviewerService(CommonService):
    model = KnowledgebaseApprovalReviewer


class KnowledgebaseApprovalScopeService(CommonService):
    model = KnowledgebaseApprovalScope


class KnowledgebaseApprovalRequestService(CommonService):
    model = KnowledgebaseApprovalRequest


class KnowledgebaseApprovalService:
    """Keeps approval policy separate from dataset sharing and parser state."""

    @staticmethod
    def has_config_permission(user) -> bool:
        if bool(getattr(user, "is_superuser", False)):
            return True
        roles = {str(role).strip().lower() for role in (getattr(user, "ruoyi_roles", None) or []) if str(role).strip()}
        if {"admin", "superadmin", "super-admin"}.intersection(roles):
            return True
        permissions = set(getattr(user, "ruoyi_permissions", None) or [])
        return "*:*:*" in permissions or APPROVAL_MANAGE_PERMISSION in permissions

    @staticmethod
    def has_review_permission(user) -> bool:
        permissions = set(getattr(user, "ruoyi_permissions", None) or [])
        return APPROVAL_REVIEW_PERMISSION in permissions or KnowledgebaseApprovalService.has_config_permission(user) or KnowledgebaseApprovalService._reviewer_for_user(user) is not None

    @staticmethod
    def default_tab(user) -> str:
        if KnowledgebaseApprovalService.has_config_permission(user):
            return "configuration"
        if KnowledgebaseApprovalService.has_review_permission(user):
            return "pending"
        return "submitted"

    @staticmethod
    def has_citywide_configuration_scope(user) -> bool:
        if bool(getattr(user, "is_superuser", False)):
            return True
        roles = {str(role).strip().lower() for role in (getattr(user, "ruoyi_roles", None) or []) if str(role).strip()}
        permissions = {str(permission).strip().lower() for permission in (getattr(user, "ruoyi_permissions", None) or []) if str(permission).strip()}
        return bool(CITYWIDE_APPROVAL_ROLE_KEYS.intersection(roles)) or "*:*:*" in permissions

    @staticmethod
    def _department_tree_ids(nodes: list[dict[str, Any]]) -> list[str]:
        result = []
        stack = list(reversed(nodes))
        while stack:
            node = stack.pop()
            department_id = str(node.get("id") or "").strip()
            if department_id:
                result.append(department_id)
            children = node.get("children")
            if isinstance(children, list):
                stack.extend(reversed(children))
        return list(dict.fromkeys(result))

    @staticmethod
    def _configuration_department_ids(user, token: str | None = None) -> list[str]:
        if not KnowledgebaseApprovalService.has_config_permission(user):
            return []
        if KnowledgebaseApprovalService.has_citywide_configuration_scope(user):
            from api.apps.services.ruoyi_directory_service import list_department_tree

            department_ids = KnowledgebaseApprovalService._department_tree_ids(list_department_tree(token))
            if not department_ids:
                raise ValueError("无法加载全市组织架构，暂不能维护审批配置")
            return department_ids
        department_id = str(getattr(user, "org_code", "") or "").strip()
        if not department_id:
            raise ValueError("当前审批配置管理员未绑定部门，无法维护审批配置")
        return list(dict.fromkeys(_list_department_ids(department_id, True, token)))

    @staticmethod
    def _configuration_department_tree(user, token: str | None = None) -> list[dict[str, Any]]:
        from api.apps.services.ruoyi_directory_service import list_department_tree

        department_id = str(getattr(user, "org_code", "") or "").strip()
        allowed_ids = set(KnowledgebaseApprovalService._configuration_department_ids(user, token))

        def find_subtree(nodes: list[dict[str, Any]]) -> dict[str, Any] | None:
            for node in nodes:
                if str(node.get("id") or "").strip() == department_id:
                    return node
                children = node.get("children")
                if isinstance(children, list):
                    matched = find_subtree(children)
                    if matched:
                        return matched
            return None

        tree = list_department_tree(token)
        if KnowledgebaseApprovalService.has_citywide_configuration_scope(user):
            return tree
        subtree = find_subtree(tree)
        if subtree:
            return [subtree]

        # Keep the configuration page usable when only the user's synchronized
        # department is available and the remote directory is temporarily down.
        return (
            [
                {
                    "id": department_id,
                    "label": str(getattr(user, "org_name", "") or department_id),
                    "parent_id": "",
                    "children": [],
                    "raw": {"deptId": department_id},
                }
            ]
            if department_id in allowed_ids
            else []
        )

    @staticmethod
    def _configuration_users(user, token: str | None = None) -> list[dict[str, Any]]:
        from api.apps.services.ruoyi_directory_service import search_share_options

        allowed_ids = set(KnowledgebaseApprovalService._configuration_department_ids(user, token))
        users_by_id: dict[str, dict[str, Any]] = {}

        def add_option(option: Mapping[str, Any]) -> None:
            ruoyi_user_id = str(option.get("id") or "").strip()
            department_id = str(option.get("department_id") or "").strip()
            if not ruoyi_user_id or department_id not in allowed_ids:
                return
            users_by_id[ruoyi_user_id] = dict(option)

        if token:
            try:
                page = 1
                page_size = 100
                while True:
                    result = search_share_options("user", token, "", page, page_size)
                    items = result.get("items") or []
                    for item in items:
                        if isinstance(item, Mapping):
                            add_option(item)
                    total = int(result.get("total") or len(items))
                    if not items or page * page_size >= total:
                        break
                    page += 1
            except Exception as exc:
                LOGGER.warning(
                    "无法从 RuoYi 加载审批配置人员，使用本地已同步用户回退: %s",
                    exc,
                )

        for local_user in User.select():
            department_id = str(getattr(local_user, "org_code", "") or "").strip()
            ruoyi_user_id = str(getattr(local_user, "ruoyi_user_id", "") or "").strip()
            if not ruoyi_user_id or department_id not in allowed_ids:
                continue
            if ruoyi_user_id in users_by_id:
                continue
            name = str(getattr(local_user, "nickname", "") or getattr(local_user, "name", "") or ruoyi_user_id)
            users_by_id[ruoyi_user_id] = {
                "type": "user",
                "id": ruoyi_user_id,
                "label": name,
                "description": str(getattr(local_user, "name", "") or ""),
                "department_id": department_id,
                "department_name": str(getattr(local_user, "org_name", "") or ""),
                "raw": {
                    "ragflow_user_id": str(getattr(local_user, "id", "") or ""),
                    "ruoyi_user_id": ruoyi_user_id,
                    "org_code": department_id,
                    "org_name": str(getattr(local_user, "org_name", "") or ""),
                },
            }

        return sorted(
            users_by_id.values(),
            key=lambda item: (
                str(item.get("department_name") or ""),
                str(item.get("label") or ""),
                str(item.get("id") or ""),
            ),
        )

    @staticmethod
    def get_configuration_directory(user, token: str | None = None) -> dict[str, Any]:
        department_ids = KnowledgebaseApprovalService._configuration_department_ids(user, token)
        return {
            "department_items": KnowledgebaseApprovalService._configuration_department_tree(user, token),
            "user_items": KnowledgebaseApprovalService._configuration_users(user, token),
            "managed_department_ids": department_ids,
        }

    @staticmethod
    def _reviewer_for_user(user):
        ruoyi_user_id = str(getattr(user, "ruoyi_user_id", "") or "")
        if not ruoyi_user_id:
            return None
        reviewer = KnowledgebaseApprovalReviewer.get_or_none(
            (KnowledgebaseApprovalReviewer.reviewer_ruoyi_user_id == ruoyi_user_id) & (KnowledgebaseApprovalReviewer.enabled == True)  # noqa: E712
        )
        if reviewer and reviewer.reviewer_user_id != getattr(user, "id", None):
            KnowledgebaseApprovalReviewerService.update_by_id(reviewer.id, {"reviewer_user_id": user.id})
            reviewer.reviewer_user_id = user.id
        return reviewer

    @staticmethod
    def _department_matches_scope(reviewer, department_id: str, token: str | None = None) -> bool:
        if not department_id:
            return False
        scopes = list(KnowledgebaseApprovalScope.select().where(KnowledgebaseApprovalScope.reviewer_id == reviewer.id))
        if not bool(getattr(reviewer, "explicit_scopes", False)):
            ok, reviewer_user = UserService.get_by_id(reviewer.reviewer_user_id) if reviewer.reviewer_user_id else (False, None)
            if not ok or not reviewer_user:
                reviewer_user = User.get_or_none(User.ruoyi_user_id == reviewer.reviewer_ruoyi_user_id)
            if reviewer_user and reviewer_user.org_code == department_id:
                return True

        for scope in scopes:
            valid_departments = _list_department_ids(
                scope.department_id,
                include_children=bool(scope.include_children),
                token=token,
            )
            if department_id in valid_departments:
                return True
        return False

    @staticmethod
    def can_review_department(user, department_id: str, token: str | None = None) -> bool:
        reviewer = KnowledgebaseApprovalService._reviewer_for_user(user)
        if not reviewer:
            return False
        return KnowledgebaseApprovalService._department_matches_scope(reviewer, str(department_id or ""), token)

    @staticmethod
    def _reviewable_department_ids(user, token: str | None = None) -> list[str]:
        reviewer = KnowledgebaseApprovalService._reviewer_for_user(user)
        if not reviewer:
            return []

        department_ids = []
        if not bool(getattr(reviewer, "explicit_scopes", False)):
            own_department_id = str(getattr(user, "org_code", "") or "").strip()
            if not own_department_id:
                ok, reviewer_user = (
                    UserService.get_by_id(reviewer.reviewer_user_id)
                    if reviewer.reviewer_user_id
                    else (False, None)
                )
                if not ok or not reviewer_user:
                    reviewer_user = User.get_or_none(
                        User.ruoyi_user_id == reviewer.reviewer_ruoyi_user_id
                    )
                own_department_id = str(
                    getattr(reviewer_user, "org_code", "") or ""
                ).strip()
            if own_department_id:
                department_ids.append(own_department_id)

        scopes = KnowledgebaseApprovalScope.select().where(
            KnowledgebaseApprovalScope.reviewer_id == reviewer.id
        )
        for scope in scopes:
            department_ids.extend(
                _list_department_ids(
                    scope.department_id,
                    include_children=bool(scope.include_children),
                    token=token,
                )
            )
        return list(dict.fromkeys(department_ids))

    @staticmethod
    def pending_count(user, token: str | None = None) -> int:
        department_ids = KnowledgebaseApprovalService._reviewable_department_ids(
            user,
            token,
        )
        if not department_ids:
            return 0
        return (
            KnowledgebaseApprovalRequest.select()
            .where(
                (KnowledgebaseApprovalRequest.status == PENDING)
                & (KnowledgebaseApprovalRequest.department_id.in_(department_ids))
            )
            .count()
        )

    @staticmethod
    def has_reviewer_for_department(department_id: str, token: str | None = None) -> bool:
        return bool(
            KnowledgebaseApprovalService.list_reviewers_for_department(
                department_id,
                token,
            )
        )

    @staticmethod
    @DB.connection_context()
    def list_reviewers_for_departments(
        department_ids: list[str],
        token: str | None = None,
    ) -> dict[str, list[dict]]:
        """Resolve reviewers for several departments without per-dataset queries."""
        department_ids = list(
            dict.fromkeys(
                str(department_id or "").strip()
                for department_id in department_ids
                if str(department_id or "").strip()
            )
        )
        results: dict[str, list[dict]] = {department_id: [] for department_id in department_ids}
        if not department_ids:
            return results

        reviewers = list(
            KnowledgebaseApprovalReviewer.select().where(
                KnowledgebaseApprovalReviewer.enabled == True  # noqa: E712
            )
        )
        if not reviewers:
            return results

        reviewer_ids = [str(reviewer.id) for reviewer in reviewers]
        scopes_by_reviewer: dict[str, list] = {reviewer_id: [] for reviewer_id in reviewer_ids}
        scopes = KnowledgebaseApprovalScope.select().where(
            KnowledgebaseApprovalScope.reviewer_id.in_(reviewer_ids)
        )
        for scope in scopes:
            scopes_by_reviewer.setdefault(str(scope.reviewer_id), []).append(scope)

        local_user_ids = [
            str(reviewer.reviewer_user_id)
            for reviewer in reviewers
            if reviewer.reviewer_user_id
        ]
        ruoyi_user_ids = [
            str(reviewer.reviewer_ruoyi_user_id)
            for reviewer in reviewers
            if reviewer.reviewer_ruoyi_user_id
        ]
        if local_user_ids:
            user_filter = User.id.in_(local_user_ids)
            if ruoyi_user_ids:
                user_filter = user_filter | User.ruoyi_user_id.in_(ruoyi_user_ids)
        else:
            user_filter = User.ruoyi_user_id.in_(ruoyi_user_ids)
        users = list(User.select().where(user_filter)) if local_user_ids or ruoyi_user_ids else []
        users_by_id = {str(user.id): user for user in users}
        users_by_ruoyi_id = {
            str(user.ruoyi_user_id): user
            for user in users
            if getattr(user, "ruoyi_user_id", None)
        }

        expanded_scope_cache: dict[tuple[str, bool], set[str]] = {}
        seen_by_department: dict[str, set[str]] = {department_id: set() for department_id in department_ids}
        for reviewer in reviewers:
            reviewer_user = users_by_id.get(str(reviewer.reviewer_user_id or ""))
            if not reviewer_user:
                reviewer_user = users_by_ruoyi_id.get(str(reviewer.reviewer_ruoyi_user_id or ""))

            valid_department_ids: set[str] = set()
            if not bool(getattr(reviewer, "explicit_scopes", False)):
                own_department_id = str(getattr(reviewer_user, "org_code", "") or "").strip()
                if own_department_id:
                    valid_department_ids.add(own_department_id)

            for scope in scopes_by_reviewer.get(str(reviewer.id), []):
                scope_key = (
                    str(scope.department_id or "").strip(),
                    bool(scope.include_children),
                )
                if scope_key not in expanded_scope_cache:
                    expanded_scope_cache[scope_key] = set(
                        _list_department_ids(
                            scope_key[0],
                            include_children=scope_key[1],
                            token=token,
                        )
                    )
                valid_department_ids.update(expanded_scope_cache[scope_key])

            target_id = str(reviewer.reviewer_ruoyi_user_id or reviewer.reviewer_user_id or reviewer.id)
            reviewer_data = {
                "id": reviewer.id,
                "user_id": reviewer.reviewer_user_id,
                "ruoyi_user_id": reviewer.reviewer_ruoyi_user_id,
                "name": reviewer.reviewer_name
                or getattr(reviewer_user, "name", "")
                or getattr(reviewer_user, "nickname", "")
                or target_id,
            }
            for department_id in department_ids:
                if department_id not in valid_department_ids or target_id in seen_by_department[department_id]:
                    continue
                seen_by_department[department_id].add(target_id)
                results[department_id].append(reviewer_data)
        return results

    @staticmethod
    def list_reviewers_for_department(
        department_id: str,
        token: str | None = None,
    ) -> list[dict]:
        if not department_id:
            return []
        results = []
        seen = set()
        reviewers = KnowledgebaseApprovalReviewer.select().where(
            KnowledgebaseApprovalReviewer.enabled == True  # noqa: E712
        )
        for reviewer in reviewers:
            if not KnowledgebaseApprovalService._department_matches_scope(
                reviewer,
                str(department_id),
                token,
            ):
                continue
            target_id = str(reviewer.reviewer_ruoyi_user_id or reviewer.reviewer_user_id or reviewer.id)
            if target_id in seen:
                continue
            seen.add(target_id)
            user = User.get_or_none(User.id == reviewer.reviewer_user_id) if reviewer.reviewer_user_id else None
            if not user:
                user = User.get_or_none(User.ruoyi_user_id == reviewer.reviewer_ruoyi_user_id)
            results.append(
                {
                    "id": reviewer.id,
                    "user_id": reviewer.reviewer_user_id,
                    "ruoyi_user_id": reviewer.reviewer_ruoyi_user_id,
                    "name": reviewer.reviewer_name or getattr(user, "name", "") or getattr(user, "nickname", "") or target_id,
                }
            )
        return results

    @staticmethod
    def _resource_info(resource_type: str, resource_id: str):
        if resource_type == RESOURCE_DATASET:
            ok, resource = KnowledgebaseService.get_by_id(resource_id)
            if not ok:
                return None, None
            return resource, resource.id
        if resource_type == RESOURCE_DOCUMENT:
            ok, resource = DocumentService.get_by_id(resource_id)
            if not ok:
                return None, None
            return resource, resource.kb_id
        raise ValueError("resource_type must be dataset or document")

    @staticmethod
    @DB.connection_context()
    def submit(resource_type: str, resource_id: str, submitter, token: str | None = None):
        resource, kb_id = KnowledgebaseApprovalService._resource_info(resource_type, resource_id)
        if not resource:
            raise ValueError("Approval resource was not found")
        department_id = str(getattr(resource, "department_id", "") or getattr(submitter, "org_code", "") or "")
        department_name = str(getattr(resource, "department_name", "") or getattr(submitter, "org_name", "") or "")
        if not KnowledgebaseApprovalService.has_reviewer_for_department(department_id, token):
            raise ValueError("当前部门未配置知识库审批人，无法提交审批")

        latest = (
            KnowledgebaseApprovalRequest.select()
            .where((KnowledgebaseApprovalRequest.resource_type == resource_type) & (KnowledgebaseApprovalRequest.resource_id == resource_id))
            .order_by(KnowledgebaseApprovalRequest.submission_no.desc())
            .first()
        )
        request_id = get_uuid()
        KnowledgebaseApprovalRequestService.insert(
            id=request_id,
            resource_type=resource_type,
            resource_id=resource_id,
            kb_id=kb_id,
            tenant_id=getattr(resource, "tenant_id", "") or getattr(submitter, "id", ""),
            submitter_user_id=getattr(submitter, "id", ""),
            submitter_ruoyi_user_id=getattr(submitter, "ruoyi_user_id", ""),
            submitter_name=getattr(submitter, "name", "") or getattr(submitter, "nickname", ""),
            department_id=department_id,
            department_name=department_name,
            status=PENDING,
            submission_no=(latest.submission_no + 1) if latest else 1,
        )
        request = KnowledgebaseApprovalRequest.get_by_id(request_id)
        update = {"approval_status": PENDING, "approval_request_id": request.id}
        if resource_type == RESOURCE_DATASET:
            KnowledgebaseService.update_by_id(resource_id, update)
        else:
            DocumentService.update_by_id(resource_id, update)
        return request

    @staticmethod
    @DB.connection_context()
    def submit_dataset(dataset_id: str, submitter, token: str | None = None):
        return KnowledgebaseApprovalService.submit(RESOURCE_DATASET, dataset_id, submitter, token)

    @staticmethod
    @DB.connection_context()
    def submit_document(document_id: str, submitter, token: str | None = None):
        return KnowledgebaseApprovalService.submit(RESOURCE_DOCUMENT, document_id, submitter, token)

    @staticmethod
    def dataset_is_approved(dataset_id: str) -> bool:
        kb = Knowledgebase.get_or_none(Knowledgebase.id == dataset_id)
        return bool(kb and kb.approval_status == APPROVED)

    @staticmethod
    def document_is_approved(document_id: str) -> bool:
        document = Document.get_or_none(Document.id == document_id)
        return bool(document and document.approval_status == APPROVED)

    @staticmethod
    def can_read_document(user, document_id: str, token: str | None = None) -> bool:
        ok, document = DocumentService.get_by_id(document_id)
        if not ok:
            return False
        if document.created_by == getattr(user, "id", None):
            return True
        request = (
            KnowledgebaseApprovalRequest.select()
            .where((KnowledgebaseApprovalRequest.resource_type == RESOURCE_DOCUMENT) & (KnowledgebaseApprovalRequest.resource_id == document_id))
            .order_by(KnowledgebaseApprovalRequest.submission_no.desc())
            .first()
        )
        return bool(request and KnowledgebaseApprovalService.can_review_department(user, request.department_id, token))

    @staticmethod
    def can_read_dataset(user, dataset_id: str, token: str | None = None) -> bool:
        """Allow reviewers to open a dataset only for their scoped approval files."""
        dataset = Knowledgebase.get_or_none(Knowledgebase.id == dataset_id)
        if not dataset:
            return False
        request = (
            KnowledgebaseApprovalRequest.select()
            .where((KnowledgebaseApprovalRequest.resource_type == RESOURCE_DATASET) & (KnowledgebaseApprovalRequest.resource_id == dataset_id))
            .order_by(KnowledgebaseApprovalRequest.submission_no.desc())
            .first()
        )
        if request and KnowledgebaseApprovalService.can_review_department(user, request.department_id, token):
            return True
        return any(KnowledgebaseApprovalService.can_read_document(user, document.id, token) for document in Document.select(Document.id).where(Document.kb_id == dataset_id))

    @staticmethod
    def _filter_request_query(
        query,
        status: str | None = None,
        resource_type: str | None = None,
        keyword: str | None = None,
        department_id: str | None = None,
        include_children: bool = False,
        created_from: int | None = None,
        created_to: int | None = None,
        token: str | None = None,
    ):
        if status:
            query = query.where(KnowledgebaseApprovalRequest.status == status)
        if resource_type:
            query = query.where(KnowledgebaseApprovalRequest.resource_type == resource_type)
        if department_id:
            department_ids = _list_department_ids(
                department_id,
                include_children=include_children,
                token=token,
            )
            query = query.where(KnowledgebaseApprovalRequest.department_id.in_(department_ids or [department_id]))
        if created_from is not None:
            query = query.where(KnowledgebaseApprovalRequest.create_time >= created_from)
        if created_to is not None:
            query = query.where(KnowledgebaseApprovalRequest.create_time <= created_to)
        keyword = str(keyword or "").strip()
        if keyword:
            dataset_ids = Knowledgebase.select(Knowledgebase.id).where(Knowledgebase.name.contains(keyword))
            document_ids = Document.select(Document.id).where(Document.name.contains(keyword))
            query = query.where(
                KnowledgebaseApprovalRequest.submitter_name.contains(keyword)
                | KnowledgebaseApprovalRequest.department_name.contains(keyword)
                | ((KnowledgebaseApprovalRequest.resource_type == RESOURCE_DATASET) & KnowledgebaseApprovalRequest.resource_id.in_(dataset_ids))
                | ((KnowledgebaseApprovalRequest.resource_type == RESOURCE_DOCUMENT) & KnowledgebaseApprovalRequest.resource_id.in_(document_ids))
            )
        return query

    @staticmethod
    def list_requests(
        user,
        status: str | None = None,
        resource_type: str | None = None,
        page: int = 1,
        page_size: int = 30,
        token: str | None = None,
        reviewed_by_me: bool = False,
        keyword: str | None = None,
        department_id: str | None = None,
        include_children: bool = False,
        created_from: int | None = None,
        created_to: int | None = None,
    ):
        if not KnowledgebaseApprovalService.has_review_permission(user):
            return [], 0
        query = KnowledgebaseApprovalService._filter_request_query(
            KnowledgebaseApprovalRequest.select(),
            status=status,
            resource_type=resource_type,
            keyword=keyword,
            department_id=department_id,
            include_children=include_children,
            created_from=created_from,
            created_to=created_to,
            token=token,
        )
        if reviewed_by_me:
            user_id = str(getattr(user, "id", "") or "")
            ruoyi_user_id = str(getattr(user, "ruoyi_user_id", "") or "")
            if not user_id and not ruoyi_user_id:
                return [], 0
            reviewer_filter = None
            if user_id:
                reviewer_filter = KnowledgebaseApprovalRequest.reviewer_user_id == user_id
            if ruoyi_user_id and reviewer_filter is not None:
                reviewer_filter |= KnowledgebaseApprovalRequest.reviewer_ruoyi_user_id == ruoyi_user_id
            elif ruoyi_user_id:
                reviewer_filter = KnowledgebaseApprovalRequest.reviewer_ruoyi_user_id == ruoyi_user_id
            query = query.where(reviewer_filter)
            allowed = list(query.order_by(KnowledgebaseApprovalRequest.create_time.desc()))
        else:
            allowed = [
                approval_request
                for approval_request in query.order_by(KnowledgebaseApprovalRequest.create_time.desc())
                if KnowledgebaseApprovalService.can_review_department(user, approval_request.department_id, token)
            ]
        total = len(allowed)
        begin = max(0, (max(page, 1) - 1) * max(page_size, 1))
        return allowed[begin : begin + page_size], total

    @staticmethod
    def list_submitted_requests(
        user,
        status: str | None = None,
        resource_type: str | None = None,
        page: int = 1,
        page_size: int = 30,
        keyword: str | None = None,
        department_id: str | None = None,
        include_children: bool = False,
        created_from: int | None = None,
        created_to: int | None = None,
        token: str | None = None,
    ):
        query = KnowledgebaseApprovalService._filter_request_query(
            KnowledgebaseApprovalRequest.select().where(KnowledgebaseApprovalRequest.submitter_user_id == getattr(user, "id", "")),
            status=status,
            resource_type=resource_type,
            keyword=keyword,
            department_id=department_id,
            include_children=include_children,
            created_from=created_from,
            created_to=created_to,
            token=token,
        )
        total = query.count()
        requests = list(query.order_by(KnowledgebaseApprovalRequest.create_time.desc()).paginate(max(page, 1), max(page_size, 1)))
        return requests, total

    @staticmethod
    def request_to_dict(request):
        resource_name = ""
        if request.resource_type == RESOURCE_DATASET:
            resource = Knowledgebase.get_or_none(Knowledgebase.id == request.resource_id)
        else:
            resource = Document.get_or_none(Document.id == request.resource_id)
        if resource:
            resource_name = resource.name or ""
        return {
            "id": request.id,
            "resource_type": request.resource_type,
            "resource_id": request.resource_id,
            "resource_name": resource_name,
            "kb_id": request.kb_id,
            "tenant_id": request.tenant_id,
            "submitter_user_id": request.submitter_user_id,
            "submitter_ruoyi_user_id": request.submitter_ruoyi_user_id,
            "submitter_name": request.submitter_name,
            "department_id": request.department_id,
            "department_name": request.department_name,
            "status": request.status,
            "reason": request.reason,
            "reviewer_user_id": request.reviewer_user_id,
            "reviewer_ruoyi_user_id": request.reviewer_ruoyi_user_id,
            "reviewer_name": request.reviewer_name,
            "reviewed_at": request.reviewed_at,
            "submission_no": request.submission_no,
            "create_time": request.create_time,
            "update_time": request.update_time,
        }

    @staticmethod
    @DB.connection_context()
    def decide(request_id: str, user, approved: bool, reason: str = "", token: str | None = None):
        request = KnowledgebaseApprovalRequest.get_or_none(KnowledgebaseApprovalRequest.id == request_id)
        if not request:
            raise ValueError("Approval request was not found")
        if request.status != PENDING:
            raise ValueError("Approval request has already been processed")
        if not KnowledgebaseApprovalService.can_review_department(user, request.department_id, token):
            raise PermissionError("You do not have permission to review this request")
        if not approved and not str(reason or "").strip():
            raise ValueError("驳回审批时必须填写原因")

        status = APPROVED if approved else REJECTED
        update = {
            "status": status,
            "reason": str(reason or "").strip() or None,
            "reviewer_user_id": getattr(user, "id", ""),
            "reviewer_ruoyi_user_id": getattr(user, "ruoyi_user_id", ""),
            "reviewer_name": getattr(user, "name", "") or getattr(user, "nickname", ""),
            "reviewed_at": datetime_format(datetime.now()),
        }
        KnowledgebaseApprovalRequestService.update_by_id(request_id, update)
        resource_update = {"approval_status": status, "approval_request_id": request_id}
        if request.resource_type == RESOURCE_DATASET:
            KnowledgebaseService.update_by_id(request.resource_id, resource_update)
        else:
            DocumentService.update_by_id(request.resource_id, resource_update)
        if approved:
            KnowledgebaseApprovalService._enqueue_approved_documents(request.resource_type, request.resource_id)
        ok, result = KnowledgebaseApprovalRequestService.get_by_id(request_id)
        return result if ok else request

    @staticmethod
    def _enqueue_approved_documents(resource_type: str, resource_id: str) -> None:
        """Queue approved documents only after their parent knowledgebase is usable."""
        if resource_type == RESOURCE_DATASET:
            kb_id = resource_id
        else:
            ok, document = DocumentService.get_by_id(resource_id)
            if not ok:
                return
            kb_id = document.kb_id

        ok, kb = KnowledgebaseService.get_by_id(kb_id)
        if not ok or kb.approval_status != APPROVED:
            return

        documents = Document.select().where((Document.kb_id == kb_id) & (Document.approval_status == APPROVED) & (Document.run == str(TaskStatus.UNSTART.value)))
        table_count_map = {}
        for document in documents:
            try:
                DocumentService.update_by_id(
                    document.id,
                    {"run": str(TaskStatus.RUNNING.value), "progress": 0, "progress_msg": ""},
                )
                payload = document.to_dict()
                payload["run"] = str(TaskStatus.RUNNING.value)
                DocumentService.run(kb.tenant_id, payload, table_count_map)
            except Exception:
                DocumentService.update_by_id(
                    document.id,
                    {"run": str(TaskStatus.UNSTART.value), "progress": 0},
                )

    @staticmethod
    @DB.connection_context()
    def withdraw(request_id: str, user):
        request = KnowledgebaseApprovalRequest.get_or_none(KnowledgebaseApprovalRequest.id == request_id)
        if not request:
            raise ValueError("Approval request was not found")
        if request.status != PENDING:
            raise ValueError("Only pending approval requests can be withdrawn")
        if request.submitter_user_id != getattr(user, "id", None):
            raise PermissionError("Only the submitter can withdraw this request")
        KnowledgebaseApprovalRequestService.update_by_id(request_id, {"status": WITHDRAWN})
        update = {"approval_status": WITHDRAWN}
        if request.resource_type == RESOURCE_DATASET:
            KnowledgebaseService.update_by_id(request.resource_id, update)
        else:
            DocumentService.update_by_id(request.resource_id, update)

    @staticmethod
    @DB.connection_context()
    def resubmit(request_id: str, user, token: str | None = None):
        request = KnowledgebaseApprovalRequest.get_or_none(KnowledgebaseApprovalRequest.id == request_id)
        if not request:
            raise ValueError("Approval request was not found")
        if request.submitter_user_id != getattr(user, "id", None):
            raise PermissionError("Only the submitter can resubmit this request")
        if request.status not in {REJECTED, WITHDRAWN}:
            raise ValueError("Only rejected or withdrawn approval requests can be resubmitted")
        return KnowledgebaseApprovalService.submit(request.resource_type, request.resource_id, user, token)

    @staticmethod
    @DB.connection_context()
    def replace_reviewers(
        items: list[dict],
        operator,
        token: str | None = None,
    ):
        if not KnowledgebaseApprovalService.has_config_permission(operator):
            raise PermissionError("You do not have permission to manage approval settings")

        managed_department_ids = set(KnowledgebaseApprovalService._configuration_department_ids(operator, token))
        eligible_users = {str(item.get("id") or "").strip(): item for item in KnowledgebaseApprovalService._configuration_users(operator, token) if str(item.get("id") or "").strip()}
        existing = {reviewer.reviewer_ruoyi_user_id: reviewer for reviewer in KnowledgebaseApprovalReviewer.select()}
        submitted: dict[str, tuple[dict, list[dict]]] = {}

        for item in items:
            ruoyi_user_id = str(item.get("ruoyi_user_id") or item.get("id") or "").strip()
            if not ruoyi_user_id or ruoyi_user_id in submitted:
                raise ValueError("审批人必须唯一且包含有效的 RuoYi 用户 ID")
            if ruoyi_user_id not in eligible_users:
                raise PermissionError("不能配置本人部门及下级部门以外的人员")

            normalized_scopes = []
            scope_ids = set()
            for scope in item.get("department_scopes") or []:
                department_id = str(scope.get("department_id") or scope.get("id") or "").strip()
                if not department_id or department_id in scope_ids:
                    continue
                if department_id not in managed_department_ids:
                    raise PermissionError("不能配置本人部门及下级部门以外的审批范围")
                scope_ids.add(department_id)
                normalized_scopes.append(
                    {
                        "department_id": department_id,
                        "department_name": str(scope.get("department_name") or scope.get("name") or scope.get("label") or ""),
                        "include_children": bool(scope.get("include_children", False)),
                    }
                )
            if not normalized_scopes:
                continue
            submitted[ruoyi_user_id] = (item, normalized_scopes)

        # Only replace scope rows inside the operator's managed department tree.
        # Rows owned by another configuration administrator are retained.
        manageable_reviewer_ids = set(eligible_users)
        for ruoyi_user_id, reviewer in existing.items():
            if ruoyi_user_id not in manageable_reviewer_ids:
                continue
            KnowledgebaseApprovalScope.delete().where(
                (KnowledgebaseApprovalScope.reviewer_id == reviewer.id) & (KnowledgebaseApprovalScope.department_id.in_(sorted(managed_department_ids)))
            ).execute()

        for ruoyi_user_id, (item, scopes) in submitted.items():
            local_user = User.get_or_none(User.ruoyi_user_id == ruoyi_user_id)
            reviewer = existing.get(ruoyi_user_id)
            eligible_user = eligible_users[ruoyi_user_id]
            values = {
                "reviewer_user_id": getattr(local_user, "id", None),
                "reviewer_name": str(eligible_user.get("label") or item.get("name") or getattr(local_user, "nickname", "") or ruoyi_user_id),
                "enabled": True,
                "explicit_scopes": True,
            }
            if reviewer:
                KnowledgebaseApprovalReviewerService.update_by_id(reviewer.id, values)
            else:
                reviewer_id = get_uuid()
                KnowledgebaseApprovalReviewerService.insert(
                    id=reviewer_id,
                    reviewer_ruoyi_user_id=ruoyi_user_id,
                    created_by=getattr(operator, "id", ""),
                    **values,
                )
                reviewer = KnowledgebaseApprovalReviewer.get_by_id(reviewer_id)
                existing[ruoyi_user_id] = reviewer

            for scope in scopes:
                KnowledgebaseApprovalScopeService.insert(
                    id=get_uuid(),
                    reviewer_id=reviewer.id,
                    **scope,
                )

        for ruoyi_user_id in manageable_reviewer_ids:
            reviewer = existing.get(ruoyi_user_id)
            if not reviewer or ruoyi_user_id in submitted:
                continue
            remaining_scopes = KnowledgebaseApprovalScope.select().where(KnowledgebaseApprovalScope.reviewer_id == reviewer.id).count()
            KnowledgebaseApprovalReviewerService.update_by_id(
                reviewer.id,
                {
                    "enabled": remaining_scopes > 0,
                    "explicit_scopes": True,
                },
            )

        return KnowledgebaseApprovalService.list_reviewer_configs(operator, token)

    @staticmethod
    def list_reviewer_configs(user=None, token: str | None = None):
        eligible_users = None
        managed_department_ids = None
        if user is not None:
            managed_department_ids = set(KnowledgebaseApprovalService._configuration_department_ids(user, token))
            eligible_users = {str(item.get("id") or "").strip(): item for item in KnowledgebaseApprovalService._configuration_users(user, token) if str(item.get("id") or "").strip()}

        results = []
        for reviewer in KnowledgebaseApprovalReviewer.select().order_by(KnowledgebaseApprovalReviewer.create_time.desc()):
            own_department = ""
            own_department_name = ""
            local_user = User.get_or_none(User.id == reviewer.reviewer_user_id) if reviewer.reviewer_user_id else None
            if not local_user:
                local_user = User.get_or_none(User.ruoyi_user_id == reviewer.reviewer_ruoyi_user_id)
            if local_user:
                own_department = local_user.org_code or ""
                own_department_name = local_user.org_name or ""
            scopes = [
                {
                    "department_id": scope.department_id,
                    "department_name": scope.department_name,
                    "include_children": bool(scope.include_children),
                    "implicit": False,
                }
                for scope in KnowledgebaseApprovalScope.select().where(KnowledgebaseApprovalScope.reviewer_id == reviewer.id)
            ]
            explicit_scopes = bool(getattr(reviewer, "explicit_scopes", False))
            if not explicit_scopes and own_department and not any(scope["department_id"] == own_department for scope in scopes):
                scopes.insert(
                    0,
                    {
                        "department_id": own_department,
                        "department_name": own_department_name,
                        "include_children": False,
                        "implicit": True,
                    },
                )
            if eligible_users is not None:
                user_option = eligible_users.get(str(reviewer.reviewer_ruoyi_user_id or ""))
                if not user_option:
                    continue
                own_department = str(user_option.get("department_id") or own_department or "")
                own_department_name = str(user_option.get("department_name") or own_department_name or "")
                scopes = [scope for scope in scopes if scope["department_id"] in managed_department_ids]
                if not scopes:
                    continue
            results.append(
                {
                    "id": reviewer.id,
                    "ruoyi_user_id": reviewer.reviewer_ruoyi_user_id,
                    "user_id": reviewer.reviewer_user_id,
                    "name": reviewer.reviewer_name,
                    "enabled": bool(reviewer.enabled),
                    "explicit_scopes": explicit_scopes,
                    "own_department_id": own_department,
                    "own_department_name": own_department_name,
                    "department_scopes": scopes,
                    "manageable": eligible_users is not None,
                }
            )
        return results

    @staticmethod
    def list_config_admins():
        users = []
        for user in User.select().order_by(User.nickname):
            if APPROVAL_MANAGE_PERMISSION in set(user.ruoyi_permissions or []):
                users.append(
                    {
                        "user_id": user.id,
                        "ruoyi_user_id": user.ruoyi_user_id,
                        "name": user.name or user.nickname,
                        "department_id": user.org_code or "",
                        "department_name": user.org_name or "",
                        "roles": user.ruoyi_roles or [],
                        "permission": APPROVAL_MANAGE_PERMISSION,
                    }
                )
        return users


from api.db.services.document_service import DocumentService  # noqa: E402
from api.db.services.knowledgebase_service import KnowledgebaseService  # noqa: E402
from api.db.services.user_service import UserService  # noqa: E402
