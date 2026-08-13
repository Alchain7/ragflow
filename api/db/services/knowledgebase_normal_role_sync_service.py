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
"""Platform-compatible indexes for knowledge bases shared with normal roles."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import logging
from threading import Thread

from api.db.db_models import DB, Document, Knowledgebase, KnowledgebaseNormalRoleSync
from api.db.services.common_service import CommonService
from api.db.services.document_service import DocumentService
from api.db.services.knowledgebase_service import KnowledgebaseService
from api.db.services.knowledgebase_department_scope_service import KNOWLEDGE_DEPT_READ_PERMISSION
from api.db.services.user_service import UserService
from common import settings
from common.constants import LLMType, StatusEnum, TaskStatus
from common.misc_utils import get_uuid


SYNC_PENDING = "pending"
SYNCING = "syncing"
SYNC_READY = "ready"
SYNC_FAILED = "failed"
SYNC_NOT_REQUIRED = "not_required"

_COMPATIBILITY_MARKER = "_normal_role_compatibility"
_SOURCE_DOCUMENT_ID = "_normal_role_source_document_id"
_PRIVILEGED_ROLE_KEYS = {"admin", "editor"}


class KnowledgebaseNormalRoleSyncService(CommonService):
    model = KnowledgebaseNormalRoleSync

    @staticmethod
    def is_compatibility_dataset(kb) -> bool:
        parser_config = getattr(kb, "parser_config", None)
        if isinstance(kb, dict):
            parser_config = kb.get("parser_config")
        return bool(isinstance(parser_config, dict) and parser_config.get(_COMPATIBILITY_MARKER))

    @classmethod
    def _users(cls):
        try:
            return list(UserService.query(status=StatusEnum.VALID.value))
        except TypeError:
            return list(UserService.query())
        except Exception:
            logging.exception("Unable to load synced users for normal-role share inspection")
            return []

    @staticmethod
    def _is_normal_role_user(user) -> bool:
        roles = {str(role).lower() for role in (getattr(user, "ruoyi_roles", None) or [])}
        permissions = {
            str(permission).strip()
            for permission in (getattr(user, "ruoyi_permissions", None) or [])
            if str(permission).strip()
        }
        return (
            not getattr(user, "is_superuser", False)
            and not (roles & _PRIVILEGED_ROLE_KEYS)
            and KNOWLEDGE_DEPT_READ_PERMISSION not in permissions
        )

    @staticmethod
    def _matches_dept_target(user, target_id: str, include_children: bool) -> bool:
        department_id = str(getattr(user, "org_code", "") or "").strip()
        if target_id == department_id:
            return True
        if not include_children:
            return False
        ancestors = getattr(user, "ruoyi_dept_ancestors", None) or []
        if isinstance(ancestors, str):
            ancestors = ancestors.split(",")
        return target_id in {str(value).strip() for value in ancestors if str(value).strip()}

    @classmethod
    def acl_targets_include_normal_role(cls, items: list[dict] | None) -> bool:
        """Resolve direct users/departments locally and stay conservative when unknown."""
        users = cls._users()
        for item in items or []:
            target_type = str(item.get("target_type") or item.get("targetType") or "").strip().lower()
            target_id = str(item.get("target_id") or item.get("targetId") or "").strip()
            if not target_id:
                continue
            if target_type == "user":
                matched_users = [
                    user
                    for user in users
                    if target_id in {
                        str(getattr(user, "id", "") or "").strip(),
                        str(getattr(user, "ruoyi_user_id", "") or "").strip(),
                    }
                ]
                if not matched_users or any(cls._is_normal_role_user(user) for user in matched_users):
                    return True
            elif target_type == "dept":
                include_children = bool(item.get("include_children") or item.get("includeChildren"))
                matched_users = [
                    user for user in users if cls._matches_dept_target(user, target_id, include_children)
                ]
                if not matched_users or any(cls._is_normal_role_user(user) for user in matched_users):
                    return True
            elif target_type == "role":
                normalized_role = target_id.lower()
                if normalized_role not in _PRIVILEGED_ROLE_KEYS:
                    return True
        return False

    @staticmethod
    def _platform_embedding_models(user) -> tuple[bool, list[dict]]:
        # Import lazily: importing api.apps while dialog_service is initializing
        # creates a circular dependency through the route registration module.
        from api.apps.services import model_config_service

        success, result = model_config_service.list_platform_models(user, LLMType.EMBEDDING)
        if not success:
            return False, []
        return True, list(result.get("models") or [])

    @staticmethod
    def _effective_embedding_model_ids(user) -> set[str]:
        from api.apps.services import model_config_service

        try:
            success, result = model_config_service.list_models_for_scope(
                user,
                model_config_service.SCOPE_EFFECTIVE,
                LLMType.EMBEDDING,
            )
        except Exception:
            logging.exception(
                "Unable to resolve effective embedding models: user_id=%s",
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

    @classmethod
    def user_can_access_embedding(cls, kb, user) -> bool:
        user_id = str(getattr(user, "id", "") or "").strip()
        if user_id and user_id == str(getattr(kb, "tenant_id", "") or "").strip():
            return True
        embedding_model = str(getattr(kb, "embd_id", "") or "").strip()
        return bool(
            embedding_model
            and embedding_model in cls._effective_embedding_model_ids(user)
        )

    @classmethod
    def _is_platform_embedding(cls, kb, user) -> tuple[bool, list[dict]]:
        success, models = cls._platform_embedding_models(user)
        if not success:
            return False, []
        platform_model_ids = {str(model.get("model_id") or "") for model in models}
        return str(getattr(kb, "embd_id", "") or "") in platform_model_ids, models

    @staticmethod
    def _source_version(kb) -> str:
        digest = sha256()
        digest.update(str(getattr(kb, "id", "")).encode("utf-8"))
        digest.update(str(getattr(kb, "update_time", "")).encode("utf-8"))
        docs = list(DocumentService.query(kb_id=kb.id))
        for document in sorted(docs, key=lambda item: str(item.id)):
            digest.update(str(document.id).encode("utf-8"))
            digest.update(str(getattr(document, "update_time", "")).encode("utf-8"))
            digest.update(str(getattr(document, "content_hash", "")).encode("utf-8"))
        return digest.hexdigest()

    @classmethod
    def _get_record(cls, source_kb_id: str):
        return cls.get_or_none(source_kb_id=source_kb_id)

    @classmethod
    def _compatibility_finished(cls, source_kb, compatible_kb) -> tuple[bool, str]:
        source_docs = list(DocumentService.query(kb_id=source_kb.id))
        compatible_docs = list(DocumentService.query(kb_id=compatible_kb.id))
        if not source_docs:
            return True, ""
        if len(compatible_docs) != len(source_docs):
            return False, ""
        if any(str(getattr(document, "run", "")) == TaskStatus.FAIL.value for document in compatible_docs):
            return False, "Compatible-index document parsing failed"
        if all(str(getattr(document, "run", "")) == TaskStatus.DONE.value for document in compatible_docs):
            return True, ""
        return False, ""

    @classmethod
    def refresh_status(cls, source_kb_id: str) -> dict:
        record = cls._get_record(source_kb_id)
        if not record:
            return {
                "status": SYNC_NOT_REQUIRED,
                "required": False,
                "shared_with_normal_role": False,
            }
        if record.status == SYNC_NOT_REQUIRED:
            return {
                "status": SYNC_NOT_REQUIRED,
                "required": False,
                "shared_with_normal_role": bool(record.shared_with_normal_role),
                "embedding_model": record.embd_id,
                "parser_id": record.parser_id,
                "parser_config": record.parser_config or {},
                "source_version": record.source_version,
                "compatible_kb_id": record.compatible_kb_id,
                "error": record.error or "",
            }
        source_exists, source_kb = KnowledgebaseService.get_by_id(source_kb_id)
        compatible_exists, compatible_kb = KnowledgebaseService.get_by_id(record.compatible_kb_id)
        status = record.status
        error = record.error or ""
        if not source_exists or not compatible_exists:
            status = SYNC_FAILED
            error = "Compatible index is missing"
        else:
            current_version = cls._source_version(source_kb)
            if record.source_version != current_version:
                status = SYNC_PENDING
                error = "Source knowledge base changed after the last synchronization"
            elif status == SYNCING:
                finished, parse_error = cls._compatibility_finished(source_kb, compatible_kb)
                if parse_error:
                    status = SYNC_FAILED
                    error = parse_error
                elif finished:
                    status = SYNC_READY
                    error = ""
        if status != record.status or error != (record.error or ""):
            cls.update_by_id(record.id, {"status": status, "error": error})
        return {
            "status": status,
            "required": True,
            "shared_with_normal_role": bool(record.shared_with_normal_role),
            "embedding_model": record.embd_id,
            "parser_id": record.parser_id,
            "parser_config": record.parser_config or {},
            "source_version": record.source_version,
            "compatible_kb_id": record.compatible_kb_id,
            "error": error,
        }

    @classmethod
    @DB.connection_context()
    def refresh_statuses(cls, source_kb_ids: list[str]) -> dict[str, dict]:
        """Refresh a page of sync statuses with one lookup for the common no-record case."""
        source_kb_ids = list(
            dict.fromkeys(
                str(source_kb_id or "").strip()
                for source_kb_id in source_kb_ids
                if str(source_kb_id or "").strip()
            )
        )
        if not source_kb_ids:
            return {}

        default_status = {
            "status": SYNC_NOT_REQUIRED,
            "required": False,
            "shared_with_normal_role": False,
        }
        results = {source_kb_id: dict(default_status) for source_kb_id in source_kb_ids}
        records = list(
            cls.model.select().where(cls.model.source_kb_id.in_(source_kb_ids))
        )
        for record in records:
            source_kb_id = str(record.source_kb_id)
            if record.status == SYNC_NOT_REQUIRED:
                results[source_kb_id] = {
                    "status": SYNC_NOT_REQUIRED,
                    "required": False,
                    "shared_with_normal_role": bool(record.shared_with_normal_role),
                    "embedding_model": record.embd_id,
                    "parser_id": record.parser_id,
                    "parser_config": record.parser_config or {},
                    "source_version": record.source_version,
                    "compatible_kb_id": record.compatible_kb_id,
                    "error": record.error or "",
                }
            else:
                results[source_kb_id] = cls.refresh_status(source_kb_id)
        return results

    @classmethod
    def preview(cls, source_kb_id: str, user, acl_items: list[dict] | None) -> dict:
        exists, kb = KnowledgebaseService.get_by_id(source_kb_id)
        if not exists:
            raise ValueError("Dataset not found")
        contains_normal_role = cls.acl_targets_include_normal_role(acl_items)
        is_platform_embedding, models = cls._is_platform_embedding(kb, user)
        status = cls.refresh_status(source_kb_id)
        sync_required = contains_normal_role and not is_platform_embedding
        return {
            "contains_normal_role": contains_normal_role,
            "uses_platform_embedding": is_platform_embedding,
            "sync_required": sync_required,
            "requires_confirmation": sync_required and status.get("status") != SYNC_READY,
            "sync": status,
            "platform_embedding_models": models,
            "default_config": {
                "embedding_model": status.get("embedding_model") or (models[0].get("model_id") if models else ""),
                "parser_id": status.get("parser_id") or kb.parser_id,
                "parser_config": deepcopy(status.get("parser_config") or kb.parser_config or {}),
            },
        }

    @classmethod
    def set_shared_with_normal_role(cls, source_kb_id: str, user, shared: bool) -> dict:
        """Persist the marker even when the source already uses a platform model."""
        exists, source_kb = KnowledgebaseService.get_by_id(source_kb_id)
        if not exists:
            raise ValueError("Dataset not found")
        record = cls._get_record(source_kb_id)
        if record:
            if bool(record.shared_with_normal_role) != bool(shared):
                cls.update_by_id(record.id, {"shared_with_normal_role": bool(shared)})
            return cls.refresh_status(source_kb_id)
        if not shared:
            return cls.refresh_status(source_kb_id)
        cls.insert(
            id=get_uuid(),
            source_kb_id=source_kb.id,
            compatible_kb_id="",
            embd_id=source_kb.embd_id or "",
            parser_id=source_kb.parser_id,
            parser_config=deepcopy(source_kb.parser_config or {}),
            source_version=cls._source_version(source_kb),
            status=SYNC_NOT_REQUIRED,
            shared_with_normal_role=True,
            error="",
            created_by=getattr(user, "id", source_kb.created_by),
        )
        return cls.refresh_status(source_kb_id)

    @classmethod
    def _compatible_kb_name(cls, source_kb, compatible_kb_id: str | None) -> str:
        if compatible_kb_id:
            return f"{source_kb.name}__normal_role"[:128]
        return f"{source_kb.name}__normal_role"[:128]

    @classmethod
    def _get_or_create_compatible_kb(cls, source_kb, config: dict, record):
        compatible_kb = None
        if record and record.compatible_kb_id:
            exists, compatible_kb = KnowledgebaseService.get_by_id(record.compatible_kb_id)
            if not exists:
                compatible_kb = None
        parser_config = deepcopy(config["parser_config"])
        parser_config[_COMPATIBILITY_MARKER] = {"source_kb_id": source_kb.id}
        if compatible_kb:
            KnowledgebaseService.update_by_id(
                compatible_kb.id,
                {
                    "embd_id": config["embedding_model"],
                    "parser_id": config["parser_id"],
                    "parser_config": parser_config,
                    "pipeline_id": "",
                },
            )
            _, compatible_kb = KnowledgebaseService.get_by_id(compatible_kb.id)
            return compatible_kb
        return KnowledgebaseService.insert(
            {
                "id": get_uuid(),
                "tenant_id": source_kb.tenant_id,
                "name": cls._compatible_kb_name(source_kb, None),
                "language": source_kb.language,
                "description": source_kb.description,
                "category": source_kb.category,
                "department_id": source_kb.department_id,
                "department_name": source_kb.department_name,
                "embd_id": config["embedding_model"],
                "permission": "me",
                "created_by": source_kb.created_by,
                "similarity_threshold": source_kb.similarity_threshold,
                "vector_similarity_weight": source_kb.vector_similarity_weight,
                "parser_id": config["parser_id"],
                "parser_config": parser_config,
                "pipeline_id": "",
            }
        )

    @staticmethod
    def _copy_object(source_bucket: str, source_name: str, target_bucket: str, target_name: str):
        if not source_name:
            return
        copied = False
        if hasattr(settings.STORAGE_IMPL, "copy"):
            copied = bool(settings.STORAGE_IMPL.copy(source_bucket, source_name, target_bucket, target_name))
        if copied:
            return
        blob = settings.STORAGE_IMPL.get(source_bucket, source_name)
        settings.STORAGE_IMPL.put(target_bucket, target_name, blob)

    @classmethod
    def _rebuild_compatible_index(cls, source_kb_id: str, compatible_kb_id: str, parser_id: str, parser_config: dict, sync_id: str):
        try:
            source_exists, source_kb = KnowledgebaseService.get_by_id(source_kb_id)
            compatible_exists, compatible_kb = KnowledgebaseService.get_by_id(compatible_kb_id)
            if not source_exists or not compatible_exists:
                raise RuntimeError("Source or compatible knowledge base no longer exists")
            for document in list(DocumentService.query(kb_id=compatible_kb.id)):
                DocumentService.remove_document(document, compatible_kb.tenant_id)
            for source_document in list(DocumentService.query(kb_id=source_kb.id)):
                compatible_document_id = get_uuid()
                location = compatible_document_id
                cls._copy_object(source_kb.id, source_document.location, compatible_kb.id, location)
                thumbnail = source_document.thumbnail
                if thumbnail and not str(thumbnail).startswith("data:"):
                    thumbnail_location = f"thumbnail_{compatible_document_id}.png"
                    cls._copy_object(source_kb.id, thumbnail, compatible_kb.id, thumbnail_location)
                    thumbnail = thumbnail_location
                meta_fields = deepcopy(getattr(source_document, "meta_fields", None) or {})
                meta_fields[_SOURCE_DOCUMENT_ID] = source_document.id
                compatible_document = {
                    "id": compatible_document_id,
                    "kb_id": compatible_kb.id,
                    "parser_id": parser_id,
                    "pipeline_id": "",
                    "parser_config": deepcopy(parser_config),
                    "source_type": source_document.source_type,
                    "type": source_document.type,
                    "created_by": source_kb.created_by,
                    "department_id": source_document.department_id,
                    "department_name": source_document.department_name,
                    "name": source_document.name,
                    "location": location,
                    "size": source_document.size,
                    "thumbnail": thumbnail,
                    "suffix": source_document.suffix,
                    "content_hash": source_document.content_hash,
                    "meta_fields": meta_fields,
                }
                DocumentService.insert(compatible_document)
                from api.db.services.task_service import queue_tasks

                queue_tasks(compatible_document, compatible_kb.id, location, 0)
            if not list(DocumentService.query(kb_id=source_kb.id)):
                cls.update_by_id(sync_id, {"status": SYNC_READY, "error": ""})
        except Exception as exc:
            logging.exception("Normal-role compatible index rebuild failed: source_kb_id=%s", source_kb_id)
            cls.update_by_id(sync_id, {"status": SYNC_FAILED, "error": str(exc)})

    @classmethod
    def start_sync(cls, source_kb_id: str, user, config: dict | None = None) -> dict:
        exists, source_kb = KnowledgebaseService.get_by_id(source_kb_id)
        if not exists:
            raise ValueError("Dataset not found")
        success, models = cls._platform_embedding_models(user)
        if not success:
            raise ValueError("Platform embedding models are unavailable")
        allowed_model_ids = {str(model.get("model_id") or "") for model in models}
        previous = cls._get_record(source_kb_id)
        config = config or {}
        embedding_model = str(config.get("embedding_model") or config.get("embd_id") or (previous.embd_id if previous else "")).strip()
        if not embedding_model:
            raise ValueError("A platform embedding model must be selected")
        if embedding_model not in allowed_model_ids:
            raise ValueError("The selected embedding model is not a platform model")
        parser_id = str(config.get("parser_id") or (previous.parser_id if previous else source_kb.parser_id)).strip()
        parser_config = config.get("parser_config") or (previous.parser_config if previous else source_kb.parser_config) or {}
        if not isinstance(parser_config, dict):
            raise ValueError("parser_config must be an object")
        normalized_config = {
            "embedding_model": embedding_model,
            "parser_id": parser_id,
            "parser_config": deepcopy(parser_config),
        }
        compatible_kb = cls._get_or_create_compatible_kb(source_kb, normalized_config, previous)
        payload = {
            "compatible_kb_id": compatible_kb.id,
            "embd_id": embedding_model,
            "parser_id": parser_id,
            "parser_config": deepcopy(parser_config),
            "source_version": cls._source_version(source_kb),
            "status": SYNCING,
            "shared_with_normal_role": True,
            "error": "",
            "created_by": getattr(user, "id", source_kb.created_by),
        }
        if previous:
            cls.update_by_id(previous.id, payload)
            sync_id = previous.id
        else:
            payload["id"] = get_uuid()
            sync_id = payload["id"]
            cls.insert(**payload)
        Thread(
            target=cls._rebuild_compatible_index,
            args=(source_kb.id, compatible_kb.id, parser_id, deepcopy(parser_config), sync_id),
            daemon=True,
        ).start()
        return cls.refresh_status(source_kb_id)

    @classmethod
    def resolve_effective_dataset_ids(cls, source_kb_ids: list[str], user) -> dict:
        source_kb_ids = list(dict.fromkeys(str(kb_id) for kb_id in source_kb_ids if kb_id))
        effective_ids: list[str] = []
        mapping: dict[str, str] = {}
        unavailable: list[dict] = []
        for source_kb_id in source_kb_ids:
            exists, kb = KnowledgebaseService.get_by_id(source_kb_id)
            if not exists:
                unavailable.append({"dataset_id": source_kb_id, "reason": "dataset_not_found"})
                continue
            if cls.user_can_access_embedding(kb, user):
                effective_ids.append(source_kb_id)
                mapping[source_kb_id] = source_kb_id
                continue
            unavailable.append(
                {
                    "dataset_id": source_kb_id,
                    "reason": "embedding_model_unavailable",
                    "embedding_model": str(getattr(kb, "embd_id", "") or ""),
                }
            )
        return {"dataset_ids": effective_ids, "mapping": mapping, "unavailable": unavailable}

    @classmethod
    def map_document_ids(cls, document_ids: list[str] | None, source_to_effective: dict[str, str]) -> list[str] | None:
        if document_ids is None:
            return None
        source_document_ids = {str(document_id) for document_id in document_ids}
        if not source_document_ids:
            return []
        mapped_ids: list[str] = []
        for source_kb_id, effective_kb_id in source_to_effective.items():
            if source_kb_id == effective_kb_id:
                mapped_ids.extend(
                    document.id
                    for document in DocumentService.query(kb_id=source_kb_id)
                    if document.id in source_document_ids
                )
            else:
                for document in DocumentService.query(kb_id=effective_kb_id):
                    source_document_id = (getattr(document, "meta_fields", None) or {}).get(_SOURCE_DOCUMENT_ID)
                    if source_document_id in source_document_ids:
                        mapped_ids.append(document.id)
        return list(dict.fromkeys(mapped_ids))
