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

from api.apps.services import model_config_service
from api.db.services.system_settings_service import SystemSettingsService
from common.chat_prompt_config import GENERAL_CHAT_SYSTEM_PROMPT, normalize_prompt_config_for_kb_mode


PLATFORM_CONFIG_SETTING = "chat_config.platform"

ROLE_ADMIN = model_config_service.ROLE_ADMIN
ROLE_EDITOR = model_config_service.ROLE_EDITOR
ROLE_COMMON = model_config_service.ROLE_COMMON

SCOPE_PLATFORM = "platform"
SCOPE_PERSONAL = "personal"
SCOPE_EFFECTIVE = "effective"
VALID_SCOPES = {SCOPE_PLATFORM, SCOPE_PERSONAL, SCOPE_EFFECTIVE}

CHAT_CONFIG_SOURCE_KEY = "_chat_config_source"
CHAT_CONFIG_SOURCE_FIELD = "chat_config_source"
PERSONAL_CHAT_CONFIG_KEY = "_personal_chat_config"
RUNTIME_SELECTION_ONLY_FIELD = "runtime_selection_only"

CHAT_DISPLAY_FIELDS = {
    "icon",
    "description",
}

CHAT_RUNTIME_CONFIG_FIELDS = {
    "llm_id",
    "tenant_llm_id",
    "llm_setting",
    "prompt_config",
    "kb_ids",
    "dataset_ids",
    "top_n",
    "top_k",
    "rerank_id",
    "tenant_rerank_id",
    "similarity_threshold",
    "vector_similarity_weight",
    "meta_data_filter",
}

CHAT_DATASET_SELECTION_FIELDS = {
    "kb_ids",
    "dataset_ids",
}

CHAT_MODEL_SELECTION_FIELDS = {
    "llm_id",
    "llm_setting",
}

CHAT_CONFIG_FIELDS = CHAT_RUNTIME_CONFIG_FIELDS | CHAT_DISPLAY_FIELDS

DEFAULT_CHAT_CONFIG = {
    "icon": "",
    "description": "",
    "llm_id": "",
    "tenant_llm_id": None,
    "llm_setting": {},
    "prompt_config": {
        "system": GENERAL_CHAT_SYSTEM_PROMPT,
        "prologue": "你好！我是你的助手，有什么可以帮你的吗？",
        "parameters": [],
        "empty_response": "",
        "quote": False,
        "tts": False,
        "keyword": False,
        "refine_multiturn": True,
        "use_kg": False,
        "reasoning": False,
        "toc_enhance": False,
    },
    "kb_ids": [],
    "top_n": 6,
    "top_k": 1024,
    "rerank_id": "",
    "tenant_rerank_id": None,
    "similarity_threshold": 0.1,
    "vector_similarity_weight": 0.3,
    "meta_data_filter": {},
}

LEGACY_DEFAULT_CHAT_PROLOGUES = {
    "Hi! I'm your assistant. What can I do for you?",
}
CHINESE_DEFAULT_CHAT_PROLOGUE = "你好！我是你的助手，有什么可以帮你的吗？"

MODEL_DEFAULT_FIELDS = {
    "llm_id": "chat",
}

RUNTIME_LLM_TENANT_FIELD = "_runtime_llm_tenant_id"
RUNTIME_RERANK_TENANT_FIELD = "_runtime_rerank_tenant_id"
RUNTIME_MODEL_TENANT_FIELDS = {
    "llm_id": ("chat", RUNTIME_LLM_TENANT_FIELD),
    "rerank_id": ("rerank", RUNTIME_RERANK_TENANT_FIELD),
}
RUNTIME_METADATA_FIELDS = {field for _, field in RUNTIME_MODEL_TENANT_FIELDS.values()}


def get_user_chat_config_role(user):
    return model_config_service.get_user_model_config_role(user)


def can_read_scope(role, scope):
    if scope in (SCOPE_PLATFORM, SCOPE_EFFECTIVE):
        return True
    return scope == SCOPE_PERSONAL and role in (ROLE_ADMIN, ROLE_EDITOR)


def can_write_scope(role, scope):
    if role == ROLE_ADMIN:
        return scope in (SCOPE_PLATFORM, SCOPE_PERSONAL)
    if role == ROLE_EDITOR:
        return scope == SCOPE_PERSONAL
    return False


def default_write_scope(role):
    if role == ROLE_ADMIN:
        return SCOPE_PLATFORM
    return SCOPE_PERSONAL


def _iter_setting_records(records):
    try:
        return list(records)
    except TypeError:
        return [records] if records else []


def _deep_merge(base, override):
    merged = deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def _model_id_from_default_model(model):
    if not model or model.get("enable") is False:
        return ""
    model_name = model.get("model_name")
    model_instance = model.get("model_instance") or "default"
    model_provider = model.get("model_provider")
    if not (model_name and model_instance and model_provider):
        return ""
    return model_config_service.build_model_id(model_name, model_instance, model_provider)


def _default_model_ids_by_type(user, scope):
    success, result = model_config_service.list_default_models_for_scope(user, scope)
    if not success:
        return {}

    defaults = {}
    for model in result.get("models", []):
        model_type = model.get("config_model_type") or model_config_service.canonical_model_type(model.get("model_type"))
        model_id = _model_id_from_default_model(model)
        if model_type and model_id and model_type not in defaults:
            defaults[model_type] = model_id
    return defaults


def _fill_model_defaults(user, config, scope):
    next_config = deepcopy(config or {})
    if all(next_config.get(field) for field in MODEL_DEFAULT_FIELDS):
        return next_config

    defaults = _default_model_ids_by_type(user, scope)
    for field, model_type in MODEL_DEFAULT_FIELDS.items():
        if not next_config.get(field) and defaults.get(model_type):
            next_config[field] = defaults[model_type]
    return next_config


def _runtime_model_tenant_from_defaults(user, scope, model_type, model_id):
    success, result = model_config_service.list_default_models_for_scope(user, scope)
    if not success:
        return ""

    for model in result.get("models", []):
        model_config_type = model.get("config_model_type") or model_config_service.canonical_model_type(model.get("model_type"))
        candidate_model_id = model.get("model_id") or _model_id_from_default_model(model)
        if model_config_type == model_type and candidate_model_id == model_id:
            return model.get("tenant_id") or ""
    return ""


def _runtime_model_tenant_id(user, scope, model_type, model_id):
    if not model_id:
        return ""

    tenant_id = _runtime_model_tenant_from_defaults(user, scope, model_type, model_id)
    if tenant_id:
        return tenant_id

    success, result = model_config_service.resolve_model_for_request(user, model_type, model_id)
    if not success:
        return ""
    return result.get("tenant_id") or ""


def _with_runtime_model_tenants(user, config, scope):
    next_config = deepcopy(config or {})
    for field, (model_type, runtime_field) in RUNTIME_MODEL_TENANT_FIELDS.items():
        tenant_id = _runtime_model_tenant_id(user, scope, model_type, next_config.get(field))
        if tenant_id:
            next_config[runtime_field] = tenant_id
    return next_config


def _normalize_config_keys(config):
    next_config = deepcopy(config or {})
    if "dataset_ids" in next_config:
        next_config["kb_ids"] = list(next_config.get("dataset_ids") or [])
        next_config.pop("dataset_ids", None)
    return next_config


def _has_dataset_selection(config):
    return bool(CHAT_DATASET_SELECTION_FIELDS.intersection((config or {}).keys()))


def _dataset_selection_from(config):
    return deepcopy(_normalize_config_keys(config).get("kb_ids", []))


def _model_selection_from(config):
    next_config = deepcopy(config or {})
    llm_id = next_config.get("llm_id")
    if not llm_id:
        return None
    return {
        "llm_id": llm_id,
        "llm_setting": deepcopy(next_config.get("llm_setting") or {}),
    }


def _is_custom_model_selection(model_selection, effective_config):
    if not model_selection:
        return False
    return model_selection.get("llm_id") and model_selection.get("llm_id") != (effective_config or {}).get("llm_id")


def _safe_model_setting_from(payload, current_config=None):
    llm_setting = deepcopy((current_config or {}).get("llm_setting") or {})
    requested_setting = payload.get("llm_setting")
    if isinstance(requested_setting, dict) and requested_setting.get("model_type"):
        llm_setting["model_type"] = requested_setting["model_type"]
    return llm_setting


def _common_runtime_selection_update(payload, current_config=None):
    has_model_selection = bool(CHAT_MODEL_SELECTION_FIELDS.intersection((payload or {}).keys()))
    if not _has_dataset_selection(payload) and not has_model_selection:
        return None
    filtered = {key: value for key, value in payload.items() if key not in CHAT_RUNTIME_CONFIG_FIELDS}
    if _has_dataset_selection(payload):
        filtered["kb_ids"] = _dataset_selection_from(payload)
    if payload.get("llm_id"):
        filtered["llm_id"] = payload["llm_id"]
        filtered["llm_setting"] = _safe_model_setting_from(payload, current_config)
    return filtered


def _runtime_selection_only_update(payload, current_config=None):
    has_model_selection = bool(CHAT_MODEL_SELECTION_FIELDS.intersection((payload or {}).keys()))
    if not _has_dataset_selection(payload) and not has_model_selection:
        return None

    filtered = {}
    if _has_dataset_selection(payload):
        kb_ids = _dataset_selection_from(payload)
        filtered["kb_ids"] = kb_ids
        filtered["prompt_config"] = normalize_prompt_config_for_kb_mode(
            (current_config or {}).get("prompt_config"),
            bool(kb_ids),
        )
    if payload.get("llm_id"):
        filtered["llm_id"] = payload["llm_id"]
        filtered["llm_setting"] = _safe_model_setting_from(payload, current_config)
    return filtered


def strip_config_metadata(config):
    next_config = deepcopy(config or {})
    prompt_config = deepcopy(next_config.get("prompt_config") or {})
    prompt_config.pop(CHAT_CONFIG_SOURCE_KEY, None)
    prompt_config.pop(PERSONAL_CHAT_CONFIG_KEY, None)
    next_config["prompt_config"] = prompt_config
    next_config.pop(CHAT_CONFIG_SOURCE_FIELD, None)
    for field in RUNTIME_METADATA_FIELDS:
        next_config.pop(field, None)
    return next_config


def _localize_legacy_default_prompt_text(config):
    next_config = deepcopy(config or {})
    prompt_config = deepcopy(next_config.get("prompt_config") or {})
    prologue = prompt_config.get("prologue")
    if isinstance(prologue, str) and prologue.strip() in LEGACY_DEFAULT_CHAT_PROLOGUES:
        prompt_config["prologue"] = CHINESE_DEFAULT_CHAT_PROLOGUE
    next_config["prompt_config"] = prompt_config
    return next_config


def config_source(config, default=SCOPE_PERSONAL):
    prompt_config = (config or {}).get("prompt_config") or {}
    source = (config or {}).get(CHAT_CONFIG_SOURCE_FIELD) or prompt_config.get(CHAT_CONFIG_SOURCE_KEY)
    if source in (SCOPE_PLATFORM, SCOPE_PERSONAL):
        return source
    return default


def _saved_personal_config(config):
    prompt_config = (config or {}).get("prompt_config") or {}
    saved = prompt_config.get(PERSONAL_CHAT_CONFIG_KEY)
    if isinstance(saved, dict):
        return strip_config_metadata(saved)
    return None


def with_config_source(config, source):
    next_config = _normalize_config_keys(config)
    prompt_config = deepcopy(next_config.get("prompt_config") or {})
    prompt_config[CHAT_CONFIG_SOURCE_KEY] = source
    next_config["prompt_config"] = prompt_config
    return next_config


def normalize_chat_config(raw_config):
    if isinstance(raw_config, str):
        try:
            raw_config = json.loads(raw_config)
        except json.JSONDecodeError:
            return False, "chat config must be valid JSON"
    if raw_config is None:
        raw_config = {}
    if not isinstance(raw_config, dict):
        return False, "chat config must be an object"

    normalized = _deep_merge(DEFAULT_CHAT_CONFIG, _normalize_config_keys(raw_config))
    normalized = {key: normalized[key] for key in DEFAULT_CHAT_CONFIG.keys() if key in normalized}
    if not isinstance(normalized.get("prompt_config"), dict):
        return False, "prompt_config must be an object"
    if not isinstance(normalized.get("llm_setting"), dict):
        return False, "llm_setting must be an object"
    if not isinstance(normalized.get("kb_ids"), list):
        return False, "dataset_ids must be a list"
    if not isinstance(normalized.get("meta_data_filter"), (dict, type(None))):
        return False, "meta_data_filter must be an object"
    return True, _localize_legacy_default_prompt_text(strip_config_metadata(normalized))


def load_platform_config():
    records = _iter_setting_records(SystemSettingsService.get_by_name(PLATFORM_CONFIG_SETTING))
    if not records:
        return deepcopy(DEFAULT_CHAT_CONFIG)

    value = getattr(records[0], "value", "") or ""
    try:
        raw_config = json.loads(value) if isinstance(value, str) else value
    except json.JSONDecodeError:
        logging.warning("Invalid platform chat config JSON in system settings")
        return deepcopy(DEFAULT_CHAT_CONFIG)

    success, result = normalize_chat_config(raw_config)
    if not success:
        logging.warning("Invalid platform chat config ignored: %s", result)
        return deepcopy(DEFAULT_CHAT_CONFIG)
    return result


def save_platform_config(config):
    success, normalized = normalize_chat_config(config)
    if not success:
        return False, normalized

    payload = json.dumps(strip_config_metadata(normalized), ensure_ascii=False)
    records = _iter_setting_records(SystemSettingsService.get_by_name(PLATFORM_CONFIG_SETTING))
    data = {"source": "chat_config", "data_type": "json", "value": payload}
    if records:
        SystemSettingsService.update_by_name(PLATFORM_CONFIG_SETTING, data)
    else:
        SystemSettingsService.save(name=PLATFORM_CONFIG_SETTING, **data)
    return True, normalized


def extract_chat_config(chat):
    if not chat:
        return {}
    if hasattr(chat, "to_dict"):
        data = chat.to_dict()
    elif hasattr(chat, "__dict__"):
        data = vars(chat)
    else:
        data = dict(chat)
    config = {}
    for field in CHAT_CONFIG_FIELDS:
        if field == "dataset_ids":
            continue
        if field in data:
            config[field] = deepcopy(data[field])
    return _normalize_config_keys(config)


def config_to_response(config):
    response = strip_config_metadata(config)
    response["dataset_ids"] = list(response.pop("kb_ids", []) or [])
    return response


def _config_for_storage(config):
    next_config = _normalize_config_keys(config)
    return {field: deepcopy(next_config[field]) for field in CHAT_CONFIG_FIELDS if field in next_config and field != "dataset_ids"}


def build_effective_chat_config(user, personal_config=None):
    role = get_user_chat_config_role(user)
    platform_config = load_platform_config()
    source = SCOPE_PLATFORM
    effective_config = platform_config

    if role in (ROLE_ADMIN, ROLE_EDITOR) and personal_config:
        personal_source = config_source(personal_config, default=SCOPE_PERSONAL)
        if personal_source == SCOPE_PERSONAL:
            source = SCOPE_PERSONAL
            success, normalized_personal_config = normalize_chat_config(personal_config)
            effective_config = normalized_personal_config if success else strip_config_metadata(personal_config)
    effective_config = _fill_model_defaults(user, effective_config, SCOPE_EFFECTIVE)

    return {
        "scope": SCOPE_EFFECTIVE,
        "source": source,
        "role": role,
        "can_write_platform": can_write_scope(role, SCOPE_PLATFORM),
        "can_write_personal": can_write_scope(role, SCOPE_PERSONAL),
        "config": config_to_response(effective_config),
    }


def build_platform_chat_config(user):
    role = get_user_chat_config_role(user)
    platform_config = _fill_model_defaults(user, load_platform_config(), SCOPE_PLATFORM)
    return {
        "scope": SCOPE_PLATFORM,
        "source": SCOPE_PLATFORM,
        "role": role,
        "can_write_platform": can_write_scope(role, SCOPE_PLATFORM),
        "can_write_personal": can_write_scope(role, SCOPE_PERSONAL),
        "config": config_to_response(platform_config),
    }


def build_personal_chat_config(user, personal_config=None):
    role = get_user_chat_config_role(user)
    saved_personal_config = _saved_personal_config(personal_config)
    if saved_personal_config:
        return {
            "scope": SCOPE_PERSONAL,
            "source": SCOPE_PERSONAL,
            "role": role,
            "can_write_platform": can_write_scope(role, SCOPE_PLATFORM),
            "can_write_personal": can_write_scope(role, SCOPE_PERSONAL),
            "config": config_to_response(saved_personal_config),
        }

    source = config_source(personal_config, default=SCOPE_PERSONAL)
    if source == SCOPE_PLATFORM:
        return {
            "scope": SCOPE_PERSONAL,
            "source": SCOPE_PLATFORM,
            "role": role,
            "can_write_platform": can_write_scope(role, SCOPE_PLATFORM),
            "can_write_personal": can_write_scope(role, SCOPE_PERSONAL),
            "config": {},
        }

    return {
        "scope": SCOPE_PERSONAL,
        "source": source,
        "role": role,
        "can_write_platform": can_write_scope(role, SCOPE_PLATFORM),
        "can_write_personal": can_write_scope(role, SCOPE_PERSONAL),
        "config": config_to_response(personal_config or {}),
    }


def build_chat_config_for_scope(user, scope=SCOPE_EFFECTIVE, personal_config=None):
    scope = scope or SCOPE_EFFECTIVE
    role = get_user_chat_config_role(user)
    if scope not in VALID_SCOPES:
        return False, f"scope '{scope}' is invalid"
    if not can_read_scope(role, scope):
        return False, "Permission denied"
    if scope == SCOPE_PLATFORM:
        return True, build_platform_chat_config(user)
    if scope == SCOPE_PERSONAL:
        return True, build_personal_chat_config(user, personal_config)
    return True, build_effective_chat_config(user, personal_config)


def effective_config_storage_fields(user, personal_config=None, *, include_runtime=False):
    effective = build_effective_chat_config(user, personal_config)
    storage_config = _config_for_storage(effective["config"])
    if include_runtime:
        storage_config = _with_runtime_model_tenants(user, storage_config, SCOPE_EFFECTIVE)
    return with_config_source(storage_config, effective["source"])


def platform_config_storage_fields(user=None, *, include_runtime=False):
    platform_config = load_platform_config()
    if user is not None:
        platform_config = _fill_model_defaults(user, platform_config, SCOPE_PLATFORM)
    storage_config = _config_for_storage(platform_config)
    if include_runtime and user is not None:
        storage_config = _with_runtime_model_tenants(user, storage_config, SCOPE_PLATFORM)
    return with_config_source(storage_config, SCOPE_PLATFORM)


def apply_effective_config_to_chat_dict(user, chat):
    data = deepcopy(chat or {})
    chat_kb_ids = _dataset_selection_from(data) if _has_dataset_selection(data) else None
    chat_model_selection = _model_selection_from(data)
    effective = build_effective_chat_config(user, extract_chat_config(data))
    for key, value in _config_for_storage(effective["config"]).items():
        data[key] = value
    if chat_kb_ids is not None:
        data["kb_ids"] = chat_kb_ids
    if _is_custom_model_selection(chat_model_selection, effective["config"]):
        data["llm_id"] = chat_model_selection["llm_id"]
        data["llm_setting"] = chat_model_selection["llm_setting"]
    data[CHAT_CONFIG_SOURCE_FIELD] = effective["source"]
    data["chat_config_role"] = effective["role"]
    data["can_write_chat_config_platform"] = effective["can_write_platform"]
    data["can_write_chat_config_personal"] = effective["can_write_personal"]
    if "prompt_config" in data:
        data["prompt_config"] = strip_config_metadata({"prompt_config": data["prompt_config"]})["prompt_config"]
    return data


def apply_effective_config_to_dialog(user, dialog):
    dialog_config = extract_chat_config(dialog)
    dialog_kb_ids = deepcopy(dialog_config["kb_ids"]) if "kb_ids" in dialog_config else None
    dialog_model_selection = _model_selection_from(dialog_config)
    effective = build_effective_chat_config(user, dialog_config)
    fields = effective_config_storage_fields(user, dialog_config, include_runtime=True)
    if _is_custom_model_selection(dialog_model_selection, effective["config"]):
        fields["llm_id"] = dialog_model_selection["llm_id"]
        fields["llm_setting"] = dialog_model_selection["llm_setting"]
        runtime_llm_tenant_id = _runtime_model_tenant_id(user, SCOPE_EFFECTIVE, "chat", dialog_model_selection["llm_id"])
        if runtime_llm_tenant_id:
            fields[RUNTIME_LLM_TENANT_FIELD] = runtime_llm_tenant_id
    for key, value in fields.items():
        setattr(dialog, key, value)
    if dialog_kb_ids is not None:
        setattr(dialog, "kb_ids", dialog_kb_ids)
    if hasattr(dialog, "prompt_config"):
        dialog.prompt_config = strip_config_metadata({"prompt_config": dialog.prompt_config})["prompt_config"]
    return dialog


def apply_platform_config_to_dialog(dialog):
    fields = platform_config_storage_fields()
    for key, value in fields.items():
        setattr(dialog, key, value)
    if hasattr(dialog, "prompt_config"):
        dialog.prompt_config = strip_config_metadata({"prompt_config": dialog.prompt_config})["prompt_config"]
    return dialog


def apply_platform_defaults_to_create_payload(user, payload, *, allow_personal=False):
    role = get_user_chat_config_role(user)
    requested_source = payload.get(CHAT_CONFIG_SOURCE_FIELD)
    if allow_personal and requested_source == SCOPE_PERSONAL and can_write_scope(role, SCOPE_PERSONAL):
        ok, filtered = filter_chat_update_payload(user, payload)
        return ok, filtered

    merged = deepcopy(payload)
    runtime_selection_only = merged.pop(RUNTIME_SELECTION_ONLY_FIELD, False) is True
    platform_config = platform_config_storage_fields(user)
    explicit_dataset_selection = _has_dataset_selection(payload)
    explicit_model_selection = runtime_selection_only and bool(payload.get("llm_id"))
    for key, value in platform_config.items():
        if key in CHAT_DISPLAY_FIELDS and key in merged:
            continue
        if explicit_dataset_selection and key in CHAT_DATASET_SELECTION_FIELDS:
            continue
        if explicit_model_selection and key in CHAT_MODEL_SELECTION_FIELDS:
            continue
        merged[key] = value
    return True, merged


def filter_chat_update_payload(user, payload, current_config=None):
    role = get_user_chat_config_role(user)
    payload = deepcopy(payload or {})
    runtime_selection_only = payload.pop(RUNTIME_SELECTION_ONLY_FIELD, False) is True
    requested_source = payload.pop(CHAT_CONFIG_SOURCE_FIELD, None)
    setting_fields = CHAT_RUNTIME_CONFIG_FIELDS.intersection(payload.keys())

    if runtime_selection_only:
        runtime_payload = _runtime_selection_only_update(payload, current_config)
        if runtime_payload is None:
            return False, "Runtime selection requires dataset_ids or llm_id"
        return True, runtime_payload

    if requested_source == SCOPE_PLATFORM:
        if not can_write_scope(role, SCOPE_PERSONAL):
            common_payload = _common_runtime_selection_update(payload, current_config)
            if common_payload is not None:
                return True, common_payload
            return False, "Permission denied"
        non_setting_payload = {key: value for key, value in payload.items() if key not in CHAT_CONFIG_FIELDS}
        current_config = deepcopy(current_config or {})
        prompt_config = deepcopy(current_config.get("prompt_config") or {})
        saved_personal_config = _saved_personal_config(current_config)
        if saved_personal_config is None and config_source(current_config, default=SCOPE_PLATFORM) == SCOPE_PERSONAL:
            saved_personal_config = strip_config_metadata(current_config)
        if saved_personal_config:
            prompt_config[PERSONAL_CHAT_CONFIG_KEY] = saved_personal_config
        else:
            prompt_config.pop(PERSONAL_CHAT_CONFIG_KEY, None)
        prompt_config[CHAT_CONFIG_SOURCE_KEY] = SCOPE_PLATFORM
        non_setting_payload["prompt_config"] = prompt_config
        return True, non_setting_payload

    if setting_fields and not can_write_scope(role, SCOPE_PERSONAL):
        common_payload = _common_runtime_selection_update(payload, current_config)
        if common_payload is not None:
            return True, common_payload
        return False, "Permission denied"

    if setting_fields:
        prompt_config = deepcopy(payload.get("prompt_config") or {})
        if not isinstance(prompt_config, dict):
            return False, "prompt_config must be an object"
        prompt_config[CHAT_CONFIG_SOURCE_KEY] = SCOPE_PERSONAL
        payload["prompt_config"] = prompt_config

    if "dataset_ids" in payload:
        payload["kb_ids"] = payload.pop("dataset_ids")

    return True, payload
