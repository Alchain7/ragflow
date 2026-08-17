# Copyright 2026 The InfiniFlow Authors. All Rights Reserved.

import logging
import uuid
from datetime import datetime, time
from typing import Any

from peewee import fn

from api.db.db_models import (
    DB,
    KnowledgebaseUsageAccessAudit,
    KnowledgebaseUsageLog,
    User,
)
from api.db.services.common_service import CommonService
from api.db.services.knowledgebase_service import KnowledgebaseService
from api.db.services.user_service import UserService
from common.misc_utils import thread_pool_exec


SOURCE_LABELS = {
    "chat": "聊天对话",
    "retrieval_test": "检索测试",
    "knowledge_search": "知识库检索",
    "agent": "智能体",
    "dify": "Dify",
    "search_api": "检索接口",
    "third_party_api": "第三方接口",
}


def _clean_text(value: Any, limit: int = 0) -> str:
    text = str(value or "").replace("\x00", "").strip()
    return text[:limit] if limit and len(text) > limit else text


def _clean_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()] if str(value).strip() else []


def _display_user(user: Any) -> str:
    return _clean_text(
        getattr(user, "name", "")
        or getattr(user, "nickname", "")
        or getattr(user, "id_card", "")
        or getattr(user, "email", "")
        or getattr(user, "id", ""),
        128,
    )


def _is_admin(user: Any) -> bool:
    roles = {role.lower() for role in _clean_list(getattr(user, "ruoyi_roles", []))}
    return bool(getattr(user, "is_superuser", False)) or "admin" in roles


def _parse_date(value: Any, *, end: bool = False) -> datetime | None:
    text = _clean_text(value)
    if not text:
        return None
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if "T" not in text and " " not in text:
        parsed = datetime.combine(parsed.date(), time.max if end else time.min)
    return parsed.replace(tzinfo=None) if parsed.tzinfo else parsed


class KnowledgebaseUsageService(CommonService):
    model = KnowledgebaseUsageLog

    @classmethod
    def is_admin(cls, user: Any) -> bool:
        return _is_admin(user)

    @classmethod
    def can_view_summary(cls, user: Any, kb_id: str) -> bool:
        user_id = _clean_text(getattr(user, "id", ""))
        return bool(user_id) and (
            cls.is_admin(user) or KnowledgebaseService.is_owner(kb_id, user_id)
        )

    @classmethod
    @DB.connection_context()
    def record_retrieval(
        cls,
        *,
        kb_ids: list[str],
        caller_user_id: str | None,
        query_text: str,
        result: dict | None,
        source: str,
        duration_ms: float = 0,
        status: str = "success",
        error_message: str = "",
        request_id: str = "",
        session_id: str = "",
        effective_mapping: dict[str, str] | None = None,
        embedding_model: str = "",
        rerank_model: str = "",
    ) -> None:
        source_kb_ids = list(
            dict.fromkeys(_clean_text(kb_id, 32) for kb_id in kb_ids if _clean_text(kb_id))
        )
        if not source_kb_ids:
            return

        knowledgebases = list(KnowledgebaseService.get_by_ids(source_kb_ids))
        kb_map = {str(kb.id): kb for kb in knowledgebases}
        if not kb_map:
            return

        caller = None
        clean_caller_id = _clean_text(caller_user_id, 32)
        if clean_caller_id:
            ok, caller = UserService.get_by_id(clean_caller_id)
            if not ok:
                caller = None

        owner_ids = list({str(kb.tenant_id) for kb in knowledgebases if kb.tenant_id})
        owner_map = {
            str(owner.id): owner
            for owner in User.select(User.id, User.name, User.nickname, User.email, User.id_card).where(
                User.id.in_(owner_ids)
            )
        } if owner_ids else {}

        mapping = {
            _clean_text(source_id): _clean_text(effective_id)
            for source_id, effective_id in (effective_mapping or {}).items()
            if _clean_text(source_id) and _clean_text(effective_id)
        }
        effective_to_source = {effective_id: source_id for source_id, effective_id in mapping.items()}
        chunks_by_kb: dict[str, list[dict]] = {kb_id: [] for kb_id in source_kb_ids}
        chunks = (result or {}).get("chunks") or []
        for chunk in chunks:
            chunk_kb_id = _clean_text(chunk.get("kb_id") or chunk.get("kb_id_kwd"), 32)
            source_kb_id = effective_to_source.get(chunk_kb_id, chunk_kb_id)
            if not source_kb_id and len(source_kb_ids) == 1:
                source_kb_id = source_kb_ids[0]
            if source_kb_id in chunks_by_kb:
                chunks_by_kb[source_kb_id].append(chunk)

        rows = []
        normalized_status = "failed" if status == "failed" else "success"
        clean_request_id = _clean_text(request_id, 128) or uuid.uuid4().hex
        for kb_id in source_kb_ids:
            kb = kb_map.get(kb_id)
            if not kb:
                continue
            owner = owner_map.get(str(kb.tenant_id))
            kb_chunks = chunks_by_kb.get(kb_id) or []
            document_ids = list(
                dict.fromkeys(
                    _clean_text(chunk.get("doc_id"), 32)
                    for chunk in kb_chunks
                    if _clean_text(chunk.get("doc_id"))
                )
            )
            document_names = list(
                dict.fromkeys(
                    _clean_text(chunk.get("docnm_kwd") or chunk.get("doc_name"), 1000)
                    for chunk in kb_chunks
                    if _clean_text(chunk.get("docnm_kwd") or chunk.get("doc_name"))
                )
            )
            rows.append(
                {
                    "id": uuid.uuid4().hex,
                    "request_id": clean_request_id,
                    "session_id": _clean_text(session_id, 128) or None,
                    "kb_id": kb_id,
                    "kb_name": _clean_text(kb.name, 128),
                    "kb_owner_id": _clean_text(kb.tenant_id, 32),
                    "kb_owner_name": _display_user(owner),
                    "kb_department_id": _clean_text(kb.department_id, 64) or None,
                    "kb_department_name": _clean_text(kb.department_name, 128) or None,
                    "kb_category": _clean_text(kb.category, 64),
                    "caller_user_id": clean_caller_id or None,
                    "caller_ruoyi_user_id": _clean_text(getattr(caller, "ruoyi_user_id", ""), 64) or None,
                    "caller_name": _display_user(caller),
                    "caller_department_id": _clean_text(getattr(caller, "org_code", ""), 64) or None,
                    "caller_department_name": _clean_text(getattr(caller, "org_name", ""), 128) or None,
                    "source": source if source in SOURCE_LABELS else "search_api",
                    "query_text": _clean_text(query_text, 4000) or None,
                    "status": normalized_status,
                    "hit_count": len(kb_chunks),
                    "matched_document_ids": document_ids,
                    "matched_document_names": document_names,
                    "latency_ms": max(0, int(round(duration_ms or 0))),
                    "embedding_model": _clean_text(embedding_model or kb.embd_id, 256) or None,
                    "rerank_model": _clean_text(rerank_model, 256) or None,
                    "error_message": _clean_text(error_message, 1000) or None,
                }
            )
        if rows:
            cls.insert_many(rows)

    @classmethod
    async def safe_record_retrieval(cls, **kwargs) -> None:
        try:
            await thread_pool_exec(cls.record_retrieval, **kwargs)
        except Exception:
            logging.exception(
                "Failed to record knowledgebase usage; retrieval response is unaffected: kb_ids=%s",
                kwargs.get("kb_ids"),
            )

    @classmethod
    def _filtered_query(
        cls,
        *,
        kb_id: str = "",
        date_from: Any = None,
        date_to: Any = None,
        source: str = "",
        status: str = "",
    ):
        query = cls.model.select()
        if kb_id:
            query = query.where(cls.model.kb_id == kb_id)
        start = _parse_date(date_from)
        end = _parse_date(date_to, end=True)
        if start:
            query = query.where(cls.model.create_date >= start)
        if end:
            query = query.where(cls.model.create_date <= end)
        if source:
            query = query.where(cls.model.source == source)
        if status:
            query = query.where(cls.model.status == status)
        return query

    @classmethod
    def _metrics(cls, query) -> dict:
        aggregate = query.select(
            fn.COUNT(cls.model.id).alias("total_calls"),
            fn.SUM(cls.model.status == "success").alias("successful_calls"),
            fn.SUM(cls.model.status == "failed").alias("failed_calls"),
            fn.SUM(cls.model.hit_count > 0).alias("hit_calls"),
            fn.SUM(cls.model.hit_count).alias("total_hits"),
            fn.AVG(cls.model.latency_ms).alias("avg_latency_ms"),
        ).dicts().get()
        total = int(aggregate.get("total_calls") or 0)
        successful = int(aggregate.get("successful_calls") or 0)
        hit_calls = int(aggregate.get("hit_calls") or 0)
        return {
            "total_calls": total,
            "successful_calls": successful,
            "failed_calls": int(aggregate.get("failed_calls") or 0),
            "hit_calls": hit_calls,
            "total_hits": int(aggregate.get("total_hits") or 0),
            "success_rate": round(successful * 100 / total, 2) if total else 0,
            "hit_rate": round(hit_calls * 100 / total, 2) if total else 0,
            "avg_latency_ms": round(float(aggregate.get("avg_latency_ms") or 0), 2),
        }

    @classmethod
    def _trend(cls, query) -> list[dict]:
        day = fn.DATE(cls.model.create_date)
        rows = (
            query.select(
                day.alias("date"),
                fn.COUNT(cls.model.id).alias("call_count"),
                fn.SUM(cls.model.hit_count > 0).alias("hit_calls"),
            )
            .group_by(day)
            .order_by(day.asc())
            .dicts()
        )
        return [
            {
                "date": str(row.get("date") or ""),
                "call_count": int(row.get("call_count") or 0),
                "hit_calls": int(row.get("hit_calls") or 0),
            }
            for row in rows
        ]

    @classmethod
    @DB.connection_context()
    def get_global_summary(
        cls,
        *,
        date_from: Any = None,
        date_to: Any = None,
        source: str = "",
        status: str = "",
        keyword: str = "",
        page: int = 1,
        page_size: int = 20,
    ) -> dict:
        query = cls._filtered_query(
            date_from=date_from,
            date_to=date_to,
            source=source,
            status=status,
        )
        clean_keyword = _clean_text(keyword, 128).lower()
        if clean_keyword:
            query = query.where(fn.LOWER(cls.model.kb_name).contains(clean_keyword))
        metrics = cls._metrics(query)
        ranking = query
        ranking = ranking.select(
            cls.model.kb_id,
            fn.MAX(cls.model.kb_name).alias("kb_name"),
            fn.MAX(cls.model.kb_owner_name).alias("owner_name"),
            fn.MAX(cls.model.kb_department_id).alias("department_id"),
            fn.MAX(cls.model.kb_department_name).alias("department_name"),
            fn.MAX(cls.model.kb_category).alias("category"),
            fn.COUNT(cls.model.id).alias("call_count"),
            fn.SUM(cls.model.hit_count).alias("hit_count"),
            fn.SUM(cls.model.status == "failed").alias("failed_count"),
            fn.AVG(cls.model.latency_ms).alias("avg_latency_ms"),
            fn.MAX(cls.model.create_date).alias("last_called_at"),
        ).group_by(cls.model.kb_id)
        total = ranking.count()
        rows = ranking.order_by(fn.COUNT(cls.model.id).desc()).paginate(page, page_size).dicts()
        items = []
        for row in rows:
            item = dict(row)
            for key in ("call_count", "hit_count", "failed_count"):
                item[key] = int(item.get(key) or 0)
            item["avg_latency_ms"] = round(float(item.get("avg_latency_ms") or 0), 2)
            items.append(item)
        return {
            "metrics": metrics,
            "trend": cls._trend(query),
            "ranking": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "source_options": [
                {"value": key, "label": value} for key, value in SOURCE_LABELS.items()
            ],
        }

    @classmethod
    @DB.connection_context()
    def get_dataset_summary(
        cls,
        kb_id: str,
        *,
        date_from: Any = None,
        date_to: Any = None,
        source: str = "",
        status: str = "",
    ) -> dict:
        ok, kb = KnowledgebaseService.get_by_id(kb_id)
        if not ok:
            raise LookupError("Knowledgebase not found.")
        query = cls._filtered_query(
            kb_id=kb_id,
            date_from=date_from,
            date_to=date_to,
            source=source,
            status=status,
        )
        return {
            "knowledgebase": {
                "id": kb.id,
                "name": kb.name,
                "department_id": kb.department_id,
                "department_name": kb.department_name,
                "category": kb.category,
            },
            "metrics": cls._metrics(query),
            "trend": cls._trend(query),
            "source_options": [
                {"value": key, "label": value} for key, value in SOURCE_LABELS.items()
            ],
        }

    @classmethod
    @DB.connection_context()
    def list_dataset_logs(
        cls,
        kb_id: str,
        *,
        date_from: Any = None,
        date_to: Any = None,
        source: str = "",
        status: str = "",
        keyword: str = "",
        page: int = 1,
        page_size: int = 20,
    ) -> dict:
        query = cls._filtered_query(
            kb_id=kb_id,
            date_from=date_from,
            date_to=date_to,
            source=source,
            status=status,
        )
        clean_keyword = _clean_text(keyword, 128).lower()
        if clean_keyword:
            query = query.where(
                fn.LOWER(cls.model.caller_name).contains(clean_keyword)
                | fn.LOWER(cls.model.query_text).contains(clean_keyword)
                | fn.LOWER(cls.model.caller_department_name).contains(clean_keyword)
            )
        total = query.count()
        rows = query.order_by(cls.model.create_time.desc()).paginate(page, page_size).dicts()
        items = []
        for row in rows:
            item = dict(row)
            item["source_label"] = SOURCE_LABELS.get(item.get("source"), item.get("source") or "-")
            items.append(item)
        return {"items": items, "total": total, "page": page, "page_size": page_size}

    @classmethod
    def record_detail_access(cls, user: Any, kb_id: str, filters: dict) -> None:
        cls_audit = KnowledgebaseUsageAccessAuditService
        cls_audit.insert(
            viewer_user_id=_clean_text(getattr(user, "id", ""), 32),
            viewer_ruoyi_user_id=_clean_text(getattr(user, "ruoyi_user_id", ""), 64) or None,
            viewer_name=_display_user(user),
            kb_id=_clean_text(kb_id, 32) or None,
            action="view_details",
            filters={key: value for key, value in filters.items() if value not in (None, "")},
        )


class KnowledgebaseUsageAccessAuditService(CommonService):
    model = KnowledgebaseUsageAccessAudit
