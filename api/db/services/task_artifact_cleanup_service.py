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
from datetime import datetime, timedelta

from api.db.db_models import DB, Document, Knowledgebase, Task
from common import settings
from common.doc_store.doc_store_base import OrderByExpr
from rag.nlp import search
from rag.utils.base64_image import parse_storage_composite_id


PARSE_TASK_TYPES = ("", "parse", "standard", "dataflow", "dataflow_rerun")


class TaskArtifactCleanupService:
    """Track and remove external artifacts produced by document parse tasks."""

    @classmethod
    @DB.connection_context()
    def get_failed_candidates(cls, grace_seconds: int, limit: int = 100) -> list[dict]:
        cutoff = datetime.now() - timedelta(seconds=max(0, grace_seconds))
        query = (
            Task.select(
                Task.id,
                Task.doc_id,
                Task.task_type,
                Document.kb_id,
                Knowledgebase.tenant_id,
            )
            .join(Document, on=(Task.doc_id == Document.id))
            .join(Knowledgebase, on=(Document.kb_id == Knowledgebase.id))
            .where(
                Task.progress == -1,
                (
                    (Task.artifact_cleanup_pending == True)  # noqa: E712
                    | Task.artifact_cleanup_at.is_null(True)
                ),
                Task.task_type.in_(PARSE_TASK_TYPES),
                ((Task.update_date.is_null(True)) | (Task.update_date <= cutoff)),
            )
            .order_by(Task.update_time.asc())
            .limit(limit)
        )
        return list(query.dicts())

    @classmethod
    @DB.connection_context()
    def get_recorded_image_ids(cls, doc_id: str) -> list[str]:
        image_ids = set()
        for task in Task.select(Task.image_ids).where(Task.doc_id == doc_id):
            image_ids.update((task.image_ids or "").split())
        return sorted(image_ids)

    @classmethod
    @DB.connection_context()
    def mark_document_cleaned(cls, doc_id: str) -> None:
        now = datetime.now()
        base_condition = (Task.doc_id == doc_id) & Task.task_type.in_(PARSE_TASK_TYPES)

        # Tasks that were already terminal are fully covered by this cleanup pass.
        (
            Task.update(
                progress=-1,
                chunk_ids="",
                image_ids="",
                artifact_cleanup_pending=False,
                artifact_cleanup_at=now,
            )
            .where(base_condition & ((Task.progress == -1) | (Task.progress >= 1)))
            .execute()
        )

        # A sibling page task may still be unwinding after cancellation. Keep it
        # pending so the scheduled pass catches any writes that arrive late.
        (
            Task.update(
                progress=-1,
                chunk_ids="",
                image_ids="",
                artifact_cleanup_pending=True,
                artifact_cleanup_at=now,
            )
            .where(base_condition & (Task.progress >= 0) & (Task.progress < 1))
            .execute()
        )

    @classmethod
    @DB.connection_context()
    def invalidate_task_reuse(cls, doc_id: str) -> None:
        """Prevent deleted chunks from being reused by a later parse."""
        (
            Task.update(chunk_ids="", image_ids="")
            .where(Task.doc_id == doc_id, Task.task_type.in_(PARSE_TASK_TYPES))
            .execute()
        )

    @classmethod
    def reset_document_counters(cls, doc_id: str, kb_id: str) -> None:
        """Atomically remove this document's counters from the knowledge base."""
        from api.db.services.document_service import DocumentService

        found, doc = DocumentService.get_by_id(doc_id)
        if not found:
            return
        token_num = int(doc.token_num or 0)
        chunk_num = int(doc.chunk_num or 0)
        process_duration = float(doc.process_duration or 0)
        if token_num or chunk_num or process_duration:
            DocumentService.increment_chunk_num(
                doc_id,
                kb_id,
                -token_num,
                -chunk_num,
                -process_duration,
            )

    @classmethod
    def delete_image_ids(cls, image_ids: list[str], default_bucket: str) -> int:
        removed = 0
        for image_id in sorted(set(image_ids)):
            parsed = parse_storage_composite_id(image_id)
            bucket, object_name = parsed if parsed else (default_bucket, image_id)
            try:
                if settings.STORAGE_IMPL.obj_exist(bucket, object_name):
                    settings.STORAGE_IMPL.rm(bucket, object_name)
                    removed += 1
            except Exception:
                logging.exception("Failed to remove parse image %s/%s", bucket, object_name)
                raise
        return removed

    @classmethod
    def _get_indexed_chunk_page(
        cls,
        doc_id: str,
        tenant_id: str,
        kb_id: str,
        chunk_ids: list[str] | None = None,
        page_size: int = 1000,
    ) -> tuple[list[str], list[str]]:
        index_name = search.index_name(tenant_id)
        if not settings.docStoreConn.index_exist(index_name, kb_id):
            return [], []

        condition = {"doc_id": doc_id}
        if chunk_ids:
            condition["id"] = chunk_ids
        chunks = settings.docStoreConn.search(
            ["img_id"],
            [],
            condition,
            [],
            OrderByExpr(),
            0,
            page_size,
            index_name,
            [kb_id],
        )
        indexed_chunk_ids = settings.docStoreConn.get_doc_ids(chunks)
        fields = settings.docStoreConn.get_fields(chunks, ["img_id"])
        image_ids = set()
        for chunk_id in indexed_chunk_ids:
            img_id = (fields.get(chunk_id) or {}).get("img_id")
            if isinstance(img_id, list):
                image_ids.update(str(item) for item in img_id if item)
            elif img_id:
                image_ids.add(str(img_id))
        return indexed_chunk_ids, sorted(image_ids)

    @classmethod
    def _get_indexed_image_ids(cls, doc_id: str, tenant_id: str, kb_id: str, chunk_ids: list[str]) -> list[str]:
        image_ids = set()
        for offset in range(0, len(chunk_ids), 1000):
            _, batch_image_ids = cls._get_indexed_chunk_page(
                doc_id,
                tenant_id,
                kb_id,
                chunk_ids[offset:offset + 1000],
            )
            image_ids.update(batch_image_ids)
        return sorted(image_ids)

    @classmethod
    def _delete_indexed_artifacts(cls, doc_id: str, tenant_id: str, kb_id: str) -> tuple[int, int]:
        """Delete a document in bounded batches to avoid result-window limits."""
        removed_images = 0
        removed_chunks = 0
        index_name = search.index_name(tenant_id)
        while True:
            chunk_ids, image_ids = cls._get_indexed_chunk_page(doc_id, tenant_id, kb_id)
            if not chunk_ids:
                break
            removed_images += cls.delete_image_ids(image_ids, kb_id)
            deleted = settings.docStoreConn.delete(
                {"doc_id": doc_id, "id": chunk_ids},
                index_name,
                kb_id,
            ) or 0
            if deleted <= 0:
                raise RuntimeError(f"Failed to delete indexed chunks for document {doc_id}")
            removed_chunks += deleted
        return removed_images, removed_chunks

    @classmethod
    def cleanup_chunk_artifacts(
        cls,
        doc_id: str,
        tenant_id: str,
        kb_id: str,
        chunk_ids: list[str],
    ) -> dict:
        """Delete images and indexed data for selected chunks."""
        unique_chunk_ids = sorted(set(chunk_ids))
        image_ids = cls._get_indexed_image_ids(doc_id, tenant_id, kb_id, unique_chunk_ids)
        removed_images = cls.delete_image_ids(image_ids, kb_id)

        index_name = search.index_name(tenant_id)
        removed_chunks = 0
        if unique_chunk_ids and settings.docStoreConn.index_exist(index_name, kb_id):
            removed_chunks = settings.docStoreConn.delete(
                {"doc_id": doc_id, "id": unique_chunk_ids},
                index_name,
                kb_id,
            ) or 0
        if removed_chunks:
            cls.invalidate_task_reuse(doc_id)
        return {"images": removed_images, "chunks": removed_chunks}

    @classmethod
    def cleanup_document_artifacts(
        cls,
        doc_id: str,
        tenant_id: str,
        kb_id: str,
        *,
        invalidate_tasks: bool = True,
        reset_counters: bool = False,
    ) -> dict:
        """Delete images first, then all indexed chunks for a document."""
        recorded_image_ids = cls.get_recorded_image_ids(doc_id)
        removed_images = cls.delete_image_ids(recorded_image_ids, kb_id)
        indexed_image_count, removed_chunks = cls._delete_indexed_artifacts(doc_id, tenant_id, kb_id)
        removed_images += indexed_image_count

        if reset_counters:
            cls.reset_document_counters(doc_id, kb_id)
        if invalidate_tasks:
            cls.mark_document_cleaned(doc_id)

        logging.info(
            "Cleaned parse artifacts for doc=%s kb=%s: images=%s chunks=%s",
            doc_id,
            kb_id,
            removed_images,
            removed_chunks,
        )
        return {"images": removed_images, "chunks": removed_chunks}
