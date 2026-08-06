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
import logging
from copy import deepcopy

from api.apps.services import model_catalog_service, models_api_service
from api.db.services.system_settings_service import SystemSettingsService


PLATFORM_CONFIG_SETTING = "model_config.platform"

ROLE_ADMIN = "admin"
ROLE_EDITOR = "editor"
ROLE_COMMON = "common"

SCOPE_PLATFORM = "platform"
SCOPE_PERSONAL = "personal"
SCOPE_EFFECTIVE = "effective"
SCOPE_SHARED = "shared"

VALID_SCOPES = {SCOPE_PLATFORM, SCOPE_PERSONAL, SCOPE_EFFECTIVE}

CONFIG_MODEL_TYPES = set(models_api_service.MODEL_TYPE_TO_FIELD.keys())
DISPLAY_MODEL_TYPE_TO_CONFIG = {
    display_model_type: config_model_type
    for config_model_type, display_model_type in models_api_service.MODEL_TAG_TO_TYPE.items()
}
MODEL_TYPE_ALIASES = {
    **DISPLAY_MODEL_TYPE_TO_CONFIG,
    "llm": "chat",
    "text_embedding": "embedding",
    "text-embedding": "embedding",
    "image2text": "vision",
    "speech2text": "asr",
}


def get_user_model_config_role(user):
    roles = {str(role).lower() for role in (getattr(user, "ruoyi_roles", None) or [])}
    if getattr(user, "is_superuser", False) or ROLE_ADMIN in roles:
        return ROLE_ADMIN
    if ROLE_EDITOR in roles:
        return ROLE_EDITOR
    return ROLE_COMMON


def can_read_scope(role, scope):
    if scope in (SCOPE_PLATFORM, SCOPE_EFFECTIVE):
        return True
    return scope == SCOPE_PERSONAL


def can_write_scope(role, scope, user=None):
    if role == ROLE_ADMIN:
        return scope in (SCOPE_PLATFORM, SCOPE_PERSONAL)
    return scope == SCOPE_PERSONAL and user is not None and model_catalog_service.can_create_models(user)


def default_write_scope(role):
    if role == ROLE_ADMIN:
        return SCOPE_PLATFORM
    return SCOPE_PERSONAL


def canonical_model_type(model_type):
    if not model_type:
        return None
    model_type = str(model_type).lower()
    return MODEL_TYPE_ALIASES.get(model_type, model_type)


def display_model_type(model_type):
    config_model_type = canonical_model_type(model_type)
    return models_api_service.MODEL_TAG_TO_TYPE.get(config_model_type, config_model_type)


def build_model_id(model_name, model_instance, model_provider):
    return f"{model_name}@{model_instance}@{model_provider}"


def split_model_id(model_id):
    parts = str(model_id or "").split("@")
    if len(parts) == 3 and all(parts):
        return parts[0], parts[1], parts[2]
    if len(parts) == 2 and all(parts):
        return parts[0], "default", parts[1]
    return None


def _empty_platform_config(tenant_id=""):
    return {"tenant_id": tenant_id or "", "models": {}, "defaults": {}}


def _iter_setting_records(records):
    try:
        return list(records)
    except TypeError:
        return [records] if records else []


def load_platform_config():
    records = _iter_setting_records(SystemSettingsService.get_by_name(PLATFORM_CONFIG_SETTING))
    if not records:
        return _empty_platform_config()

    value = getattr(records[0], "value", "") or ""
    try:
        raw_config = json.loads(value) if isinstance(value, str) else value
    except json.JSONDecodeError:
        logging.warning("Invalid platform model config JSON in system settings")
        return _empty_platform_config()

    success, result = normalize_platform_config(raw_config or {}, fallback_tenant_id="")
    if not success:
        logging.warning("Invalid platform model config ignored: %s", result)
        return _empty_platform_config()
    return result


def save_platform_config(config):
    payload = json.dumps(config, ensure_ascii=False)
    records = _iter_setting_records(SystemSettingsService.get_by_name(PLATFORM_CONFIG_SETTING))
    data = {"source": "model_config", "data_type": "json", "value": payload}
    if records:
        SystemSettingsService.update_by_name(PLATFORM_CONFIG_SETTING, data)
    else:
        SystemSettingsService.save(name=PLATFORM_CONFIG_SETTING, **data)
    return True, "success"


def _model_id_from_entry(entry):
    if isinstance(entry, str):
        return entry
    if not isinstance(entry, dict):
        return ""

    model_id = entry.get("model_id")
    if model_id:
        return str(model_id)

    model_name = entry.get("model_name") or entry.get("name")
    model_instance = entry.get("model_instance") or entry.get("instance_name") or "default"
    model_provider = entry.get("model_provider") or entry.get("provider_name")
    if model_name and model_instance and model_provider:
        return build_model_id(model_name, model_instance, model_provider)
    return ""


def _parameters_from_entry(entry):
    if not isinstance(entry, dict):
        return {}
    parameters = entry.get("parameters")
    if parameters is None:
        parameters = entry.get("params")
    return parameters if isinstance(parameters, dict) else {}


def normalize_platform_config(raw_config, fallback_tenant_id):
    if isinstance(raw_config, str):
        try:
            raw_config = json.loads(raw_config)
        except json.JSONDecodeError:
            return False, "platform config must be valid JSON"
    if not isinstance(raw_config, dict):
        return False, "platform config must be an object"

    tenant_id = raw_config.get("tenant_id") or fallback_tenant_id or ""
    normalized = _empty_platform_config(tenant_id)
    raw_models = raw_config.get("models") or {}

    if isinstance(raw_models, list):
        iterable_models = []
        for item in raw_models:
            model_type = canonical_model_type(item.get("model_type") if isinstance(item, dict) else None)
            iterable_models.append((model_type, item))
    elif isinstance(raw_models, dict):
        iterable_models = []
        for raw_model_type, entries in raw_models.items():
            model_type = canonical_model_type(raw_model_type)
            if isinstance(entries, (str, dict)):
                entries = [entries]
            if not isinstance(entries, list):
                return False, f"models.{raw_model_type} must be a list"
            iterable_models.extend((model_type, item) for item in entries)
    else:
        return False, "models must be an object or an array"

    seen = set()
    for model_type, entry in iterable_models:
        if model_type not in CONFIG_MODEL_TYPES:
            return False, f"model type '{model_type}' is invalid"
        model_id = _model_id_from_entry(entry)
        if not split_model_id(model_id):
            return False, "model_id must use model@instance@provider"
        key = (model_type, model_id)
        if key in seen:
            continue
        seen.add(key)
        normalized_entry = {"model_id": model_id, "parameters": _parameters_from_entry(entry)}
        if isinstance(entry, dict) and entry.get("tenant_id"):
            normalized_entry["tenant_id"] = str(entry["tenant_id"])
        normalized["models"].setdefault(model_type, []).append(normalized_entry)

    raw_defaults = raw_config.get("defaults") or {}
    if not isinstance(raw_defaults, dict):
        return False, "defaults must be an object"

    for raw_model_type, raw_default in raw_defaults.items():
        model_type = canonical_model_type(raw_model_type)
        if model_type not in CONFIG_MODEL_TYPES:
            return False, f"default model type '{raw_model_type}' is invalid"
        model_id = _model_id_from_entry(raw_default)
        if not model_id:
            continue
        if not split_model_id(model_id):
            return False, "default model_id must use model@instance@provider"
        configured_model_ids = {entry["model_id"] for entry in normalized["models"].get(model_type, [])}
        if configured_model_ids and model_id not in configured_model_ids:
            return False, f"default {model_type} model must exist in platform models"
        normalized["defaults"][model_type] = model_id

    for model_type, entries in normalized["models"].items():
        if entries and not normalized["defaults"].get(model_type):
            normalized["defaults"][model_type] = entries[0]["model_id"]

    return True, normalized


def _platform_tenant_id(user, config):
    return config.get("tenant_id") or getattr(user, "id", "")


def _model_entry_parameters(config, model_type, model_id):
    for entry in config.get("models", {}).get(model_type, []):
        if entry.get("model_id") == model_id:
            return deepcopy(entry.get("parameters") or {})
    return {}


def _model_entry_tenant_id(config, model_type, model_id):
    for entry in config.get("models", {}).get(model_type, []):
        if entry.get("model_id") == model_id:
            return entry.get("tenant_id") or ""
    return ""


def _model_info_to_model_id(model_info):
    return build_model_id(model_info["model_name"], model_info.get("model_instance") or "default", model_info["model_provider"])


def _annotate_default_model(model_info, scope, config_model_type=None, parameters=None, tenant_id=None):
    if not model_info:
        return None
    model = deepcopy(model_info)
    model["scope"] = scope
    model["model_id"] = _model_info_to_model_id(model)
    model["parameters"] = deepcopy(parameters or {})
    model["config_model_type"] = config_model_type or canonical_model_type(model.get("model_type"))
    if tenant_id:
        model["tenant_id"] = tenant_id
    return model


def _annotate_added_model(model_info, scope, parameters=None, tenant_id=None):
    model = deepcopy(model_info)
    if "model_id" not in model:
        model["model_id"] = build_model_id(model.get("name"), model.get("instance_name") or "default", model.get("provider_name"))
    model["scope"] = scope
    model["parameters"] = deepcopy(parameters or {})
    if tenant_id:
        model["tenant_id"] = tenant_id
    if isinstance(model.get("model_type"), str):
        model["model_type"] = [model["model_type"]]
    return model


def _resolve_platform_model_entry(tenant_id, model_type, entry, list_shape=False):
    model_id = entry.get("model_id")
    unified_tenant_ids = model_catalog_service.find_unified_model_owners(model_id, display_model_type(model_type))
    configured_tenant_id = entry.get("tenant_id")
    if configured_tenant_id and configured_tenant_id not in unified_tenant_ids:
        return None
    tenant_id = configured_tenant_id or (unified_tenant_ids[0] if unified_tenant_ids else "")
    if not tenant_id:
        return None
    model_info = models_api_service._get_model_info(tenant_id, model_id, model_type)
    if not model_info:
        return None
    if list_shape:
        return _annotate_added_model(
            {
                "model_type": [display_model_type(model_type)],
                "name": model_info["model_name"],
                "provider_name": model_info["model_provider"],
                "instance_name": model_info["model_instance"],
            },
            SCOPE_PLATFORM,
            entry.get("parameters") or {},
            tenant_id,
        )
    return _annotate_default_model(model_info, SCOPE_PLATFORM, model_type, entry.get("parameters") or {}, tenant_id)


def _filter_config_models(models_by_type, model_type_filter):
    model_type_filter = canonical_model_type(model_type_filter)
    if not model_type_filter:
        return models_by_type.items()
    return [(model_type_filter, models_by_type.get(model_type_filter, []))]


def list_platform_models(user, model_type_filter=None):
    config = load_platform_config()
    tenant_id = _platform_tenant_id(user, config)
    platform_models = []

    for model_type, entries in _filter_config_models(config.get("models", {}), model_type_filter):
        for entry in entries:
            model = _resolve_platform_model_entry(tenant_id, model_type, entry, list_shape=True)
            if model:
                platform_models.append(model)
    return True, {"models": platform_models, "tenant_id": tenant_id}


def list_personal_models(user, model_type_filter=None):
    success, result = models_api_service.list_tenant_added_models(
        getattr(user, "id", ""),
        display_model_type(model_type_filter) if model_type_filter else None,
    )
    if not success:
        return False, result
    tenant_id = getattr(user, "id", "")
    return True, {"models": [_annotate_added_model(model, SCOPE_PERSONAL, tenant_id=tenant_id) for model in result], "tenant_id": tenant_id}


def list_shared_models(user, model_type_filter=None):
    success, result = model_catalog_service.list_shared_models_for_user(
        user,
        display_model_type(model_type_filter) if model_type_filter else None,
    )
    if not success:
        return False, result
    return True, {
        "models": [
            _annotate_added_model(
                model,
                SCOPE_SHARED,
                tenant_id=model.get("owner_tenant_id"),
            )
            for model in result
        ]
    }


def _dedupe_models(models):
    deduped = {}
    scope_rank = {SCOPE_PLATFORM: 0, SCOPE_SHARED: 1, SCOPE_PERSONAL: 2}
    for model in models:
        key = (model.get("model_id"), tuple(model.get("model_type") or []))
        if key not in deduped or scope_rank.get(model.get("scope"), 0) > scope_rank.get(deduped[key].get("scope"), 0):
            deduped[key] = model
    return list(deduped.values())


def list_models_for_scope(user, scope=SCOPE_EFFECTIVE, model_type_filter=None):
    scope = scope or SCOPE_EFFECTIVE
    if scope not in VALID_SCOPES:
        return False, f"scope '{scope}' is invalid"
    role = get_user_model_config_role(user)
    if not can_read_scope(role, scope):
        return False, "Permission denied"

    if scope == SCOPE_PLATFORM:
        return list_platform_models(user, model_type_filter)
    if scope == SCOPE_PERSONAL:
        return list_personal_models(user, model_type_filter)

    success, platform_result = list_platform_models(user, model_type_filter)
    if not success:
        return False, platform_result
    models = list(platform_result["models"])
    tenant_id = platform_result.get("tenant_id")
    success, shared_result = list_shared_models(user, model_type_filter)
    if not success:
        return False, shared_result
    models.extend(shared_result["models"])
    success, personal_result = list_personal_models(user, model_type_filter)
    if not success:
        return False, personal_result
    models.extend(personal_result["models"])
    return True, {"models": _dedupe_models(models), "tenant_id": tenant_id, "role": role}


def _platform_default_models(user):
    config = load_platform_config()
    tenant_id = _platform_tenant_id(user, config)
    models = []

    if config.get("defaults"):
        for model_type, model_id in config["defaults"].items():
            unified_tenant_ids = model_catalog_service.find_unified_model_owners(model_id, display_model_type(model_type))
            configured_tenant_id = _model_entry_tenant_id(config, model_type, model_id)
            if configured_tenant_id and configured_tenant_id not in unified_tenant_ids:
                continue
            model_tenant_id = configured_tenant_id or (unified_tenant_ids[0] if unified_tenant_ids else "")
            if not model_tenant_id:
                continue
            model_info = models_api_service._get_model_info(model_tenant_id, model_id, model_type)
            model = _annotate_default_model(
                model_info,
                SCOPE_PLATFORM,
                model_type,
                _model_entry_parameters(config, model_type, model_id),
                model_tenant_id,
            )
            if model:
                models.append(model)
        return True, {"models": models, "tenant_id": tenant_id}

    return True, {"models": [], "tenant_id": tenant_id}


def _personal_default_models(user):
    success, result = models_api_service.list_tenant_default_models(getattr(user, "id", ""))
    if not success:
        return False, result
    tenant_id = getattr(user, "id", "")
    return True, {
        "models": [
            _annotate_default_model(
                model,
                SCOPE_PERSONAL,
                tenant_id=model.get("tenant_id") or tenant_id,
            )
            for model in result.get("models", [])
        ],
        "tenant_id": tenant_id,
    }


def _merge_effective_defaults(platform_models, personal_models):
    merged = {}
    for model in platform_models:
        merged[model.get("config_model_type")] = model
    for model in personal_models:
        merged[model.get("config_model_type")] = model
    return list(merged.values())


def list_default_models_for_scope(user, scope=SCOPE_EFFECTIVE):
    scope = scope or SCOPE_EFFECTIVE
    if scope not in VALID_SCOPES:
        return False, f"scope '{scope}' is invalid"
    role = get_user_model_config_role(user)
    if not can_read_scope(role, scope):
        return False, "Permission denied"

    if scope == SCOPE_PLATFORM:
        return _platform_default_models(user)
    if scope == SCOPE_PERSONAL:
        return _personal_default_models(user)

    success, platform_result = _platform_default_models(user)
    if not success:
        return False, platform_result
    models = platform_result["models"]
    success, personal_result = _personal_default_models(user)
    if not success:
        return False, personal_result
    models = _merge_effective_defaults(models, personal_result["models"])
    return True, {"models": models, "role": role, "tenant_id": platform_result.get("tenant_id")}


def _append_platform_model_if_missing(config, model_type, model_id, tenant_id=""):
    models = config.setdefault("models", {}).setdefault(model_type, [])
    if model_id not in {model.get("model_id") for model in models}:
        entry = {"model_id": model_id, "parameters": {}}
        if tenant_id:
            entry["tenant_id"] = tenant_id
        models.append(entry)


def set_default_model_for_scope(user, scope, model_provider, model_instance, model_name, model_type):
    scope = scope or default_write_scope(get_user_model_config_role(user))
    role = get_user_model_config_role(user)
    if scope not in VALID_SCOPES or scope == SCOPE_EFFECTIVE:
        return False, f"scope '{scope}' is invalid for writes"
    if not can_write_scope(role, scope, user):
        return False, "Permission denied"

    config_model_type = canonical_model_type(model_type)
    if config_model_type not in CONFIG_MODEL_TYPES:
        return False, f"model type '{model_type}' is invalid"

    if scope == SCOPE_PERSONAL:
        return models_api_service.set_tenant_default_models(
            getattr(user, "id", ""),
            model_provider,
            model_instance,
            model_name,
            config_model_type,
        )

    config = load_platform_config()
    tenant_id = _platform_tenant_id(user, config)
    if not model_provider and not model_instance and not model_name:
        config.setdefault("defaults", {}).pop(config_model_type, None)
        return save_platform_config(config)
    if not (model_provider and model_instance and model_name):
        return False, "model_provider, model_instance and model_name must be specified together"

    model_id = build_model_id(model_name, model_instance, model_provider)
    model_tenant_id = model_catalog_service.find_unified_model_owner(model_id, display_model_type(config_model_type))
    if not model_tenant_id:
        return False, "Model must be marked as unified before it can be used by platform config"
    success, message = models_api_service._check_model_available(
        model_tenant_id,
        model_provider,
        model_instance,
        model_name,
        config_model_type,
    )
    if not success:
        return False, message

    _append_platform_model_if_missing(config, config_model_type, model_id, model_tenant_id)
    config.setdefault("defaults", {})[config_model_type] = model_id
    config["tenant_id"] = tenant_id
    return save_platform_config(config)


def get_model_config_for_scope(user, scope=SCOPE_EFFECTIVE, model_type_filter=None):
    scope = scope or SCOPE_EFFECTIVE
    role = get_user_model_config_role(user)
    if scope not in VALID_SCOPES:
        return False, f"scope '{scope}' is invalid"
    if not can_read_scope(role, scope):
        return False, "Permission denied"

    success, models_result = list_models_for_scope(user, scope, model_type_filter)
    if not success:
        return False, models_result
    success, defaults_result = list_default_models_for_scope(user, scope)
    if not success:
        return False, defaults_result
    config_model_type = canonical_model_type(model_type_filter)
    if config_model_type:
        defaults_result["models"] = [
            model for model in defaults_result["models"]
            if model.get("config_model_type") == config_model_type
        ]

    return True, {
        "scope": scope,
        "role": role,
        "can_write_platform": can_write_scope(role, SCOPE_PLATFORM, user),
        "can_write_personal": can_write_scope(role, SCOPE_PERSONAL, user),
        "tenant_id": models_result.get("tenant_id"),
        "models": models_result["models"],
        "defaults": defaults_result["models"],
    }


def save_platform_config_from_payload(user, payload):
    role = get_user_model_config_role(user)
    if not can_write_scope(role, SCOPE_PLATFORM, user):
        return False, "Permission denied"

    success, config = normalize_platform_config(payload or {}, fallback_tenant_id=getattr(user, "id", ""))
    if not success:
        return False, config

    tenant_id = _platform_tenant_id(user, config)
    for model_type, entries in config.get("models", {}).items():
        for entry in entries:
            model_name, model_instance, model_provider = split_model_id(entry["model_id"])
            unified_tenant_ids = model_catalog_service.find_unified_model_owners(
                entry["model_id"],
                display_model_type(model_type),
            )
            configured_tenant_id = entry.get("tenant_id")
            if configured_tenant_id and configured_tenant_id not in unified_tenant_ids:
                return False, f"Model '{entry['model_id']}' is not unified for tenant '{configured_tenant_id}'"
            model_tenant_id = configured_tenant_id or (unified_tenant_ids[0] if unified_tenant_ids else "")
            if not model_tenant_id:
                return False, f"Model '{entry['model_id']}' is not marked as unified"
            entry["tenant_id"] = model_tenant_id
            success, message = models_api_service._check_model_available(
                model_tenant_id,
                model_provider,
                model_instance,
                model_name,
                model_type,
            )
            if not success:
                return False, message

    save_platform_config(config)
    return True, config


def _added_model_to_resolved_model(model, config_model_type):
    return {
        "model_provider": model.get("provider_name") or model.get("model_provider"),
        "model_instance": model.get("instance_name") or model.get("model_instance") or "default",
        "model_name": model.get("name") or model.get("model_name"),
        "model_type": display_model_type(config_model_type),
        "enable": model.get("enable", True),
        "scope": model.get("scope"),
        "model_id": model.get("model_id"),
        "parameters": deepcopy(model.get("parameters") or {}),
        "config_model_type": config_model_type,
        "tenant_id": model.get("tenant_id"),
    }


def resolve_model_for_request(user, model_type, requested_model_id=None):
    """Resolve the model a runtime request should use.

    Priority: explicit request model > editor/admin personal default > platform default.
    Explicit models are accepted only when they are visible in the user's effective model pool.
    """
    config_model_type = canonical_model_type(model_type)
    if config_model_type not in CONFIG_MODEL_TYPES:
        return False, f"model type '{model_type}' is invalid"

    if requested_model_id:
        success, result = list_models_for_scope(user, SCOPE_EFFECTIVE, config_model_type)
        if not success:
            return False, result
        for model in result["models"]:
            if model.get("model_id") == requested_model_id:
                return True, _added_model_to_resolved_model(model, config_model_type)
        return False, f"Requested {config_model_type} model is not available for current user"

    success, result = list_default_models_for_scope(user, SCOPE_EFFECTIVE)
    if not success:
        return False, result
    for model in result["models"]:
        if model.get("config_model_type") == config_model_type:
            return True, model
    return False, f"default {config_model_type} model is not configured"
