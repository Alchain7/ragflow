#
#  Copyright 2026 The InfiniFlow Authors. All Rights Reserved.
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
from datetime import datetime

from api.db.db_models import (
    DB,
    TenantModel,
    TenantModelGrant,
    TenantModelInstance,
    TenantModelProvider,
    User,
)
from api.db.services.common_service import CommonService
from common.misc_utils import get_uuid
from common.time_utils import current_timestamp, datetime_format


MODEL_GRANT_USER = "user"
MODEL_GRANT_PLATFORM = "platform"
PLATFORM_TARGET_ID = "*"


class TenantModelGrantService(CommonService):
    model = TenantModelGrant

    @staticmethod
    def _with_audit_timestamps(rows: list[dict]) -> list[dict]:
        timestamp = current_timestamp()
        current_date = datetime_format(datetime.now())
        return [
            {
                **row,
                "create_time": timestamp,
                "create_date": current_date,
                "update_time": timestamp,
                "update_date": current_date,
            }
            for row in rows
        ]

    @classmethod
    def subject_ids_for_user_id(cls, user_id: str) -> set[str]:
        user = User.get_or_none(User.id == user_id)
        return {
            str(value).strip()
            for value in (user_id, getattr(user, "ruoyi_user_id", "") if user else "")
            if str(value or "").strip()
        }

    @classmethod
    @DB.connection_context()
    def list_for_model(cls, provider_id: str, instance_id: str, model_name: str):
        return list(
            cls.model.select().where(
                (cls.model.provider_id == provider_id)
                & (cls.model.instance_id == instance_id)
                & (cls.model.model_name == model_name)
            ).order_by(cls.model.create_time.asc())
        )

    @classmethod
    @DB.connection_context()
    def replace_user_grants(
        cls,
        *,
        owner_tenant_id: str,
        provider_id: str,
        instance_id: str,
        model_name: str,
        recipients: list[dict],
        share_description: str,
        created_by: str,
    ):
        normalized_description = str(share_description or "").strip()[:500]
        normalized = []
        seen = set()
        for recipient in recipients or []:
            target_id = str(recipient.get("target_id") or recipient.get("id") or "").strip()
            if not target_id or target_id in seen:
                continue
            seen.add(target_id)
            normalized.append(
                {
                    "id": get_uuid(),
                    "owner_tenant_id": owner_tenant_id,
                    "provider_id": provider_id,
                    "instance_id": instance_id,
                    "model_name": model_name,
                    "target_type": MODEL_GRANT_USER,
                    "target_id": target_id,
                    "target_name": str(recipient.get("target_name") or recipient.get("label") or "").strip()[:128] or None,
                    "share_description": normalized_description,
                    "created_by": created_by,
                }
            )

        with DB.atomic():
            cls.model.delete().where(
                (cls.model.provider_id == provider_id)
                & (cls.model.instance_id == instance_id)
                & (cls.model.model_name == model_name)
                & (cls.model.target_type == MODEL_GRANT_USER)
            ).execute()
            if normalized:
                cls.model.insert_many(cls._with_audit_timestamps(normalized)).execute()
        return cls.list_for_model(provider_id, instance_id, model_name)

    @classmethod
    @DB.connection_context()
    def set_platform_grant(
        cls,
        *,
        owner_tenant_id: str,
        provider_id: str,
        instance_id: str,
        model_name: str,
        enabled: bool,
        created_by: str,
    ):
        condition = (
            (cls.model.provider_id == provider_id)
            & (cls.model.instance_id == instance_id)
            & (cls.model.model_name == model_name)
            & (cls.model.target_type == MODEL_GRANT_PLATFORM)
            & (cls.model.target_id == PLATFORM_TARGET_ID)
        )
        with DB.atomic():
            if not enabled:
                cls.model.delete().where(condition).execute()
                return False
            if cls.model.select(cls.model.id).where(condition).exists():
                return True
            grant = cls._with_audit_timestamps(
                [
                    {
                        "id": get_uuid(),
                        "owner_tenant_id": owner_tenant_id,
                        "provider_id": provider_id,
                        "instance_id": instance_id,
                        "model_name": model_name,
                        "target_type": MODEL_GRANT_PLATFORM,
                        "target_id": PLATFORM_TARGET_ID,
                        "target_name": "Unified model",
                        "created_by": created_by,
                    }
                ]
            )[0]
            cls.model.insert(grant).execute()
        return True

    @classmethod
    @DB.connection_context()
    def list_incoming_for_user(cls, user_id: str):
        subject_ids = cls.subject_ids_for_user_id(user_id)
        if not subject_ids:
            return []
        return list(
            cls.model.select().where(
                (cls.model.target_type == MODEL_GRANT_USER)
                & (cls.model.target_id.in_(list(subject_ids)))
            )
        )

    @classmethod
    @DB.connection_context()
    def list_platform_grants(cls):
        return list(
            cls.model.select().where(
                (cls.model.target_type == MODEL_GRANT_PLATFORM)
                & (cls.model.target_id == PLATFORM_TARGET_ID)
            )
        )

    @classmethod
    @DB.connection_context()
    def find_accessible_owner_tenant_ids(
        cls,
        *,
        user_id: str,
        provider_name: str,
        instance_name: str,
        model_name: str,
    ) -> list[str]:
        user = User.get_or_none(User.id == user_id)
        roles = {str(role).strip().lower() for role in (getattr(user, "ruoyi_roles", None) or [])}
        if user and (getattr(user, "is_superuser", False) or "admin" in roles):
            query = (
                TenantModelProvider
                .select(TenantModelProvider.tenant_id)
                .join(TenantModelInstance, on=(TenantModelInstance.provider_id == TenantModelProvider.id))
                .join(TenantModel, on=(TenantModel.instance_id == TenantModelInstance.id))
                .where(
                    (TenantModelProvider.provider_name == provider_name)
                    & (TenantModelInstance.instance_name == instance_name)
                    & (TenantModel.model_name == model_name)
                )
            )
            return list(dict.fromkeys(row.tenant_id for row in query if row.tenant_id))

        subject_ids = cls.subject_ids_for_user_id(user_id)
        query = (
            cls.model
            .select(cls.model.owner_tenant_id, cls.model.target_type, cls.model.create_time)
            .join(TenantModelProvider, on=(cls.model.provider_id == TenantModelProvider.id))
            .switch(cls.model)
            .join(TenantModelInstance, on=(cls.model.instance_id == TenantModelInstance.id))
            .where(
                (TenantModelProvider.provider_name == provider_name)
                & (TenantModelInstance.instance_name == instance_name)
                & (cls.model.model_name == model_name)
                & (cls.model.target_type == MODEL_GRANT_USER)
                & (cls.model.target_id.in_(list(subject_ids)))
            )
            .order_by(cls.model.target_type.desc(), cls.model.create_time.asc())
        )
        result = []
        for row in query:
            if row.owner_tenant_id not in result:
                result.append(row.owner_tenant_id)
        return result

    @classmethod
    @DB.connection_context()
    def delete_by_instance_ids(cls, instance_ids: list[str]):
        if not instance_ids:
            return 0
        return cls.model.delete().where(cls.model.instance_id.in_(instance_ids)).execute()
