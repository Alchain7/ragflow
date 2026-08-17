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
import logging
import json
import math
import os
import re
from time import perf_counter
from types import SimpleNamespace

from api.db import TenantPermission
from api.apps.services import model_catalog_service, model_config_service
from api.db.joint_services.tenant_model_service import get_model_config_from_provider_instance, get_model_config_from_provider_instance_with_fallback
from common.constants import LLMType, PAGERANK_FLD
from common import settings
from api.db.db_models import Document, File
from api.db.services.department_service import MissingDepartmentError, UserDepartmentService
from api.db.services.document_service import DocumentService, queue_raptor_o_graphrag_tasks
from api.db.services.file2document_service import File2DocumentService
from api.db.services.file_service import FileService
from api.db.services.knowledgebase_acl_service import KnowledgebaseAclService
from api.db.services.knowledgebase_approval_service import (
    APPROVED,
    KnowledgebaseApprovalService,
)
from api.db.services.knowledgebase_department_scope_service import KnowledgebaseDepartmentScopeService
from api.db.services.knowledgebase_normal_role_sync_service import KnowledgebaseNormalRoleSyncService
from api.db.services.knowledgebase_service import KnowledgebaseService
from api.db.services.knowledgebase_usage_service import KnowledgebaseUsageService
from api.db.services.connector_service import Connector2KbService
from api.db.services.task_service import GRAPH_RAPTOR_FAKE_DOC_ID, TaskService
from api.db.services.user_service import TenantService, UserService, UserTenantService
from api.apps.services.ruoyi_directory_service import (
    list_department_ids,
    list_department_tree as load_department_tree,
    list_knowledgebase_categories,
    search_share_options,
)
from common.constants import FileSource, StatusEnum
from api.utils.api_utils import deep_merge, get_parser_config, remap_dictionary_keys, verify_embedding_availability

_VALID_INDEX_TYPES = {"graph", "raptor", "mindmap"}

_INDEX_TYPE_TO_TASK_TYPE = {
    "graph": "graphrag",
    "raptor": "raptor",
    "mindmap": "mindmap",
}

_INDEX_TYPE_TO_TASK_ID_FIELD = {
    "graph": "graphrag_task_id",
    "raptor": "raptor_task_id",
    "mindmap": "mindmap_task_id",
}

_INDEX_TYPE_TO_DISPLAY_NAME = {
    "graph": "Graph",
    "raptor": "RAPTOR",
    "mindmap": "Mindmap",
}


def _list_arg(value):
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()] if str(value).strip() else []


def _bool_arg(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _is_platform_admin_user(user) -> bool:
    if not user:
        return False
    if bool(getattr(user, "is_superuser", False)):
        return True
    roles = getattr(user, "ruoyi_roles", None) or []
    if isinstance(roles, str):
        try:
            parsed_roles = json.loads(roles)
            roles = parsed_roles if isinstance(parsed_roles, list) else roles.split(",")
        except (TypeError, ValueError):
            roles = roles.split(",")
    return "admin" in {str(role).strip().lower() for role in roles if str(role).strip()}


def _build_dataset_list_decoration_context(
    kbs: list[dict],
    tenant_id: str,
    joined_tenant_ids: set[str],
    ruoyi_token: str | None,
) -> dict:
    get_current_user = getattr(UserService, "get_by_id", None)
    if not callable(get_current_user):
        return {}
    dataset_ids = [str(kb.get("id") or "") for kb in kbs if kb.get("id")]
    department_ids = [
        str(kb.get("department_id") or "")
        for kb in kbs
        if kb.get("department_id")
    ]
    ok, current_user = get_current_user(tenant_id)
    permissions_batched = bool(ok and current_user)
    access_details = (
        KnowledgebaseAclService.get_effective_access_details_for_kbs(dataset_ids, current_user)
        if permissions_batched
        else {}
    )
    department_scope = (
        KnowledgebaseDepartmentScopeService.get_scope_for_user(current_user)
        if permissions_batched
        else None
    )
    approval_reviewers = KnowledgebaseApprovalService.list_reviewers_for_departments(
        department_ids,
        ruoyi_token,
    )
    approval_reviewers.setdefault("", [])
    return {
        "permissions_batched": permissions_batched,
        "access_details": access_details,
        "department_scope": department_scope,
        "is_platform_admin": _is_platform_admin_user(current_user),
        "joined_tenant_ids": joined_tenant_ids,
        "approval_reviewers": approval_reviewers,
        "normal_role_sync": KnowledgebaseNormalRoleSyncService.refresh_statuses(dataset_ids),
    }


def _decorate_dataset_response(
    data: dict,
    tenant_id: str,
    ruoyi_token: str | None = None,
    approval_reviewer_cache: dict[str, list[dict]] | None = None,
    decoration_context: dict | None = None,
) -> dict:
    is_owner = data.get("tenant_id") == tenant_id
    owner_id = data.get("tenant_id") or ""
    owner_name = data.get("nickname") or ""
    if owner_id and not owner_name:
        owners = UserService.get_by_ids([owner_id])
        if owners:
            owner_name = owners[0].nickname or ""
            data["nickname"] = owner_name

    dataset_id = data.get("id") or ""
    if decoration_context and decoration_context.get("permissions_batched"):
        access_details = decoration_context.get("access_details", {}).get(dataset_id, {})
        access_level = "owner" if is_owner else access_details.get("access_level")
        is_platform_admin = bool(decoration_context.get("is_platform_admin"))
        has_acl_access = bool(access_level and access_level != "owner")
        has_team_access = (
            data.get("permission") == TenantPermission.TEAM.value
            and owner_id in decoration_context.get("joined_tenant_ids", set())
        )
        base_access_without_admin = is_owner or has_acl_access or has_team_access
        department_scope = decoration_context.get("department_scope")
        has_department_access = bool(
            data.get("approval_status") == APPROVED
            and department_scope
            and department_scope.allows(data.get("department_id"))
        )
        is_department_readonly = (
            not is_owner
            and not (base_access_without_admin or is_platform_admin)
            and has_department_access
        )
        is_admin_readonly = (
            not is_owner
            and is_platform_admin
            and not (base_access_without_admin or has_department_access)
        )
    else:
        access_level = "owner" if is_owner else KnowledgebaseAclService.get_effective_access_level(dataset_id, tenant_id)
        is_department_readonly = (
            not is_owner
            and KnowledgebaseService.is_department_readonly_access(dataset_id, tenant_id)
        )
        is_admin_readonly = (
            not is_owner
            and UserService.is_platform_admin(tenant_id)
            and not KnowledgebaseService.accessible(
                dataset_id,
                tenant_id,
                include_admin_read_all=False,
            )
        )
    can_edit = is_owner or access_level == "editor"
    data["is_owner"] = is_owner
    data["access_level"] = access_level or "viewer"
    data["can_edit"] = can_edit
    data["readonly"] = not can_edit
    data["is_admin_readonly"] = is_admin_readonly
    data["is_department_readonly"] = is_department_readonly
    data["creator"] = {"id": owner_id, "name": owner_name}
    data["creator_name"] = owner_name
    department_id = str(data.get("department_id") or "")
    if decoration_context and department_id in decoration_context.get("approval_reviewers", {}):
        approval_reviewers = decoration_context["approval_reviewers"][department_id]
    elif approval_reviewer_cache is not None and department_id in approval_reviewer_cache:
        approval_reviewers = approval_reviewer_cache[department_id]
    else:
        approval_reviewers = KnowledgebaseApprovalService.list_reviewers_for_department(
            department_id,
            ruoyi_token,
        )
        if approval_reviewer_cache is not None:
            approval_reviewer_cache[department_id] = approval_reviewers
    data["approval_reviewers"] = approval_reviewers
    data["has_approval_reviewer"] = bool(approval_reviewers)
    if is_owner:
        data["source_type"] = "self"
        data["source_label"] = "自建"
        data["shared_by"] = {"id": "", "name": ""}
    elif is_department_readonly:
        data["source_type"] = "department_readonly"
        data["source_label"] = "部门范围只读"
        data["shared_by"] = {"id": "", "name": ""}
    elif is_admin_readonly:
        data["source_type"] = "admin_readonly"
        data["source_label"] = "管理员只读"
        data["shared_by"] = {"id": "", "name": ""}
    else:
        shared_by_name = owner_name or "他人"
        data["source_type"] = "shared"
        data["source_label"] = f"{shared_by_name}分享"
        data["shared_by"] = {"id": owner_id, "name": shared_by_name}
        if decoration_context and decoration_context.get("permissions_batched"):
            data["share_description"] = decoration_context.get("access_details", {}).get(dataset_id, {}).get(
                "share_description",
                "",
            )
        else:
            data["share_description"] = KnowledgebaseAclService.get_effective_share_description(
                dataset_id,
                tenant_id,
            )
    if not KnowledgebaseNormalRoleSyncService.is_compatibility_dataset(data):
        if decoration_context and dataset_id in decoration_context.get("normal_role_sync", {}):
            data["normal_role_sync"] = decoration_context["normal_role_sync"][dataset_id]
        else:
            data["normal_role_sync"] = KnowledgebaseNormalRoleSyncService.refresh_status(dataset_id)
    return data


def _resolve_accessible_dataset_ids(dataset_ids: list[str], user_id: str) -> tuple[list[str], list[str]]:
    requested = list(dict.fromkeys(str(dataset_id).strip() for dataset_id in dataset_ids if str(dataset_id).strip()))
    accessible = [dataset_id for dataset_id in requested if KnowledgebaseService.accessible(dataset_id, user_id)]
    accessible_set = set(accessible)
    return accessible, [dataset_id for dataset_id in requested if dataset_id not in accessible_set]


def _get_acl_doc_ids(kb_ids: list[str], user_id: str, requested_doc_ids: list[str] | None = None) -> list[str] | None:
    effective_doc_ids = KnowledgebaseService.get_allowed_document_ids_for_kbs(
        kb_ids,
        user_id,
        approved_only=True,
    )
    return KnowledgebaseAclService.merge_allowed_doc_ids(effective_doc_ids, requested_doc_ids)


def _as_response_array(value) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return list(value)
    if isinstance(value, (tuple, set)):
        return list(value)
    return [value]


def _dataset_has_no_documents(kb) -> bool:
    """Return True only when the dataset explicitly reports zero documents.

    A missing/invalid ``doc_num`` is treated as unknown so legacy callers and
    partially populated objects still go through the normal retrieval path.
    """
    doc_num = kb.get("doc_num") if isinstance(kb, dict) else getattr(kb, "doc_num", None)
    if doc_num is None:
        return False
    try:
        return int(doc_num) <= 0
    except (TypeError, ValueError):
        return False


def _normalize_search_result(ranks: dict, kbs: list, size: int) -> dict:
    """Add the stable Dify-facing fields while retaining RAGFlow's native fields."""
    from api.db.services.doc_metadata_service import DocMetadataService

    kb_names = {
        str(getattr(kb, "id")): getattr(kb, "name", "")
        for kb in kbs
        if getattr(kb, "id", None)
    }
    doc_ids_by_kb: dict[str, list[str]] = {}
    for chunk in ranks.get("chunks") or []:
        kb_id = str(chunk.get("dataset_id") or chunk.get("kb_id") or "")
        doc_id = str(chunk.get("document_id") or chunk.get("doc_id") or "")
        if kb_id and doc_id:
            doc_ids_by_kb.setdefault(kb_id, []).append(doc_id)

    metadata_by_doc: dict[str, dict] = {}
    for kb_id, doc_ids in doc_ids_by_kb.items():
        metadata_by_doc.update(DocMetadataService.get_metadata_for_documents(list(dict.fromkeys(doc_ids)), kb_id))

    normalized_by_key = {}
    for index, chunk in enumerate(ranks.get("chunks") or []):
        kb_id = str(chunk.get("dataset_id") or chunk.get("kb_id") or "")
        doc_id = str(chunk.get("document_id") or chunk.get("doc_id") or "")
        chunk_id = str(chunk.get("id") or chunk.get("chunk_id") or f"{kb_id or 'chunk'}:{doc_id or 'unknown'}:{index}")
        dedupe_key = chunk_id
        raw_score = chunk.get("score", chunk.get("similarity", 0.0))
        try:
            score = float(raw_score)
            if not math.isfinite(score):
                score = 0.0
        except (TypeError, ValueError):
            score = 0.0
        score = max(0.0, min(1.0, score))

        image_ids = chunk.get("image_ids")
        if image_ids is None:
            image_id = chunk.get("image_id") or chunk.get("img_id")
            image_ids = [image_id] if image_id else []
        elif not isinstance(image_ids, list):
            image_ids = [image_ids]
        image_ids = [image_id for image_id in image_ids if image_id]

        metadata = chunk.get("metadata") or chunk.get("meta_fields") or metadata_by_doc.get(doc_id, {})
        if not isinstance(metadata, dict):
            metadata = {}
        positions = chunk.get("positions") or chunk.get("position_int") or []
        if not isinstance(positions, list):
            positions = list(positions) if isinstance(positions, tuple) else [positions]

        chunk.update(
            {
                "id": chunk_id,
                "dataset_id": kb_id,
                "dataset_name": kb_names.get(kb_id, ""),
                "document_id": doc_id,
                "document_name": chunk.get("document_name") or chunk.get("docnm_kwd") or "",
                "content": chunk.get("content") or chunk.get("content_with_weight") or "",
                "score": score,
                "metadata": metadata,
                "positions": positions,
                "image_ids": image_ids,
            }
        )
        previous = normalized_by_key.get(dedupe_key)
        if previous is None or chunk["score"] > previous["score"]:
            normalized_by_key[dedupe_key] = chunk

    normalized = list(normalized_by_key.values())
    normalized.sort(key=lambda item: item["score"], reverse=True)
    ranks["chunks"] = normalized[:size]
    ranks["total"] = len(ranks["chunks"])
    ranks["doc_aggs"] = _as_response_array(ranks.get("doc_aggs"))
    ranks["labels"] = _as_response_array(ranks.get("labels"))
    return ranks


async def create_dataset(tenant_id: str, req: dict, user=None, token: str | None = None):
    """
    Create a new dataset.

    :param tenant_id: tenant ID
    :param req: dataset creation request
    :return: (success, result) or (success, error_message)
    """
    category = str(req.get("category") or "").strip()
    if not category:
        return False, "知识库分类不能为空"
    req["category"] = category

    # Extract ext field for additional parameters
    ext_fields = req.pop("ext", {})

    # Map auto_metadata_config (if provided) into parser_config structure
    auto_meta = req.pop("auto_metadata_config", {})
    if auto_meta:
        parser_cfg = req.get("parser_config") or {}
        fields = []
        for f in auto_meta.get("fields", []):
            fields.append(
                {
                    "name": f.get("name", ""),
                    "type": f.get("type", ""),
                    "description": f.get("description"),
                    "examples": f.get("examples"),
                    "restrict_values": f.get("restrict_values", False),
                }
            )
        parser_cfg["metadata"] = fields
        parser_cfg["enable_metadata"] = auto_meta.get("enabled", True)
        req["parser_config"] = parser_cfg
    req.update(ext_fields)
    try:
        req.update(UserDepartmentService.required_department_fields(tenant_id))
    except MissingDepartmentError as exc:
        return False, str(exc)
    # Empty knowledgebases are immediately usable; approval begins when content is added.
    req["approval_status"] = APPROVED
    e, create_dict = KnowledgebaseService.create_with_name(name=req.pop("name", None), tenant_id=tenant_id, parser_id=req.pop("parser_id", None), **req)

    if not e:
        return False, create_dict

    # Insert embedding model(embd id)
    ok, t = TenantService.get_by_id(tenant_id)
    if not ok:
        return False, "Tenant not found"
    if user is not None:
        ok, resolved_model = model_config_service.resolve_model_for_request(
            user,
            LLMType.EMBEDDING,
            create_dict.get("embd_id") or None,
        )
        if not ok:
            return False, resolved_model
        create_dict["embd_id"] = resolved_model.get("model_id") or create_dict.get("embd_id")
    elif not create_dict.get("embd_id"):
        create_dict["embd_id"] = t.embd_id
    else:
        ok, err = verify_embedding_availability(create_dict["embd_id"], tenant_id)
        if not ok:
            return False, err

    if not KnowledgebaseService.save(**create_dict):
        return False, "Failed to save dataset"
    ok, k = KnowledgebaseService.get_by_id(create_dict["id"])
    if not ok:
        return False, "Dataset created failed"
    response_data = remap_dictionary_keys(k.to_dict())
    _decorate_dataset_response(response_data, tenant_id, token)
    return True, response_data


async def delete_datasets(tenant_id: str, ids: list = None, delete_all: bool = False):
    """
    Delete datasets.

    :param tenant_id: tenant ID
    :param ids: list of dataset IDs
    :param delete_all: whether to delete all datasets of the tenant (if ids is not provided)
    :return: (success, result) or (success, error_message)
    """
    kb_id_instance_pairs = []
    if not ids:
        if not delete_all:
            return True, {"success_count": 0}
        else:
            ids = [kb.id for kb in KnowledgebaseService.query(tenant_id=tenant_id)]

    error_kb_ids = []
    for kb_id in ids:
        kb = KnowledgebaseService.get_or_none(id=kb_id, tenant_id=tenant_id)
        if kb is None:
            error_kb_ids.append(kb_id)
            continue
        kb_id_instance_pairs.append((kb_id, kb))
    if len(error_kb_ids) > 0:
        return False, f"""User '{tenant_id}' lacks permission for datasets: '{", ".join(error_kb_ids)}'"""

    errors = []
    success_count = 0
    for kb_id, kb in kb_id_instance_pairs:
        for doc in DocumentService.query(kb_id=kb_id):
            if not DocumentService.remove_document(doc, tenant_id):
                errors.append(f"Remove document '{doc.id}' error for dataset '{kb_id}'")
                continue
            f2d = File2DocumentService.get_by_document_id(doc.id)
            if f2d:
                FileService.filter_delete(
                    [
                        File.source_type == FileSource.KNOWLEDGEBASE,
                        File.id == f2d[0].file_id,
                    ]
                )
            else:
                # Normal uploads create a File2Document row via FileService.add_file_from_kb.
                # A missing row usually means stale/partial data (e.g. link removed earlier,
                # failed post-insert file linkage, or legacy rows). Deletion still proceeds.
                logging.warning(
                    "delete_datasets: document %s in dataset %s has no File2Document row; "
                    "skipping linked file delete",
                    doc.id,
                    kb_id,
                )
            File2DocumentService.delete_by_document_id(doc.id)
        FileService.filter_delete([File.source_type == FileSource.KNOWLEDGEBASE, File.type == "folder", File.name == kb.name])

        # Drop index for this dataset
        try:
            from rag.nlp import search

            idxnm = search.index_name(kb.tenant_id)
            settings.docStoreConn.delete_idx(idxnm, kb_id)
        except Exception as e:
            errors.append(f"Failed to drop index for dataset {kb_id}: {e}")

        if not KnowledgebaseService.delete_by_id(kb_id):
            errors.append(f"Delete dataset error for {kb_id}")
            continue
        KnowledgebaseAclService.delete_by_kb_id(kb_id)
        success_count += 1

    if not errors:
        return True, {"success_count": success_count}

    error_message = f"Successfully deleted {success_count} datasets, {len(errors)} failed. Details: {'; '.join(errors)[:128]}..."
    if success_count == 0:
        return False, error_message

    return True, {"success_count": success_count, "errors": errors[:5]}


def get_dataset(dataset_id: str, tenant_id: str, user=None, token: str | None = None):
    """
    Get a single dataset.

    :param dataset_id: dataset ID
    :param tenant_id: tenant ID
    :return: (success, result) or (success, error_message)
    """
    if not dataset_id:
        return False, 'Lack of "Dataset ID"'

    is_approval_reviewer = False
    if not KnowledgebaseService.accessible(dataset_id, tenant_id):
        is_approval_reviewer = bool(
            user
            and KnowledgebaseApprovalService.can_read_dataset(user, dataset_id, token)
        )
    if not KnowledgebaseService.accessible(dataset_id, tenant_id) and not is_approval_reviewer:
        return False, f"User '{tenant_id}' lacks permission for dataset '{dataset_id}'"

    ok, kb = KnowledgebaseService.get_by_id(dataset_id)
    if not ok:
        return False, "Invalid Dataset ID"

    response_data = remap_dictionary_keys(kb.to_dict())
    response_data["size"] = DocumentService.get_total_size_by_kb_id(dataset_id)
    response_data["connectors"] = list(Connector2KbService.list_connectors(dataset_id))
    response_data["is_approval_reviewer"] = is_approval_reviewer
    _decorate_dataset_response(response_data, tenant_id, token)
    return True, response_data


def get_ingestion_summary(dataset_id: str, tenant_id: str):
    """
    Get ingestion summary for a dataset.

    :param dataset_id: dataset ID
    :param tenant_id: tenant ID
    :return: (success, result) or (success, error_message)
    """
    if not dataset_id:
        return False, 'Lack of "Dataset ID"'

    if not KnowledgebaseService.accessible(dataset_id, tenant_id):
        return False, f"User '{tenant_id}' lacks permission for dataset '{dataset_id}'"

    ok, kb = KnowledgebaseService.get_by_id(dataset_id)
    if not ok:
        return False, "Invalid Dataset ID"

    status = DocumentService.get_parsing_status_by_kb_ids([dataset_id]).get(dataset_id, {})
    return True, {
        "doc_num": kb.doc_num,
        "chunk_num": kb.chunk_num,
        "token_num": kb.token_num,
        "status": status,
    }


async def update_dataset(tenant_id: str, dataset_id: str, req: dict):
    """
    Update a dataset.

    :param tenant_id: tenant ID
    :param dataset_id: dataset ID
    :param req: dataset update request
    :return: (success, result) or (success, error_message)
    """
    if not req:
        return False, "No properties were modified"

    ok, kb = KnowledgebaseService.get_by_id(dataset_id)
    if not ok or not KnowledgebaseService.editable(dataset_id, tenant_id):
        return False, f"User '{tenant_id}' lacks permission for dataset '{dataset_id}'"
    if not KnowledgebaseApprovalService.dataset_is_approved(dataset_id):
        return False, "知识库尚未审批通过，不能修改配置"

    # Extract ext field for additional parameters
    ext_fields = req.pop("ext", {})

    # Map auto_metadata_config into parser_config if present
    auto_meta = req.pop("auto_metadata_config", {})
    if auto_meta:
        parser_cfg = req.get("parser_config") or {}
        fields = []
        for f in auto_meta.get("fields", []):
            fields.append(
                {
                    "name": f.get("name", ""),
                    "type": f.get("type", ""),
                    "description": f.get("description"),
                    "examples": f.get("examples"),
                    "restrict_values": f.get("restrict_values", False),
                }
            )
        parser_cfg["metadata"] = fields
        parser_cfg["enable_metadata"] = auto_meta.get("enabled", True)
        req["parser_config"] = parser_cfg

    # Merge ext fields with req
    req.update(ext_fields)

    # Extract connectors from request
    connectors = []
    if "connectors" in req:
        connectors = req["connectors"]
        del req["connectors"]

    if req.get("parser_config"):
        # Flatten parent_child config into children_delimiter for the execution layer
        pc = req["parser_config"].get("parent_child", {})
        if pc.get("use_parent_child"):
            req["parser_config"]["children_delimiter"] = pc.get("children_delimiter", "\n")
            req["parser_config"]["enable_children"] = pc.get("use_parent_child", True)
        else:
            req["parser_config"]["children_delimiter"] = ""
            req["parser_config"]["enable_children"] = False
            req["parser_config"]["parent_child"] = {}

        parser_config = req["parser_config"]
        req_ext_fields = parser_config.pop("ext", {})
        parser_config.update(req_ext_fields)
        req["parser_config"] = deep_merge(kb.parser_config, parser_config)

    if (chunk_method := req.get("parser_id")) and chunk_method != kb.parser_id:
        if not req.get("parser_config"):
            req["parser_config"] = get_parser_config(chunk_method, None)
    elif "parser_config" in req and not req["parser_config"]:
        del req["parser_config"]

    if kb.pipeline_id and req.get("parser_id") and not req.get("pipeline_id"):
        # shift to use parser_id, delete old pipeline_id
        req["pipeline_id"] = ""

    if "name" in req and req["name"].lower() != kb.name.lower():
        exists = KnowledgebaseService.get_or_none(name=req["name"], tenant_id=kb.tenant_id, status=StatusEnum.VALID.value)
        if exists:
            return False, f"Dataset name '{req['name']}' already exists"

    if "embd_id" in req:
        if not req["embd_id"]:
            req["embd_id"] = kb.embd_id
        ok, err = verify_embedding_availability(req["embd_id"], kb.tenant_id)
        if not ok:
            return False, err

    if "pagerank" in req and req["pagerank"] != kb.pagerank:
        if os.environ.get("DOC_ENGINE", "elasticsearch") == "infinity":
            return False, "'pagerank' can only be set when doc_engine is elasticsearch"

        if req["pagerank"] > 0:
            from rag.nlp import search

            settings.docStoreConn.update({"kb_id": kb.id}, {PAGERANK_FLD: req["pagerank"]}, search.index_name(kb.tenant_id), kb.id)
        else:
            # Elasticsearch requires PAGERANK_FLD be non-zero!
            from rag.nlp import search

            settings.docStoreConn.update({"exists": PAGERANK_FLD}, {"remove": PAGERANK_FLD}, search.index_name(kb.tenant_id), kb.id)
    if "parse_type" in req:
        del req["parse_type"]

    if not KnowledgebaseService.update_by_id(kb.id, req):
        return False, "Update dataset error.(Database error)"

    ok, k = KnowledgebaseService.get_by_id(kb.id)
    if not ok:
        return False, "Dataset updated failed"

    # Link connectors to the dataset
    errors = Connector2KbService.link_connectors(kb.id, [conn for conn in connectors], tenant_id)
    if errors:
        logging.error("Link KB errors: %s", errors)

    response_data = remap_dictionary_keys(k.to_dict())
    response_data["connectors"] = connectors
    _decorate_dataset_response(response_data, tenant_id)
    return True, response_data


def list_datasets(tenant_id: str, args: dict, ruoyi_token: str | None = None):
    """
    List datasets.

    :param tenant_id: tenant ID
    :param args: query arguments
    :return: (success, result) or (success, error_message)
    """
    started_at = perf_counter()
    kb_id = args.get("id")
    name = args.get("name")
    page = int(args.get("page", 1))
    page_size = int(args.get("page_size", 30))
    ext_fields = args.get("ext", {})
    parser_id = ext_fields.get("parser_id")
    keywords = ext_fields.get("keywords", "")
    category = ext_fields.get("category") or args.get("category")
    department_id = ext_fields.get("department_id") or args.get("department_id")
    include_subdepartments = _bool_arg(
        ext_fields.get("include_subdepartments")
        if "include_subdepartments" in ext_fields
        else args.get("include_subdepartments")
    )
    acl_target_type = ext_fields.get("acl_target_type") or args.get("acl_target_type")
    acl_target_id = ext_fields.get("acl_target_id") or args.get("acl_target_id")
    source_scope = (ext_fields.get("source_scope") or args.get("source_scope") or "").strip().lower() or None
    owner_ids = _list_arg(ext_fields.get("owner_ids") or args.get("owner_ids"))
    shared_by_ids = _list_arg(ext_fields.get("shared_by_ids") or args.get("shared_by_ids"))
    orderby = args.get("orderby", "create_time")
    desc_arg = args.get("desc", "true")
    if isinstance(desc_arg, str):
        desc = desc_arg.lower() != "false"
    elif isinstance(desc_arg, bool):
        desc = desc_arg
    else:
        # unknown type, default to True
        desc = True

    if kb_id:
        kbs = KnowledgebaseService.get_kb_by_id(kb_id, tenant_id)
        if not kbs:
            return False, f"User '{tenant_id}' lacks permission for dataset '{kb_id}'"
    if name:
        kbs = KnowledgebaseService.get_kb_by_name(name, tenant_id)
        if not kbs:
            return False, f"User '{tenant_id}' lacks permission for dataset '{name}'"
    if source_scope and source_scope not in {"self", "shared", "shared_out"}:
        return False, f"Invalid dataset source_scope: {source_scope}"
    if shared_by_ids:
        source_scope = source_scope or "shared"
        owner_ids = shared_by_ids
    if source_scope == "self":
        owner_ids = [tenant_id]

    department_ids = (
        list_department_ids(
            department_id,
            include_children=include_subdepartments,
            token=ruoyi_token,
        )
        if department_id
        else []
    )

    tenants = TenantService.get_joined_tenants_by_user_id(tenant_id)
    joined_tenant_ids = {
        str(item.get("tenant_id") or "")
        for item in tenants
        if item.get("tenant_id")
    }
    tenant_ids = owner_ids if owner_ids else list(joined_tenant_ids)
    query_started_at = perf_counter()
    try:
        kbs, total = KnowledgebaseService.get_list(
            tenant_ids,
            tenant_id,
            page,
            page_size,
            orderby,
            desc,
            kb_id,
            name,
            keywords,
            parser_id,
            category,
            department_id=department_id,
            department_ids=department_ids or None,
            acl_target_type=acl_target_type,
            acl_target_id=acl_target_id,
            owner_ids=owner_ids or None,
            source_scope=source_scope,
            shared_by_ids=shared_by_ids or None,
        )
    except ValueError as exc:
        return False, str(exc)
    query_elapsed = perf_counter() - query_started_at
    decoration_started_at = perf_counter()
    compatibility_kbs = [kb for kb in kbs if KnowledgebaseNormalRoleSyncService.is_compatibility_dataset(kb)]
    if compatibility_kbs:
        kbs = [kb for kb in kbs if not KnowledgebaseNormalRoleSyncService.is_compatibility_dataset(kb)]
        total = max(0, total - len(compatibility_kbs))
    categories = list_knowledgebase_categories(ruoyi_token)
    category_labels = {item["value"]: item["label"] for item in categories}
    users = UserService.get_by_ids([m["tenant_id"] for m in kbs])
    user_map = {m.id: m.to_dict() for m in users}
    decoration_context = _build_dataset_list_decoration_context(
        kbs,
        tenant_id,
        joined_tenant_ids,
        ruoyi_token,
    )
    response_data_list = []
    approval_reviewer_cache: dict[str, list[dict]] = {}
    for kb in kbs:
        user_dict = user_map.get(kb["tenant_id"], {})
        kb.update({
            "nickname": user_dict.get("nickname", ""),
            "tenant_avatar": user_dict.get("avatar", ""),
            "category_label": category_labels.get(kb.get("category"), kb.get("category") or ""),
        })
        response_data_list.append(
            _decorate_dataset_response(
                remap_dictionary_keys(kb),
                tenant_id,
                ruoyi_token,
                approval_reviewer_cache,
                decoration_context,
            )
        )
    finished_at = perf_counter()
    elapsed = finished_at - started_at
    decoration_elapsed = finished_at - decoration_started_at
    if elapsed >= 0.5:
        logging.warning(
            "Slow dataset list: tenant_id=%s page=%s page_size=%s total=%s prepare=%.3fs query=%.3fs decorate=%.3fs elapsed=%.3fs",
            tenant_id,
            page,
            page_size,
            total,
            query_started_at - started_at,
            query_elapsed,
            decoration_elapsed,
            elapsed,
        )
    return True, {"data": response_data_list, "total": total}


def get_dataset_categories(ruoyi_token: str | None = None):
    return True, list_knowledgebase_categories(ruoyi_token)


def get_department_tree(ruoyi_token: str | None = None):
    try:
        tree = load_department_tree(ruoyi_token)
    except Exception as exc:
        logging.warning("Failed to load RuoYi department tree: %s", exc)
        tree = []
    if tree:
        return True, {"items": tree, "source": "redis_or_ruoyi"}

    local = _search_local_share_options("dept", "", 1, 1000)
    items = [
        {
            "id": item.get("id") or "",
            "label": item.get("label") or item.get("id") or "",
            "parent_id": "",
            "children": [],
            "raw": item.get("raw") or {},
        }
        for item in local.get("items", [])
        if item.get("id")
    ]
    return True, {"items": items, "source": "local"}


def _clean_share_option_text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _clean_share_option_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                return _clean_share_option_list(json.loads(text))
            except Exception:
                pass
        return [item.strip() for item in text.split(",") if item.strip()]
    if isinstance(value, (list, tuple, set)):
        return [_clean_share_option_text(item) for item in value if _clean_share_option_text(item)]
    text = _clean_share_option_text(value)
    return [text] if text else []


def _share_option_matches_keyword(item: dict, keyword: str) -> bool:
    keyword = (keyword or "").strip().lower()
    if not keyword:
        return True
    values = [
        item.get("id"),
        item.get("label"),
        item.get("description"),
    ]
    raw = item.get("raw") or {}
    if isinstance(raw, dict):
        values.extend(raw.values())
    return any(keyword in _clean_share_option_text(value).lower() for value in values)


def _paginate_share_options(items: list[dict], page: int, page_size: int) -> dict:
    page = max(int(page or 1), 1)
    page_size = max(int(page_size or 20), 1)
    total = len(items)
    start = (page - 1) * page_size
    return {"items": items[start:start + page_size], "total": total}


def _get_local_synced_users():
    try:
        return UserService.query(status=StatusEnum.VALID.value)
    except TypeError:
        return UserService.query()


def _search_local_share_options(target_type: str, keyword: str = "", page: int = 1, page_size: int = 20) -> dict:
    target_type = (target_type or "").strip().lower()
    if target_type not in {"user", "role", "dept"}:
        raise ValueError("target_type must be one of user, role, dept")

    users = list(_get_local_synced_users() or [])
    items: list[dict] = []
    seen: set[str] = set()
    if target_type == "user":
        for user in users:
            target_id = _clean_share_option_text(getattr(user, "ruoyi_user_id", "")) or _clean_share_option_text(getattr(user, "id", ""))
            if not target_id or target_id in seen:
                continue
            seen.add(target_id)
            item = {
                "type": "user",
                "id": target_id,
                "label": (
                    _clean_share_option_text(getattr(user, "nickname", ""))
                    or _clean_share_option_text(getattr(user, "name", ""))
                    or _clean_share_option_text(getattr(user, "id_card", ""))
                    or target_id
                ),
                "description": _clean_share_option_text(getattr(user, "id_card", "")),
                "department_id": _clean_share_option_text(getattr(user, "org_code", "")),
                "department_name": _clean_share_option_text(getattr(user, "org_name", "")),
                "raw": {
                    "ragflow_user_id": _clean_share_option_text(getattr(user, "id", "")),
                    "ruoyi_user_id": _clean_share_option_text(getattr(user, "ruoyi_user_id", "")),
                    "id_card": _clean_share_option_text(getattr(user, "id_card", "")),
                    "name": _clean_share_option_text(getattr(user, "name", "")),
                    "nickname": _clean_share_option_text(getattr(user, "nickname", "")),
                    "org_code": _clean_share_option_text(getattr(user, "org_code", "")),
                    "org_name": _clean_share_option_text(getattr(user, "org_name", "")),
                },
            }
            if _share_option_matches_keyword(item, keyword):
                items.append(item)
    elif target_type == "role":
        for user in users:
            for role in _clean_share_option_list(getattr(user, "ruoyi_roles", [])):
                if role in seen:
                    continue
                seen.add(role)
                item = {"type": "role", "id": role, "label": role, "description": role, "raw": {"roleKey": role}}
                if _share_option_matches_keyword(item, keyword):
                    items.append(item)
    else:
        for user in users:
            dept_id = _clean_share_option_text(getattr(user, "org_code", ""))
            if not dept_id or dept_id in seen:
                continue
            seen.add(dept_id)
            dept_name = _clean_share_option_text(getattr(user, "org_name", "")) or dept_id
            item = {"type": "dept", "id": dept_id, "label": dept_name, "description": "", "raw": {"deptId": dept_id, "deptName": dept_name}}
            if _share_option_matches_keyword(item, keyword):
                items.append(item)

    items.sort(key=lambda item: (item.get("label") or "", item.get("id") or ""))
    return _paginate_share_options(items, page, page_size)


def _can_manage_dataset_acl(dataset_id: str, tenant_id: str) -> bool:
    return KnowledgebaseService.is_owner(dataset_id, tenant_id)


def _share_option_user_map() -> dict[str, object]:
    result = {}
    for user in _get_local_synced_users() or []:
        for subject_id in (
            _clean_share_option_text(getattr(user, "id", "")),
            _clean_share_option_text(getattr(user, "ruoyi_user_id", "")),
        ):
            if subject_id:
                result[subject_id] = user
    return result


def _acl_access_details(items: list[dict], user) -> dict:
    subject = KnowledgebaseAclService.build_subject(user)
    matched = [
        item
        for item in items
        if KnowledgebaseAclService.row_matches_subject(SimpleNamespace(**item), subject)
    ]
    levels = {item.get("access_level") for item in matched}
    access_level = "editor" if "editor" in levels else "viewer" if "viewer" in levels else None
    sources = list(
        dict.fromkeys(
            str(item.get("target_type") or "").strip().lower()
            for item in matched
            if str(item.get("target_type") or "").strip()
        )
    )
    return {
        "access_level": access_level,
        "sources": sources,
        "direct_user": "user" in sources,
    }


def _readonly_access_source(kb, user) -> tuple[str, str] | None:
    user_id = str(getattr(user, "id", "") or "").strip()
    if not user_id:
        return None
    if UserService.is_platform_admin(user_id):
        return "admin", "管理员已有只读权限"
    if (
        str(getattr(kb, "approval_status", "") or "") == APPROVED
        and KnowledgebaseDepartmentScopeService.allows_department(
            user_id,
            getattr(kb, "department_id", ""),
        )
    ):
        return "data_scope", "已有数据权限"
    if getattr(kb, "permission", "") == TenantPermission.TEAM.value:
        joined_tenant_ids = {
            str(item.get("tenant_id") or "")
            for item in TenantService.get_joined_tenants_by_user_id(user_id)
        }
        if str(getattr(kb, "tenant_id", "") or "") in joined_tenant_ids:
            return "team", "已有团队只读权限"
    return None


def _annotate_dataset_share_options(dataset_id: str, tenant_id: str, target_type: str, result: dict):
    if not _can_manage_dataset_acl(dataset_id, tenant_id):
        return False, f"User '{tenant_id}' lacks permission for dataset '{dataset_id}'"
    exists, kb = KnowledgebaseService.get_by_id(dataset_id)
    if not exists:
        return False, f"Dataset '{dataset_id}' does not exist"

    acl_items = KnowledgebaseAclService.list_by_kb_id(dataset_id)
    users_by_subject_id = _share_option_user_map() if target_type == "user" else {}
    annotated = []
    for option in result.get("items") or []:
        item = dict(option)
        target_id = _clean_share_option_text(item.get("id"))
        exact_rows = [
            row
            for row in acl_items
            if row.get("target_type") == target_type and row.get("target_id") == target_id
        ]
        item.update(
            share_status="available",
            share_status_label="",
            share_disabled=False,
            share_reason="",
            existing_access_level=None,
            upgrade_required=False,
        )

        if target_type == "dept":
            item["existing_shares"] = [
                {
                    "include_children": bool(row.get("include_children")),
                    "access_level": row.get("access_level") or "viewer",
                }
                for row in exact_rows
            ]
            if exact_rows:
                item.update(
                    share_status="direct",
                    share_status_label="已有分享规则",
                    share_reason="该部门已存在分享规则，可使用另一种下级范围",
                )
            annotated.append(item)
            continue

        if target_type == "role":
            if exact_rows:
                item.update(
                    share_status="direct",
                    share_status_label="已分享",
                    share_disabled=True,
                    share_reason="该角色已经在当前分享名单中",
                    existing_access_level=max(
                        (row.get("access_level") or "viewer" for row in exact_rows),
                        key=lambda level: 1 if level == "editor" else 0,
                    ),
                )
            annotated.append(item)
            continue

        target_user = users_by_subject_id.get(target_id)
        if target_user and str(getattr(target_user, "id", "") or "") == str(kb.tenant_id):
            item.update(
                share_status="owner",
                share_status_label="知识库创建者",
                share_disabled=True,
                share_reason="该用户是知识库创建者，无需分享",
                existing_access_level="editor",
            )
            annotated.append(item)
            continue

        if target_user:
            details = _acl_access_details(acl_items, target_user)
            access_level = details["access_level"]
            sources = details["sources"]
            if details["direct_user"]:
                item.update(
                    share_status="direct",
                    share_status_label="已分享",
                    share_disabled=True,
                    share_reason="该用户已经在当前分享名单中",
                    existing_access_level=access_level,
                )
            elif access_level:
                source_label = "角色" if "role" in sources else "部门"
                item.update(
                    share_status="inherited",
                    share_status_label="已分享",
                    share_disabled=access_level == "editor",
                    share_reason=f"该用户已经通过{source_label}获得{('编辑' if access_level == 'editor' else '只读')}权限",
                    existing_access_level=access_level,
                    upgrade_required=access_level == "viewer",
                )
            else:
                readonly_source = _readonly_access_source(kb, target_user)
                if readonly_source:
                    source, label = readonly_source
                    item.update(
                        share_status=source,
                        share_status_label=label,
                        share_reason=f"该用户{label}，仅允许升级为编辑权限",
                        existing_access_level="viewer",
                        upgrade_required=True,
                    )
        elif exact_rows:
            item.update(
                share_status="direct",
                share_status_label="已分享",
                share_disabled=True,
                share_reason="该用户已经在当前分享名单中",
                existing_access_level=exact_rows[0].get("access_level") or "viewer",
            )
        annotated.append(item)

    return True, {**result, "items": annotated}


def get_share_options(
    ruoyi_token: str,
    target_type: str,
    keyword: str = "",
    page: int = 1,
    page_size: int = 20,
    dataset_id: str = "",
    tenant_id: str = "",
    department_id: str = "",
):
    result = {"items": [], "total": 0}
    loaded_from_ruoyi = False
    if ruoyi_token:
        try:
            result = search_share_options(
                target_type,
                ruoyi_token,
                keyword,
                page,
                page_size,
                department_id,
                all_departments=True,
            )
            loaded_from_ruoyi = True
        except ValueError:
            raise
        except Exception as exc:
            logging.warning("Failed to load RuoYi share options, fallback to local users: %s", exc)
    if not loaded_from_ruoyi:
        result = _search_local_share_options(target_type, keyword, page, page_size)
    if dataset_id:
        return _annotate_dataset_share_options(dataset_id, tenant_id, target_type, result)
    return True, result



def get_dataset_acl(dataset_id: str, tenant_id: str):
    if not _can_manage_dataset_acl(dataset_id, tenant_id):
        return False, f"User '{tenant_id}' lacks permission for dataset '{dataset_id}'"
    return True, KnowledgebaseAclService.list_by_kb_id(dataset_id)


def _validate_dataset_acl_recipients(dataset_id: str, items: list[dict]) -> str:
    exists, kb = KnowledgebaseService.get_by_id(dataset_id)
    if not exists:
        return f"Dataset '{dataset_id}' does not exist"

    current_items = KnowledgebaseAclService.list_by_kb_id(dataset_id)
    current_keys = {
        (
            item.get("target_type"),
            item.get("target_id"),
            bool(item.get("include_children")),
        )
        for item in current_items
    }
    normalized_items = []
    seen_keys = set()
    for item in items or []:
        normalized = KnowledgebaseAclService.normalize_item(
            item,
            kb_id=dataset_id,
            created_by=str(getattr(kb, "tenant_id", "") or ""),
        )
        key = (
            normalized["target_type"],
            normalized["target_id"],
            bool(normalized["include_children"]),
        )
        if key in seen_keys:
            return f"分享对象重复：{normalized['target_name'] or normalized['target_id']}"
        seen_keys.add(key)
        normalized_items.append(normalized)

    users_by_subject_id = _share_option_user_map()
    inherited_rows = [
        SimpleNamespace(**item)
        for item in normalized_items
        if item["target_type"] in {"role", "dept"}
    ]
    conflicts = []
    for item in normalized_items:
        if item["target_type"] != "user":
            continue
        key = ("user", item["target_id"], False)
        if key in current_keys:
            continue
        target_user = users_by_subject_id.get(item["target_id"])
        if not target_user:
            continue

        target_name = item["target_name"] or item["target_id"]
        if str(getattr(target_user, "id", "") or "") == str(kb.tenant_id):
            conflicts.append((target_name, "知识库创建者"))
            continue

        subject = KnowledgebaseAclService.build_subject(target_user)
        matched_rows = [
            row
            for row in inherited_rows
            if KnowledgebaseAclService.row_matches_subject(row, subject)
        ]
        inherited_levels = {row.access_level for row in matched_rows}
        inherited_level = (
            "editor"
            if "editor" in inherited_levels
            else "viewer"
            if "viewer" in inherited_levels
            else None
        )
        source = ""
        if inherited_level:
            source_types = {row.target_type for row in matched_rows}
            source = "角色权限" if "role" in source_types else "部门权限"
        else:
            readonly_source = _readonly_access_source(kb, target_user)
            if readonly_source:
                source_code, _ = readonly_source
                source = {
                    "admin": "管理员只读权限",
                    "data_scope": "数据权限",
                    "team": "团队只读权限",
                }.get(source_code, source_code)
                inherited_level = "viewer"

        requested_level = item.get("access_level") or "viewer"
        already_sufficient = inherited_level == "editor" or (
            inherited_level == "viewer" and requested_level == "viewer"
        )
        if already_sufficient:
            conflicts.append((target_name, f"已有{source}"))

    if not conflicts:
        return ""
    details = "；".join(f"{name}（{reason}）" for name, reason in conflicts)
    return f"以下用户已经拥有相同或更高的知识库权限，无需重复分享：{details}"


def _embedding_model_ids_for_user(user) -> set[str]:
    try:
        success, result = model_config_service.list_models_for_scope(
            user,
            model_config_service.SCOPE_EFFECTIVE,
            LLMType.EMBEDDING,
        )
    except Exception:
        logging.exception(
            "Failed to resolve embedding models for knowledgebase share recipient: user_id=%s",
            getattr(user, "id", ""),
        )
        return set()
    if not success:
        return set()
    return {
        str(model.get("model_id") or "").strip()
        for model in result.get("models") or []
        if str(model.get("model_id") or "").strip()
    }


def _platform_embedding_recommendations(user) -> list[dict]:
    try:
        success, result = model_config_service.list_platform_models(user, LLMType.EMBEDDING)
    except Exception:
        logging.exception("Failed to load platform embedding recommendations")
        return []
    if not success:
        return []
    recommendations = []
    seen = set()
    for model in result.get("models") or []:
        model_id = str(model.get("model_id") or "").strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        recommendations.append(
            {
                "model_id": model_id,
                "name": str(model.get("name") or model.get("model_name") or model_id).strip(),
            }
        )
    return recommendations


def _knowledge_share_embedding_error(dataset_id: str, items: list[dict], actor) -> dict | None:
    exists, kb = KnowledgebaseService.get_by_id(dataset_id)
    if not exists:
        return {
            "code": "KNOWLEDGE_NOT_FOUND",
            "message": f"知识库不存在：{dataset_id}",
        }

    embedding_model = str(getattr(kb, "embd_id", "") or "").strip()
    if not embedding_model or not items:
        return None

    recommendations = _platform_embedding_recommendations(actor)
    recommendation_ids = {item["model_id"] for item in recommendations}
    if embedding_model in recommendation_ids or model_catalog_service.find_unified_model_owners(
        embedding_model,
        "embedding",
    ):
        parsed, _ = KnowledgebaseService.is_parsed_done(dataset_id)
        if parsed:
            return None
        return {
            "code": "KNOWLEDGE_REPARSE_REQUIRED",
            "message": "无法完成分享。知识库中仍有文件未完成解析，请等待全部文件解析完成后再分享。",
            "embedding_model": embedding_model,
            "missing_recipients": [],
            "recommended_models": recommendations,
        }

    normalized_items = [
        KnowledgebaseAclService.normalize_item(
            item,
            kb_id=dataset_id,
            created_by=str(getattr(kb, "tenant_id", "") or ""),
        )
        for item in items or []
    ]
    missing_recipients = []
    matched_user_ids = set()
    users = list(_get_local_synced_users() or [])

    for item in normalized_items:
        target_type = item["target_type"]
        target_name = item.get("target_name") or item["target_id"]
        if target_type in {"dept", "role"}:
            missing_recipients.append(
                {
                    "target_type": target_type,
                    "target_id": item["target_id"],
                    "target_name": target_name,
                    "reason": "部门或角色成员可能变化，只能分享使用统一平台模型解析的知识库",
                }
            )
            continue

        matched_users = [
            user
            for user in users
            if KnowledgebaseAclService.row_matches_subject(
                SimpleNamespace(**item),
                KnowledgebaseAclService.build_subject(user),
            )
        ]
        if not matched_users:
            missing_recipients.append(
                {
                    "target_type": target_type,
                    "target_id": item["target_id"],
                    "target_name": target_name,
                    "reason": "用户尚未同步到知识库平台，无法确认其模型权限",
                }
            )
            continue

        for user in matched_users:
            user_id = str(getattr(user, "id", "") or "").strip()
            if not user_id or user_id in matched_user_ids or user_id == str(getattr(kb, "tenant_id", "") or ""):
                continue
            matched_user_ids.add(user_id)
            if embedding_model in _embedding_model_ids_for_user(user):
                continue
            missing_recipients.append(
                {
                    "target_type": "user",
                    "target_id": str(getattr(user, "ruoyi_user_id", "") or user_id),
                    "target_name": str(
                        getattr(user, "nickname", "")
                        or getattr(user, "name", "")
                        or getattr(user, "id_card", "")
                        or target_name
                    ),
                    "reason": "无法使用当前知识库的 Embedding 模型",
                }
            )

    if not missing_recipients:
        parsed, _ = KnowledgebaseService.is_parsed_done(dataset_id)
        if parsed:
            return None
        return {
            "code": "KNOWLEDGE_REPARSE_REQUIRED",
            "message": "无法完成分享。知识库中仍有文件未完成解析，请等待全部文件解析完成后再分享。",
            "embedding_model": embedding_model,
            "missing_recipients": [],
            "recommended_models": recommendations,
        }

    names = [item["target_name"] for item in missing_recipients]
    visible_names = "、".join(names[:8])
    if len(names) > 8:
        visible_names += f" 等 {len(names)} 个对象"
    if recommendations:
        recommended_text = "、".join(item["name"] for item in recommendations[:5])
        recommendation_message = f"推荐统一平台模型：{recommended_text}。"
    else:
        recommendation_message = "当前尚未配置统一平台 Embedding 模型，请联系管理员配置。"
    return {
        "code": "KNOWLEDGE_EMBEDDING_ACCESS_REQUIRED",
        "message": (
            f"无法完成分享。{visible_names}无法使用当前知识库的 Embedding 模型“{embedding_model}”。"
            "请先使用所有人均可访问的统一平台 Embedding 模型重新解析知识库，解析完成后再分享。"
            f"{recommendation_message}"
        ),
        "embedding_model": embedding_model,
        "missing_recipients": missing_recipients,
        "recommended_models": recommendations,
    }


def update_dataset_acl(dataset_id: str, tenant_id: str, items: list[dict], normal_role_sync: dict | None = None):
    if not _can_manage_dataset_acl(dataset_id, tenant_id):
        return False, f"User '{tenant_id}' lacks permission for dataset '{dataset_id}'"
    if not KnowledgebaseApprovalService.dataset_is_approved(dataset_id):
        return False, "知识库尚未审批通过，不能分享"
    validation_error = _validate_dataset_acl_recipients(dataset_id, items or [])
    if validation_error:
        return False, validation_error
    ok, user = UserService.get_by_id(tenant_id)
    if not ok or not user:
        return False, "当前用户不存在"
    embedding_error = _knowledge_share_embedding_error(dataset_id, items or [], user)
    if embedding_error:
        return False, embedding_error
    return True, KnowledgebaseAclService.replace_by_kb_id(dataset_id, items or [], tenant_id)


def preview_normal_role_sync(dataset_id: str, tenant_id: str, items: list[dict]):
    if not _can_manage_dataset_acl(dataset_id, tenant_id):
        return False, f"User '{tenant_id}' lacks permission for dataset '{dataset_id}'"
    ok, user = UserService.get_by_id(tenant_id)
    if not ok or not user:
        return False, "Current user was not found"
    try:
        return True, KnowledgebaseNormalRoleSyncService.preview(dataset_id, user, items or [])
    except ValueError as exc:
        return False, str(exc)


def get_normal_role_sync_status(dataset_id: str, tenant_id: str):
    if not _can_manage_dataset_acl(dataset_id, tenant_id):
        return False, f"User '{tenant_id}' lacks permission for dataset '{dataset_id}'"
    return True, KnowledgebaseNormalRoleSyncService.refresh_status(dataset_id)


def start_normal_role_sync(dataset_id: str, tenant_id: str, config: dict | None = None):
    if not _can_manage_dataset_acl(dataset_id, tenant_id):
        return False, f"User '{tenant_id}' lacks permission for dataset '{dataset_id}'"
    ok, user = UserService.get_by_id(tenant_id)
    if not ok or not user:
        return False, "Current user was not found"
    try:
        return True, KnowledgebaseNormalRoleSyncService.start_sync(dataset_id, user, config or {})
    except ValueError as exc:
        return False, str(exc)


async def get_knowledge_graph(dataset_id: str, tenant_id: str):
    """
    Get knowledge graph for a dataset.

    :param dataset_id: dataset ID
    :param tenant_id: tenant ID
    :return: (success, result) or (success, error_message)
    """
    if not KnowledgebaseService.accessible(dataset_id, tenant_id):
        return False, "No authorization."
    _, kb = KnowledgebaseService.get_by_id(dataset_id)

    req = {"kb_id": [dataset_id], "knowledge_graph_kwd": ["graph"]}

    obj = {"graph": {}, "mind_map": {}}
    from rag.nlp import search

    if not settings.docStoreConn.index_exist(search.index_name(kb.tenant_id), dataset_id):
        return True, obj
    sres = await settings.retriever.search(req, search.index_name(kb.tenant_id), [dataset_id])
    if not len(sres.ids):
        return True, obj

    for id in sres.ids[:1]:
        ty = sres.field[id]["knowledge_graph_kwd"]
        try:
            content_json = json.loads(sres.field[id]["content_with_weight"])
        except Exception:
            continue

        obj[ty] = content_json

    if "nodes" in obj["graph"]:
        obj["graph"]["nodes"] = sorted(obj["graph"]["nodes"], key=lambda x: x.get("pagerank", 0), reverse=True)[:256]
        if "edges" in obj["graph"]:
            node_id_set = {o["id"] for o in obj["graph"]["nodes"]}
            filtered_edges = [o for o in obj["graph"]["edges"] if o["source"] != o["target"] and o["source"] in node_id_set and o["target"] in node_id_set]
            obj["graph"]["edges"] = sorted(filtered_edges, key=lambda x: x.get("weight", 0), reverse=True)[:128]
    return True, obj


def delete_knowledge_graph(dataset_id: str, tenant_id: str):
    """
    Delete knowledge graph for a dataset.

    :param dataset_id: dataset ID
    :param tenant_id: tenant ID
    :return: (success, result) or (success, error_message)
    """
    if not KnowledgebaseService.editable(dataset_id, tenant_id):
        return False, "No authorization."
    _, kb = KnowledgebaseService.get_by_id(dataset_id)
    from rag.nlp import search
    from rag.graphrag.phase_markers import clear_phase_markers
    settings.docStoreConn.delete({"knowledge_graph_kwd": ["graph", "subgraph", "entity", "relation", "community_report"]},
                                 search.index_name(kb.tenant_id), dataset_id)
    # Wiping the graph invalidates any phase-completion markers used to
    # short-circuit resolution / community detection on resume.
    clear_phase_markers(dataset_id)
    KnowledgebaseService.update_by_id(
        kb.id,
        {"graphrag_task_id": "", "graphrag_task_finish_at": None},
    )

    return True, True


def run_index(dataset_id: str, tenant_id: str, index_type: str):
    """
    Run an indexing task (graph/raptor/mindmap) for a dataset.

    :param dataset_id: dataset ID
    :param tenant_id: tenant ID
    :param index_type: one of "graph", "raptor", "mindmap"
    :return: (success, result) or (success, error_message)
    """
    if index_type not in _VALID_INDEX_TYPES:
        return False, f"Invalid index type '{index_type}'. Must be one of {sorted(_VALID_INDEX_TYPES)}"

    if not dataset_id:
        return False, 'Lack of "Dataset ID"'
    if not KnowledgebaseService.editable(dataset_id, tenant_id):
        return False, "No authorization."

    ok, kb = KnowledgebaseService.get_by_id(dataset_id)
    if not ok:
        return False, "Invalid Dataset ID"
    if not KnowledgebaseApprovalService.dataset_is_approved(dataset_id):
        return False, "知识库尚未审批通过，不能执行索引任务"

    task_type = _INDEX_TYPE_TO_TASK_TYPE[index_type]
    task_id_field = _INDEX_TYPE_TO_TASK_ID_FIELD[index_type]
    display_name = _INDEX_TYPE_TO_DISPLAY_NAME[index_type]

    existing_task_id = getattr(kb, task_id_field, None)
    if existing_task_id:
        ok, task = TaskService.get_by_id(existing_task_id)
        if not ok:
            logging.warning(f"A valid {display_name} task id is expected for Dataset {dataset_id}")

        if task and task.progress not in [-1, 1]:
            return False, f"Task {existing_task_id} in progress with status {task.progress}. A {display_name} Task is already running."

    documents, _ = DocumentService.get_by_kb_id(
        kb_id=dataset_id,
        page_number=0,
        items_per_page=0,
        orderby="create_time",
        desc=False,
        keywords="",
        run_status=[],
        types=[],
        suffix=[],
    )
    if not documents:
        return False, f"No documents in Dataset {dataset_id}"

    sample_document = documents[0]
    document_ids = [document["id"] for document in documents]

    task_id = queue_raptor_o_graphrag_tasks(sample_doc=sample_document, ty=task_type, priority=0, fake_doc_id=GRAPH_RAPTOR_FAKE_DOC_ID, doc_ids=list(document_ids))

    if not KnowledgebaseService.update_by_id(kb.id, {task_id_field: task_id}):
        logging.warning(f"Cannot save {task_id_field} for Dataset {dataset_id}")

    return True, {"task_id": task_id}


def trace_index(dataset_id: str, tenant_id: str, index_type: str):
    """
    Trace an indexing task (graph/raptor/mindmap) for a dataset.

    :param dataset_id: dataset ID
    :param tenant_id: tenant ID
    :param index_type: one of "graph", "raptor", "mindmap"
    :return: (success, result) or (success, error_message)
    """
    if index_type not in _VALID_INDEX_TYPES:
        return False, f"Invalid index type '{index_type}'. Must be one of {sorted(_VALID_INDEX_TYPES)}"

    if not dataset_id:
        return False, 'Lack of "Dataset ID"'

    if not KnowledgebaseService.accessible(dataset_id, tenant_id):
        return False, "No authorization."

    ok, kb = KnowledgebaseService.get_by_id(dataset_id)
    if not ok:
        return False, "Invalid Dataset ID"

    task_id_field = _INDEX_TYPE_TO_TASK_ID_FIELD[index_type]
    task_id = getattr(kb, task_id_field, None)
    if not task_id:
        return True, {}

    ok, task = TaskService.get_by_id(task_id)
    if not ok:
        return True, {}

    return True, task.to_dict()


def list_tags(dataset_id: str, tenant_id: str):
    """
    List tags for a dataset.

    :param dataset_id: dataset ID
    :param tenant_id: tenant ID
    :return: (success, result) or (success, error_message)
    """
    if not dataset_id:
        return False, 'Lack of "Dataset ID"'

    if not KnowledgebaseService.accessible(dataset_id, tenant_id):
        return False, "No authorization."

    ok, kb = KnowledgebaseService.get_by_id(dataset_id)
    if not ok:
        return False, "Invalid Dataset ID"
    doc_ids = _get_acl_doc_ids([dataset_id], tenant_id)
    return True, settings.retriever.all_tags(kb.tenant_id, [dataset_id], doc_ids=doc_ids)


def aggregate_tags(dataset_ids: list[str], tenant_id: str):
    """
    Aggregate tags across multiple datasets.

    :param dataset_ids: list of dataset IDs
    :param tenant_id: tenant ID
    :return: (success, result) or (success, error_message)
    """
    if not dataset_ids:
        return False, 'Lack of "dataset_ids"'

    for dataset_id in dataset_ids:
        if not KnowledgebaseService.accessible(dataset_id, tenant_id):
            return False, f"No authorization for dataset '{dataset_id}'"

    dataset_ids_by_tenant = {}
    for dataset_id in dataset_ids:
        ok, kb = KnowledgebaseService.get_by_id(dataset_id)
        if not ok:
            return False, f"Invalid Dataset ID '{dataset_id}'"
        dataset_ids_by_tenant.setdefault(kb.tenant_id, []).append(dataset_id)

    merged = {}
    for kb_tenant_id, kb_ids in dataset_ids_by_tenant.items():
        doc_ids = _get_acl_doc_ids(kb_ids, tenant_id)
        for tag, count in settings.retriever.all_tags(kb_tenant_id, kb_ids, doc_ids=doc_ids):
            merged[tag] = merged.get(tag, 0) + count

    return True, [{"value": tag, "count": count} for tag, count in merged.items()]


def get_flattened_metadata(dataset_ids: list[str], tenant_id: str):
    """
    Get flattened metadata for datasets.

    :param dataset_ids: list of dataset IDs
    :param tenant_id: tenant ID
    :return: (success, result) or (success, error_message)
    """
    if not dataset_ids:
        return False, 'Lack of "dataset_ids"'

    for dataset_id in dataset_ids:
        if not KnowledgebaseService.accessible(dataset_id, tenant_id):
            return False, f"No authorization for dataset '{dataset_id}'"

    from api.db.services.doc_metadata_service import DocMetadataService

    doc_ids = _get_acl_doc_ids(dataset_ids, tenant_id)
    return True, DocMetadataService.get_flatted_meta_by_kbs(dataset_ids, doc_ids=doc_ids)


def get_auto_metadata(dataset_id: str, tenant_id: str):
    """
    Get auto-metadata configuration for a dataset.

    :param dataset_id: dataset ID
    :param tenant_id: tenant ID
    :return: (success, result) or (success, error_message)
    """
    ok, kb = KnowledgebaseService.get_by_id(dataset_id)
    if not ok or not KnowledgebaseService.accessible(dataset_id, tenant_id):
        return False, f"User '{tenant_id}' lacks permission for dataset '{dataset_id}'"
    parser_cfg = kb.parser_config or {}
    return True, {"metadata": parser_cfg.get("metadata") or [], "built_in_metadata": parser_cfg.get("built_in_metadata") or []}


async def update_auto_metadata(dataset_id: str, tenant_id: str, cfg: dict):
    """
    Update auto-metadata configuration for a dataset.

    :param dataset_id: dataset ID
    :param tenant_id: tenant ID
    :param cfg: auto-metadata configuration
    :return: (success, result) or (success, error_message)
    """
    ok, kb = KnowledgebaseService.get_by_id(dataset_id)
    if not ok or not KnowledgebaseService.editable(dataset_id, tenant_id):
        return False, f"User '{tenant_id}' lacks permission for dataset '{dataset_id}'"
    if not KnowledgebaseApprovalService.dataset_is_approved(dataset_id):
        return False, "知识库尚未审批通过，不能修改配置"

    parser_cfg = kb.parser_config or {}
    parser_cfg["metadata"] = cfg.get("metadata")
    parser_cfg["built_in_metadata"] = cfg.get("built_in_metadata")

    if not KnowledgebaseService.update_by_id(kb.id, {"parser_config": parser_cfg}):
        return False, "Update auto-metadata error.(Database error)"

    return True, cfg


def delete_tags(dataset_id: str, tenant_id: str, tags: list[str]):
    """
    Delete tags from a dataset.

    :param dataset_id: dataset ID
    :param tenant_id: tenant ID
    :param tags: list of tags to delete
    :return: (success, result) or (success, error_message)
    """
    if not dataset_id:
        return False, 'Lack of "Dataset ID"'

    if not KnowledgebaseService.editable(dataset_id, tenant_id):
        return False, "No authorization."

    ok, kb = KnowledgebaseService.get_by_id(dataset_id)
    if not ok:
        return False, "Invalid Dataset ID"
    if not KnowledgebaseApprovalService.dataset_is_approved(dataset_id):
        return False, "知识库尚未审批通过，不能修改标签"

    from rag.nlp import search

    for t in tags:
        settings.docStoreConn.update({"tag_kwd": t, "kb_id": [dataset_id]}, {"remove": {"tag_kwd": t}}, search.index_name(kb.tenant_id), dataset_id)

    return True, {}


def list_ingestion_logs(
    dataset_id: str,
    tenant_id: str,
    page: int,
    page_size: int,
    orderby: str,
    desc: bool,
    operation_status: list = None,
    create_date_from: str = None,
    create_date_to: str = None,
    log_type: str = "dataset",
    keywords: str = None,
):
    """
    List ingestion logs for a dataset.

    :param dataset_id: dataset ID
    :param tenant_id: tenant ID
    :param page: page number
    :param page_size: items per page
    :param orderby: order by field
    :param desc: descending order
    :param operation_status: filter by operation status
    :param create_date_from: filter start date
    :param create_date_to: filter end date
    :param log_type: "dataset" or "file"
    :param keywords: search keywords for file logs
    :return: (success, result) or (success, error_message)
    """
    if not dataset_id:
        return False, 'Lack of "Dataset ID"'

    if not KnowledgebaseService.accessible(dataset_id, tenant_id):
        return False, "No authorization."

    from api.db.services.pipeline_operation_log_service import PipelineOperationLogService

    allowed_log_types = {"dataset", "file"}
    if log_type not in allowed_log_types:
        logging.warning(
            "list_ingestion_logs invalid log_type: dataset_id=%s tenant_id=%s log_type=%s",
            dataset_id,
            tenant_id,
            log_type,
        )
        return False, 'Invalid "log_type", expected "dataset" or "file"'

    logging.info(
        "list_ingestion_logs: dataset_id=%s tenant_id=%s log_type=%s page=%s page_size=%s",
        dataset_id,
        tenant_id,
        log_type,
        page,
        page_size,
    )

    if log_type == "file":
        logs, total = PipelineOperationLogService.get_file_logs_by_kb_id(dataset_id, page, page_size, orderby, desc, keywords, operation_status or [], None, None, create_date_from, create_date_to)
    else:
        logs, total = PipelineOperationLogService.get_dataset_logs_by_kb_id(dataset_id, page, page_size, orderby, desc, operation_status or [], create_date_from, create_date_to, keywords)
    return True, {"total": total, "logs": logs}


def get_ingestion_log(dataset_id: str, tenant_id: str, log_id: str):
    """
    Get a single ingestion log.

    :param dataset_id: dataset ID
    :param tenant_id: tenant ID
    :param log_id: log ID
    :return: (success, result) or (success, error_message)
    """
    if not dataset_id:
        return False, 'Lack of "Dataset ID"'

    if not KnowledgebaseService.accessible(dataset_id, tenant_id):
        return False, "No authorization."

    from api.db.services.pipeline_operation_log_service import PipelineOperationLogService

    fields = PipelineOperationLogService.get_dataset_logs_fields()
    log = PipelineOperationLogService.model.select(*fields).where((PipelineOperationLogService.model.id == log_id) & (PipelineOperationLogService.model.kb_id == dataset_id)).first()
    if not log:
        return False, "Log not found"

    return True, log.to_dict()


def delete_index(dataset_id: str, tenant_id: str, index_type: str, wipe: bool = True):
    """
    Delete an indexing task (graph/raptor/mindmap) for a dataset.

    :param dataset_id: dataset ID
    :param tenant_id: tenant ID
    :param index_type: one of "graph", "raptor", "mindmap"
    :param wipe: when True (default) the persisted artefacts (graph rows,
        raptor summaries) are removed from the doc store and any GraphRAG
        phase-completion markers are cleared.  Pass False to cancel the
        running task while keeping prior progress so it can be resumed.
    :return: (success, result) or (success, error_message)
    """
    if index_type not in _VALID_INDEX_TYPES:
        return False, f"Invalid index type '{index_type}'. Must be one of {sorted(_VALID_INDEX_TYPES)}"

    if not dataset_id:
        return False, 'Lack of "Dataset ID"'

    if not KnowledgebaseService.editable(dataset_id, tenant_id):
        return False, "No authorization."

    ok, kb = KnowledgebaseService.get_by_id(dataset_id)
    if not ok:
        return False, "Invalid Dataset ID"
    if not KnowledgebaseApprovalService.dataset_is_approved(dataset_id):
        return False, "知识库尚未审批通过，不能删除索引任务"

    task_id_field = _INDEX_TYPE_TO_TASK_ID_FIELD[index_type]
    task_finish_at_field = f"{task_id_field.replace('_task_id', '_task_finish_at')}"
    task_id = getattr(kb, task_id_field, None)

    logging.info("delete_index: dataset=%s index_type=%s wipe=%s", dataset_id, index_type, wipe)

    if task_id:
        from rag.utils.redis_conn import REDIS_CONN

        try:
            REDIS_CONN.set(f"{task_id}-cancel", "x")
        except Exception as e:
            logging.exception(e)
        TaskService.delete_by_id(task_id)

    if wipe and index_type == "graph":
        from rag.nlp import search
        from rag.graphrag.phase_markers import clear_phase_markers
        settings.docStoreConn.delete({"knowledge_graph_kwd": ["graph", "subgraph", "entity", "relation", "community_report"]},
                                     search.index_name(kb.tenant_id), dataset_id)
        # Wiping the graph invalidates any phase-completion markers used to
        # short-circuit resolution / community detection on resume.
        clear_phase_markers(dataset_id)
        logging.info("delete_index: cleared GraphRAG artefacts and phase markers for dataset=%s", dataset_id)
    elif wipe and index_type == "raptor":
        from rag.nlp import search

        settings.docStoreConn.delete({"raptor_kwd": ["raptor"]}, search.index_name(kb.tenant_id), dataset_id)

    KnowledgebaseService.update_by_id(kb.id, {task_id_field: "", task_finish_at_field: None})
    return True, {}


def run_embedding(dataset_id: str, tenant_id: str):
    """
    Run embedding for all documents in a dataset.

    :param dataset_id: dataset ID
    :param tenant_id: tenant ID
    :return: (success, result) or (success, error_message)
    """
    if not dataset_id:
        return False, 'Lack of "Dataset ID"'

    if not KnowledgebaseService.editable(dataset_id, tenant_id):
        return False, "No authorization."

    ok, kb = KnowledgebaseService.get_by_id(dataset_id)
    if not ok:
        return False, "Invalid Dataset ID"
    if not KnowledgebaseApprovalService.dataset_is_approved(dataset_id):
        return False, "知识库尚未审批通过，不能解析文档"

    documents, _ = DocumentService.get_by_kb_id(
        kb_id=dataset_id,
        page_number=0,
        items_per_page=0,
        orderby="create_time",
        desc=False,
        keywords="",
        run_status=[],
        types=[],
        suffix=[],
    )
    documents = [
        document
        for document in documents
        if document.get("approval_status", "approved") == "approved"
    ]
    if not documents:
        return False, f"No documents in Dataset {dataset_id}"

    kb_table_num_map = {}
    for doc in documents:
        doc["tenant_id"] = kb.tenant_id
        DocumentService.run(kb.tenant_id, doc, kb_table_num_map)

    return True, {"scheduled_count": len(documents)}


def rename_tag(dataset_id: str, tenant_id: str, from_tag: str, to_tag: str):
    """
    Rename a tag in a dataset.

    :param dataset_id: dataset ID
    :param tenant_id: tenant ID
    :param from_tag: original tag name
    :param to_tag: new tag name
    :return: (success, result) or (success, error_message)
    """
    if not dataset_id:
        return False, 'Lack of "Dataset ID"'

    if not KnowledgebaseService.editable(dataset_id, tenant_id):
        return False, "No authorization."

    ok, kb = KnowledgebaseService.get_by_id(dataset_id)
    if not ok:
        return False, "Invalid Dataset ID"
    if not KnowledgebaseApprovalService.dataset_is_approved(dataset_id):
        return False, "知识库尚未审批通过，不能修改标签"

    from rag.nlp import search

    settings.docStoreConn.update({"tag_kwd": from_tag, "kb_id": [dataset_id]}, {"remove": {"tag_kwd": from_tag.strip()}, "add": {"tag_kwd": to_tag}}, search.index_name(kb.tenant_id), dataset_id)

    return True, {"from": from_tag, "to": to_tag}


async def search(dataset_id: str, tenant_id: str, req: dict):
    """
    Search (retrieval test) within a dataset.

    :param dataset_id: dataset ID
    :param tenant_id: tenant ID
    :param req: search request
    :return: (success, result) or (success, error_message)
    """
    from api.db.joint_services.tenant_model_service import get_tenant_default_model_by_type
    from api.db.services.doc_metadata_service import DocMetadataService
    from api.db.services.llm_service import LLMBundle
    from api.db.services.search_service import SearchService
    from common.constants import LLMType
    from common.metadata_utils import apply_meta_data_filter
    from rag.app.tag import label_question
    from rag.prompts.generator import cross_languages, keyword_extraction

    logging.debug(
        "search(dataset=%s, tenant=%s, question_len=%s)",
        dataset_id,
        tenant_id,
        len(req.get("question", "")),
    )

    page = int(req.get("page", 1))
    size = int(req.get("size", 30))
    question = req.get("question", "")
    doc_ids = req.get("doc_ids", [])
    use_kg = req.get("use_kg", False)
    similarity_threshold = float(req.get("similarity_threshold", 0.0))
    vector_similarity_weight = float(req.get("vector_similarity_weight", 0.3))
    top = max(1, min(int(req.get("top_k", 1024)), 2048))
    langs = req.get("cross_languages", [])

    if not KnowledgebaseService.accessible(dataset_id, tenant_id):
        logging.warning("search access denied: dataset=%s tenant=%s", dataset_id, tenant_id)
        return False, "Only owner of dataset authorized for this operation."
    if not KnowledgebaseApprovalService.dataset_is_approved(dataset_id):
        return False, "DATASET_APPROVAL_PENDING"

    e, kb = KnowledgebaseService.get_by_id(dataset_id)
    if not e:
        logging.warning("search dataset not found: dataset=%s", dataset_id)
        return False, "Dataset not found!"

    if doc_ids is not None and not isinstance(doc_ids, list):
        return False, "`doc_ids` should be a list"
    local_doc_ids = _get_acl_doc_ids([dataset_id], tenant_id, doc_ids)

    meta_data_filter = {}
    search_id = req.get("search_id", "")
    search_config = {}
    chat_mdl = None
    if search_id:
        search_detail = SearchService.get_detail(search_id)
        if not search_detail:
            logging.warning("search config not found: search_id=%s", search_id)
            return False, "Invalid search_id"
        search_config = search_detail.get("search_config", {})
        meta_data_filter = search_config.get("meta_data_filter", {})
        similarity_threshold = float(search_config.get("similarity_threshold", similarity_threshold))
        vector_similarity_weight = float(search_config.get("vector_similarity_weight", vector_similarity_weight))
        top = max(1, min(int(search_config.get("top_k", top)), 2048))
        use_kg = search_config.get("use_kg", use_kg)
        langs = search_config.get("cross_languages", langs)
        logging.debug(
            "Dataset search loaded Search config: search_id=%s dataset_id=%s "
            "vector_similarity_weight=%s full_text_weight=%s similarity_threshold=%s top_k=%s",
            search_id,
            dataset_id,
            vector_similarity_weight,
            1 - vector_similarity_weight,
            similarity_threshold,
            top,
        )
        if meta_data_filter.get("method") in ["auto", "semi_auto"]:
            chat_id = search_config.get("chat_id", "")
            if chat_id:
                chat_model_config = get_model_config_from_provider_instance(tenant_id, LLMType.CHAT, search_config["chat_id"])
            else:
                chat_model_config = get_tenant_default_model_by_type(tenant_id, LLMType.CHAT)
            chat_mdl = LLMBundle(tenant_id, chat_model_config)
    else:
        meta_data_filter = req.get("meta_data_filter") or {}
        if meta_data_filter.get("method") in ["auto", "semi_auto"]:
            chat_model_config = get_tenant_default_model_by_type(tenant_id, LLMType.CHAT)
            chat_mdl = LLMBundle(tenant_id, chat_model_config)

    if meta_data_filter:
        local_doc_ids = await apply_meta_data_filter(
            meta_data_filter,
            None,
            question,
            chat_mdl,
            local_doc_ids,
            kb_ids=[dataset_id],
            metas_loader=lambda: DocMetadataService.get_flatted_meta_by_kbs([dataset_id], doc_ids=_get_acl_doc_ids([dataset_id], tenant_id)),
        )
        local_doc_ids = _get_acl_doc_ids([dataset_id], tenant_id, local_doc_ids)

    tenant_ids = [kb.tenant_id]

    _question = question
    if langs:
        _question = await cross_languages(kb.tenant_id, None, _question, langs)
    if kb.embd_id:
        embd_owner_tenant_id, embd_model_config = get_model_config_from_provider_instance_with_fallback(kb.tenant_id, LLMType.EMBEDDING, kb.embd_id)
    else:
        embd_owner_tenant_id = kb.tenant_id
        embd_model_config = get_tenant_default_model_by_type(kb.tenant_id, LLMType.EMBEDDING)
    embd_mdl = LLMBundle(embd_owner_tenant_id, embd_model_config)

    rerank_mdl = None
    rerank_id = search_config.get("rerank_id") or req.get("rerank_id")
    if rerank_id:
        rerank_owner_tenant_id, rerank_model_config = get_model_config_from_provider_instance_with_fallback(
            kb.tenant_id,
            LLMType.RERANK.value,
            rerank_id,
        )
        rerank_mdl = LLMBundle(rerank_owner_tenant_id, rerank_model_config)

    if search_config.get("keyword", req.get("keyword", False)):
        default_chat_model_config = get_tenant_default_model_by_type(kb.tenant_id, LLMType.CHAT)
        chat_mdl = LLMBundle(kb.tenant_id, default_chat_model_config)
        _question += await keyword_extraction(chat_mdl, _question)

    labels = label_question(_question, [kb])
    ranks = await settings.retriever.retrieval(
        _question,
        embd_mdl,
        tenant_ids,
        [dataset_id],
        page,
        size,
        similarity_threshold,
        vector_similarity_weight,
        doc_ids=local_doc_ids,
        top=top,
        rerank_mdl=rerank_mdl,
        rank_feature=labels,
        trace_id=search_id,
    )

    if use_kg:
        try:
            default_chat_model_config = get_tenant_default_model_by_type(tenant_id, LLMType.CHAT)
            ck = await settings.kg_retriever.retrieval(_question, tenant_ids, [dataset_id], embd_mdl, LLMBundle(kb.tenant_id, default_chat_model_config))
            if ck["content_with_weight"]:
                ranks["chunks"].insert(0, ck)
        except Exception:
            logging.warning("search KG retrieval failed: dataset=%s tenant=%s", dataset_id, tenant_id, exc_info=True)
    ranks["chunks"] = settings.retriever.retrieval_by_children(ranks["chunks"], tenant_ids)
    ranks["total"] = len(ranks["chunks"])

    for c in ranks["chunks"]:
        c.pop("vector", None)
    ranks["labels"] = labels

    return True, _normalize_search_result(ranks, [kb], size)


def check_embedding(dataset_id: str, tenant_id: str, req: dict):
    """
    Check embedding model compatibility by sampling random chunks,
    re-embedding them with the new model, and computing cosine similarity.

    :param dataset_id: dataset ID
    :param tenant_id: tenant ID
    :param req: request body with embd_id
    :return: (success, result) or (success, error_message)
    """
    import random

    import numpy as np
    from common.constants import RetCode
    from common.doc_store.doc_store_base import OrderByExpr
    from rag.nlp import search

    from api.db.services.llm_service import LLMBundle
    from common.constants import LLMType

    def _guess_vec_field(src: dict):
        for k in src or {}:
            if k.endswith("_vec"):
                return k
        return None

    def _as_float_vec(v):
        if v is None:
            return []
        if isinstance(v, str):
            return [float(x) for x in v.split("\t") if x != ""]
        if isinstance(v, (list, tuple, np.ndarray)):
            return [float(x) for x in v]
        return []

    def _to_1d(x):
        a = np.asarray(x, dtype=np.float32)
        return a.reshape(-1)

    def _cos_sim(a, b, eps=1e-12):
        a = _to_1d(a)
        b = _to_1d(b)
        na = np.linalg.norm(a)
        nb = np.linalg.norm(b)
        if na < eps or nb < eps:
            return 0.0
        return float(np.dot(a, b) / (na * nb))

    def sample_random_chunks_with_vectors(
        docStoreConn,
        tenant_id: str,
        kb_id: str,
        n: int = 5,
        base_fields=("docnm_kwd", "doc_id", "content_with_weight", "page_num_int", "position_int", "top_int"),
    ):
        index_nm = search.index_name(tenant_id)

        res0 = docStoreConn.search(
            select_fields=[], highlight_fields=[],
            condition={"kb_id": kb_id, "available_int": 1},
            match_expressions=[], order_by=OrderByExpr(),
            offset=0, limit=1,
            index_names=index_nm, knowledgebase_ids=[kb_id],
        )
        total = docStoreConn.get_total(res0)
        if total <= 0:
            return []

        n = min(n, total)
        offsets = sorted(random.sample(range(min(total, 1000)), n))
        out = []

        for off in offsets:
            res1 = docStoreConn.search(
                select_fields=list(base_fields),
                highlight_fields=[],
                condition={"kb_id": kb_id, "available_int": 1},
                match_expressions=[], order_by=OrderByExpr(),
                offset=off, limit=1,
                index_names=index_nm, knowledgebase_ids=[kb_id],
            )
            ids = docStoreConn.get_doc_ids(res1)
            if not ids:
                continue

            cid = ids[0]
            full_doc = docStoreConn.get(cid, index_nm, [kb_id]) or {}
            vec_field = _guess_vec_field(full_doc)
            vec = _as_float_vec(full_doc.get(vec_field))

            out.append({
                "chunk_id": cid,
                "kb_id": kb_id,
                "doc_id": full_doc.get("doc_id"),
                "doc_name": full_doc.get("docnm_kwd"),
                "vector_field": vec_field,
                "vector_dim": len(vec),
                "vector": vec,
                "page_num_int": full_doc.get("page_num_int"),
                "position_int": full_doc.get("position_int"),
                "top_int": full_doc.get("top_int"),
                "content_with_weight": full_doc.get("content_with_weight") or "",
                "question_kwd": full_doc.get("question_kwd") or [],
            })
        return out

    def _clean(s: str):
        return re.sub(r"</?(table|td|caption|tr|th)( [^<>]{0,12})?>", " ", s or "").strip()

    if not dataset_id:
        return False, 'Lack of "Dataset ID"'

    if not KnowledgebaseService.accessible(dataset_id, tenant_id):
        return False, "No authorization."

    ok, kb = KnowledgebaseService.get_by_id(dataset_id)
    if not ok:
        return False, "Invalid Dataset ID"

    embd_id = req.get("embd_id", "")
    if not embd_id:
        return False, "`embd_id` is required."

    logging.info("check_embedding: dataset=%s tenant=%s embd_id=%s", dataset_id, tenant_id, embd_id)

    ok, err = verify_embedding_availability(embd_id, tenant_id)
    if not ok:
        return False, err

    embd_owner_tenant_id, embd_model_config = get_model_config_from_provider_instance_with_fallback(kb.tenant_id, LLMType.EMBEDDING, embd_id)
    emb_mdl = LLMBundle(embd_owner_tenant_id, embd_model_config)

    n = int(req.get("check_num", 5))
    samples = sample_random_chunks_with_vectors(settings.docStoreConn, tenant_id=kb.tenant_id, kb_id=dataset_id, n=n)
    logging.info("check_embedding: dataset=%s sampled=%d chunks", dataset_id, len(samples))

    results, eff_sims = [], []
    mode = "content_only"
    for ck in samples:
        title = ck.get("doc_name") or "Title"

        txt_in = "\n".join(ck.get("question_kwd") or []) or ck.get("content_with_weight") or ""
        txt_in = _clean(txt_in)
        if not txt_in:
            results.append({"chunk_id": ck["chunk_id"], "reason": "no_text"})
            continue

        if not ck.get("vector"):
            results.append({"chunk_id": ck["chunk_id"], "reason": "no_stored_vector"})
            continue

        try:
            v, _ = emb_mdl.encode([title, txt_in])
            assert len(v[1]) == len(ck["vector"]), (
                f"The dimension ({len(v[1])}) of given embedding model is different from the original ({len(ck['vector'])})"
            )
            sim_content = _cos_sim(v[1], ck["vector"])
            title_w = 0.1
            qv_mix = title_w * v[0] + (1 - title_w) * v[1]
            sim_mix = _cos_sim(qv_mix, ck["vector"])
            sim = sim_content
            mode = "content_only"
            if sim_mix > sim:
                sim = sim_mix
                mode = "title+content"
        except Exception as e:
            return False, f"Embedding failure. {e}"

        eff_sims.append(sim)
        results.append({
            "chunk_id": ck["chunk_id"],
            "doc_id": ck["doc_id"],
            "doc_name": ck["doc_name"],
            "vector_field": ck["vector_field"],
            "vector_dim": ck["vector_dim"],
            "cos_sim": round(sim, 6),
        })

    summary = {
        "kb_id": dataset_id,
        "model": embd_id,
        "sampled": len(samples),
        "valid": len(eff_sims),
        "avg_cos_sim": round(float(np.mean(eff_sims)) if eff_sims else 0.0, 6),
        "min_cos_sim": round(float(np.min(eff_sims)) if eff_sims else 0.0, 6),
        "max_cos_sim": round(float(np.max(eff_sims)) if eff_sims else 0.0, 6),
        "match_mode": mode,
    }

    data = {"summary": summary, "results": results}
    if not eff_sims:
        logging.warning("check_embedding: dataset=%s no comparable chunks", dataset_id)
        return False, "No embedded chunks are available to compare."
    if summary["avg_cos_sim"] >= 0.9:
        logging.info("check_embedding: dataset=%s compatible avg_cos_sim=%s valid=%d", dataset_id, summary["avg_cos_sim"], len(eff_sims))
        return True, data
    logging.warning("check_embedding: dataset=%s not_effective avg_cos_sim=%s valid=%d", dataset_id, summary["avg_cos_sim"], len(eff_sims))
    return "not_effective", {"code": RetCode.NOT_EFFECTIVE, "message": "Embedding model switch failed: the average similarity between old and new vectors is below 0.9, indicating incompatible vector spaces.", "data": data}


async def search_datasets(tenant_id: str, req: dict):
    """
    Search (retrieval test) across multiple datasets.

    :param tenant_id: tenant ID
    :param req: search request containing dataset_ids and other params
    :return: (success, result) or (success, error_message)
    """
    from api.db.joint_services.tenant_model_service import get_tenant_default_model_by_type
    from api.db.services.doc_metadata_service import DocMetadataService
    from api.db.services.llm_service import LLMBundle
    from api.db.services.search_service import SearchService
    from common.constants import LLMType
    from common.metadata_utils import apply_meta_data_filter
    from rag.app.tag import label_question
    from rag.prompts.generator import cross_languages, keyword_extraction

    usage_started = perf_counter()
    requested_kb_ids = list(dict.fromkeys(req.get("dataset_ids", [])))
    unapproved_kb_ids = [
        dataset_id for dataset_id in requested_kb_ids
        if not KnowledgebaseApprovalService.dataset_is_approved(dataset_id)
    ]
    if unapproved_kb_ids:
        logging.info("search_datasets contains unapproved datasets: datasets=%s tenant=%s", unapproved_kb_ids, tenant_id)
        return False, "DATASET_APPROVAL_PENDING"
    kb_ids, filtered_kb_ids = _resolve_accessible_dataset_ids(requested_kb_ids, tenant_id)
    page = int(req.get("page", 1))
    size = int(req.get("size", 30))
    question = req.get("question", "")
    doc_ids = req.get("doc_ids", [])
    use_kg = req.get("use_kg", False)
    similarity_threshold = float(req.get("similarity_threshold", 0.0))
    vector_similarity_weight = float(req.get("vector_similarity_weight", 0.3))
    top = max(1, min(int(req.get("top_k", 1024)), 2048))
    langs = req.get("cross_languages", [])

    logging.debug(
        "search_datasets(datasets=%s, tenant=%s, question_len=%s)",
        kb_ids,
        tenant_id,
        len(question),
    )

    if not kb_ids:
        logging.warning("search_datasets no accessible dataset: requested=%s tenant=%s", requested_kb_ids, tenant_id)
        return False, "NO_ACCESSIBLE_DATASET"
    if filtered_kb_ids:
        logging.info(
            "search_datasets filtered inaccessible datasets: requested=%s accessible=%s tenant=%s",
            requested_kb_ids,
            kb_ids,
            tenant_id,
        )

    kbs = KnowledgebaseService.get_by_ids(kb_ids)
    if not kbs:
        return False, "NO_ACCESSIBLE_DATASET"
    kb_map = {str(kb.id): kb for kb in kbs if getattr(kb, "id", None)}
    if kb_map:
        missing_kb_ids = [kb_id for kb_id in kb_ids if kb_id not in kb_map]
        filtered_kb_ids.extend(kb_id for kb_id in missing_kb_ids if kb_id not in filtered_kb_ids)
        kb_ids = [kb_id for kb_id in kb_ids if kb_id in kb_map]
        kbs = [kb_map[kb_id] for kb_id in kb_ids]
        if not kbs:
            return False, "NO_ACCESSIBLE_DATASET"

    source_kb_ids = list(kb_ids)
    empty_source_kb_ids = [
        str(kb.id)
        for kb in kbs
        if getattr(kb, "id", None) and _dataset_has_no_documents(kb)
    ]
    empty_source_kb_id_set = set(empty_source_kb_ids)
    searchable_source_kb_ids = [kb_id for kb_id in source_kb_ids if kb_id not in empty_source_kb_id_set]
    if empty_source_kb_ids:
        logging.info(
            "search_datasets skipping empty datasets: empty=%s requested=%s tenant=%s",
            empty_source_kb_ids,
            requested_kb_ids,
            tenant_id,
        )
    if not searchable_source_kb_ids:
        ranks = {
            "chunks": [],
            "total": 0,
            "doc_aggs": [],
            "labels": [],
            "validation": {
                "mixed_embedding": False,
                "rerank_configured": False,
                "unavailable_dataset_ids": [],
            },
        }
        if req.get("debug"):
            ranks["access"] = {
                "requested_dataset_ids": requested_kb_ids,
                "accessible_dataset_ids": source_kb_ids,
                "filtered_dataset_ids": filtered_kb_ids,
                "mode": "intersection",
            }
        await KnowledgebaseUsageService.safe_record_retrieval(
            kb_ids=source_kb_ids,
            caller_user_id=tenant_id,
            query_text=question,
            result=ranks,
            source=req.get("_usage_source") or "knowledge_search",
            duration_ms=(perf_counter() - usage_started) * 1000,
            request_id=req.get("_usage_request_id") or "",
            session_id=req.get("search_id") or "",
        )
        return True, ranks

    user_ok, user = UserService.get_by_id(tenant_id)
    if not user_ok or not user:
        # Keep service-level retrieval usable for legacy callers that do not load a User.
        from types import SimpleNamespace

        user = SimpleNamespace(id=tenant_id, ruoyi_roles=["admin"], is_superuser=False)
    effective = KnowledgebaseNormalRoleSyncService.resolve_effective_dataset_ids(searchable_source_kb_ids, user)
    kb_ids = effective["dataset_ids"]
    if not kb_ids:
        logging.warning(
            "search_datasets found no usable datasets: requested=%s user=%s unavailable=%s",
            searchable_source_kb_ids,
            tenant_id,
            effective.get("unavailable") or [],
        )
        return False, "NO_USABLE_DATASET"
    kbs = list(KnowledgebaseService.get_by_ids(kb_ids))
    if len(kbs) != len(kb_ids):
        return False, "NO_USABLE_DATASET"

    if doc_ids is not None and not isinstance(doc_ids, list):
        return False, "`doc_ids` should be a list"
    source_doc_ids = _get_acl_doc_ids(searchable_source_kb_ids, tenant_id, doc_ids)
    has_compatible_mapping = any(
        source_kb_id != effective_kb_id
        for source_kb_id, effective_kb_id in effective["mapping"].items()
    )
    local_doc_ids = (
        KnowledgebaseNormalRoleSyncService.map_document_ids(source_doc_ids, effective["mapping"])
        if has_compatible_mapping
        else source_doc_ids
    )

    meta_data_filter = {}
    search_id = req.get("search_id", "")
    search_config = {}
    chat_mdl = None
    if search_id:
        search_detail = SearchService.get_detail(search_id)
        if not search_detail:
            logging.warning("search config not found: search_id=%s", search_id)
            return False, "Invalid search_id"
        search_config = search_detail.get("search_config", {})
        meta_data_filter = search_config.get("meta_data_filter", {})
        similarity_threshold = float(search_config.get("similarity_threshold", similarity_threshold))
        vector_similarity_weight = float(search_config.get("vector_similarity_weight", vector_similarity_weight))
        top = max(1, min(int(search_config.get("top_k", top)), 2048))
        use_kg = search_config.get("use_kg", use_kg)
        langs = search_config.get("cross_languages", langs)
        logging.debug(
            "Dataset search loaded Search config: search_id=%s dataset_ids=%s "
            "vector_similarity_weight=%s full_text_weight=%s similarity_threshold=%s top_k=%s",
            search_id,
            kb_ids,
            vector_similarity_weight,
            1 - vector_similarity_weight,
            similarity_threshold,
            top,
        )
        if meta_data_filter.get("method") in ["auto", "semi_auto"]:
            chat_id = search_config.get("chat_id", "")
            if chat_id:
                chat_model_config = get_model_config_from_provider_instance(tenant_id, LLMType.CHAT, search_config["chat_id"])
            else:
                chat_model_config = get_tenant_default_model_by_type(tenant_id, LLMType.CHAT)
            chat_mdl = LLMBundle(tenant_id, chat_model_config)
    else:
        meta_data_filter = req.get("meta_data_filter") or {}
        if meta_data_filter.get("method") in ["auto", "semi_auto"]:
            chat_model_config = get_tenant_default_model_by_type(tenant_id, LLMType.CHAT)
            chat_mdl = LLMBundle(tenant_id, chat_model_config)

    if meta_data_filter:
        logging.debug(f"Metadata filter: {meta_data_filter}, question: {question}, chat_mdl={'None' if chat_mdl is None else chat_mdl.llm_name}")
        local_doc_ids = await apply_meta_data_filter(
            meta_data_filter,
            None,
            question,
            chat_mdl,
            local_doc_ids,
            kb_ids=kb_ids,
            metas_loader=lambda: DocMetadataService.get_flatted_meta_by_kbs(kb_ids, doc_ids=local_doc_ids),
        )

    tenant_ids = list(dict.fromkeys([kb.tenant_id for kb in kbs if kb.tenant_id]))
    if not tenant_ids:
        return False, "Datasets not found!"

    kb = kbs[0]
    _question = question
    if langs:
        _question = await cross_languages(kb.tenant_id, None, _question, langs)

    rerank_mdl = None
    rerank_id = search_config.get("rerank_id") or req.get("rerank_id")
    if rerank_id:
        rerank_owner_tenant_id, rerank_model_config = get_model_config_from_provider_instance_with_fallback(
            kb.tenant_id,
            LLMType.RERANK.value,
            rerank_id,
        )
        rerank_mdl = LLMBundle(rerank_owner_tenant_id, rerank_model_config)

    if search_config.get("keyword", req.get("keyword", False)):
        default_chat_model_config = get_tenant_default_model_by_type(kb.tenant_id, LLMType.CHAT)
        chat_mdl = LLMBundle(kb.tenant_id, default_chat_model_config)
        _question += await keyword_extraction(chat_mdl, _question)

    labels = label_question(_question, kbs)
    embedding_groups: dict[str, list[tuple[str, object]]] = {}
    for index, group_kb in enumerate(kbs):
        group_dataset_id = getattr(group_kb, "id", "") or (
            kb_ids[index] if index < len(kb_ids) else ""
        )
        if not group_dataset_id:
            continue
        group_key = group_kb.embd_id or f"__tenant_default__:{group_kb.tenant_id}"
        embedding_groups.setdefault(group_key, []).append((group_dataset_id, group_kb))

    if not embedding_groups:
        return False, "Datasets not found!"

    all_chunks, all_doc_aggs = [], []
    first_embedding_model = None
    for group_entries in embedding_groups.values():
        group_dataset_ids = [item[0] for item in group_entries]
        group_kbs = [item[1] for item in group_entries]
        group_kb = group_kbs[0]
        group_tenant_ids = list(dict.fromkeys(item.tenant_id for item in group_kbs if item.tenant_id))
        if group_kb.embd_id:
            embd_owner_tenant_id, embd_model_config = get_model_config_from_provider_instance_with_fallback(
                group_kb.tenant_id,
                LLMType.EMBEDDING,
                group_kb.embd_id,
            )
        else:
            embd_owner_tenant_id = group_kb.tenant_id
            embd_model_config = get_tenant_default_model_by_type(group_kb.tenant_id, LLMType.EMBEDDING)
        embd_mdl = LLMBundle(embd_owner_tenant_id, embd_model_config)
        if first_embedding_model is None:
            first_embedding_model = embd_mdl
        group_ranks = await settings.retriever.retrieval(
            _question,
            embd_mdl,
            group_tenant_ids,
            group_dataset_ids,
            page,
            max(size, min(top, size * 3)),
            similarity_threshold,
            vector_similarity_weight,
            doc_ids=local_doc_ids,
            top=top,
            rerank_mdl=rerank_mdl,
            rank_feature=labels,
            trace_id=search_id,
        )
        chunks = group_ranks.get("chunks") or []
        if len(embedding_groups) > 1 and rerank_mdl is None:
            scores = [float(chunk.get("similarity", 0) or 0) for chunk in chunks]
            if scores and max(scores) > min(scores):
                minimum, maximum = min(scores), max(scores)
                for chunk in chunks:
                    chunk["similarity"] = (float(chunk.get("similarity", 0) or 0) - minimum) / (maximum - minimum)
            elif scores:
                for chunk in chunks:
                    chunk["similarity"] = 1.0
        all_chunks.extend(chunks)
        all_doc_aggs.extend(group_ranks.get("doc_aggs") or [])

    deduped_chunks = {str(chunk.get("id") or chunk.get("chunk_id") or index): chunk for index, chunk in enumerate(all_chunks)}
    ranks = {
        "chunks": sorted(
            deduped_chunks.values(),
            key=lambda chunk: float(chunk.get("similarity", 0) or 0),
            reverse=True,
        ),
        "doc_aggs": all_doc_aggs,
    }

    if use_kg and len(embedding_groups) == 1 and first_embedding_model is not None:
        try:
            default_chat_model_config = get_tenant_default_model_by_type(tenant_id, LLMType.CHAT)
            ck = await settings.kg_retriever.retrieval(_question, tenant_ids, kb_ids, first_embedding_model, LLMBundle(kb.tenant_id, default_chat_model_config))
            if ck["content_with_weight"]:
                ranks["chunks"].insert(0, ck)
        except Exception:
            logging.warning("search_datasets KG retrieval failed: datasets=%s tenant=%s", kb_ids, tenant_id, exc_info=True)
    elif use_kg:
        logging.info("Skipping knowledge graph retrieval for mixed embedding groups: datasets=%s", kb_ids)
    ranks["chunks"] = settings.retriever.retrieval_by_children(ranks["chunks"], tenant_ids)
    ranks["total"] = len(ranks["chunks"])

    for c in ranks["chunks"]:
        c.pop("vector", None)
    ranks["labels"] = labels
    ranks = _normalize_search_result(ranks, kbs, size)
    ranks["validation"] = {
        "mixed_embedding": len(embedding_groups) > 1,
        "rerank_configured": rerank_mdl is not None,
        "unavailable_dataset_ids": effective["unavailable"],
    }
    if req.get("debug"):
        ranks["access"] = {
            "requested_dataset_ids": requested_kb_ids,
            "accessible_dataset_ids": source_kb_ids,
            "filtered_dataset_ids": filtered_kb_ids,
            "mode": "intersection",
        }

    await KnowledgebaseUsageService.safe_record_retrieval(
        kb_ids=source_kb_ids,
        caller_user_id=tenant_id,
        query_text=question,
        result=ranks,
        source=req.get("_usage_source") or "knowledge_search",
        duration_ms=(perf_counter() - usage_started) * 1000,
        request_id=req.get("_usage_request_id") or search_id,
        session_id=search_id,
        effective_mapping=effective.get("mapping") or {},
        embedding_model=",".join(sorted({str(kb.embd_id or "") for kb in kbs if kb.embd_id})),
        rerank_model=rerank_id or "",
    )

    return True, ranks
