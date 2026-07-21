import hashlib
import json
import logging
import os
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import urlparse

import requests

from api.apps.services.ruoyi_auth_service import strip_bearer_prefix
from common.file_utils import get_project_base_directory


logger = logging.getLogger(__name__)


class DifyVisibleAppsError(Exception):
    def __init__(
        self,
        message: str,
        *,
        http_status: int = 503,
        error_code: str = "DIFY_VISIBLE_APPS_ERROR",
        retryable: bool = False,
    ):
        super().__init__(message)
        self.http_status = http_status
        self.error_code = error_code
        self.retryable = retryable


def _runtime_config_path() -> Path:
    return Path(get_project_base_directory()) / "conf" / "runtime-config.json"


def _runtime_console_api_url() -> str:
    config_path = _runtime_config_path()
    if not config_path.exists():
        return ""

    try:
        with config_path.open(encoding="utf-8") as file:
            config = json.load(file)
    except (OSError, json.JSONDecodeError) as exc:
        raise DifyVisibleAppsError(
            "Dify runtime configuration is invalid",
            http_status=503,
            error_code="DIFY_RUNTIME_CONFIG_INVALID",
            retryable=False,
        ) from exc

    if not isinstance(config, Mapping):
        raise DifyVisibleAppsError(
            "Dify runtime configuration must be a JSON object",
            http_status=503,
            error_code="DIFY_RUNTIME_CONFIG_INVALID",
            retryable=False,
        )
    return str(config.get("difyConsoleApiUrl") or "").strip()


def _visible_apps_url(console_api_url: str = "") -> str:
    base_url = console_api_url.strip() or _runtime_console_api_url()
    if not base_url:
        explicit_url = os.getenv("DIFY_VISIBLE_APPS_URL", "").strip()
        if explicit_url:
            return explicit_url
        base_url = (
            os.getenv("DIFY_CONSOLE_API_URL", "").strip()
            or os.getenv("DIFY_CONSOLE_API_BASE_URL", "").strip()
            or os.getenv("DIFY_BASE_URL", "").strip()
        )
    if not base_url:
        raise DifyVisibleAppsError(
            "Dify visible apps endpoint is not configured",
            http_status=503,
            error_code="DIFY_NOT_CONFIGURED",
            retryable=True,
        )

    base_url = base_url.rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise DifyVisibleAppsError(
            "Dify console API URL must start with http:// or https://",
            http_status=400,
            error_code="DIFY_CONSOLE_API_URL_INVALID",
            retryable=False,
        )
    if base_url.endswith("/console/api"):
        return f"{base_url}/ragflow/apps"
    return f"{base_url}/console/api/ragflow/apps"


def _log_dify_outbound_request(
    method: str,
    url: str,
    *,
    headers: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
    json_body: Any = None,
) -> None:
    def dumps(value: Any) -> str:
        try:
            return json.dumps(value, ensure_ascii=False, default=str)
        except Exception:
            return repr(value)

    logger.warning(
        "Dify outbound request plaintext: method=%s url=%s headers=%s params=%s json_body=%s",
        method.upper(),
        url,
        dumps(dict(headers or {})),
        dumps(dict(params or {})),
        dumps(json_body),
    )


def _decode_response(response) -> Mapping[str, Any]:
    if response.status_code < 200 or response.status_code >= 300:
        error_code = {
            401: "RUOYI_TOKEN_INVALID",
            403: "RUOYI_USER_FORBIDDEN",
            502: "DIFY_RUOYI_BAD_GATEWAY",
            503: "DIFY_RUOYI_UNAVAILABLE",
        }.get(response.status_code, "DIFY_VISIBLE_APPS_HTTP_ERROR")
        raise DifyVisibleAppsError(
            f"Dify visible apps request failed with HTTP {response.status_code}",
            http_status=response.status_code,
            error_code=error_code,
            retryable=response.status_code in {502, 503},
        )

    try:
        payload = response.json()
    except Exception as exc:
        raise DifyVisibleAppsError(
            "Dify visible apps response is not valid JSON",
            http_status=502,
            error_code="DIFY_VISIBLE_APPS_BAD_RESPONSE",
            retryable=True,
        ) from exc

    if not isinstance(payload, Mapping):
        raise DifyVisibleAppsError(
            "Dify visible apps response must be a JSON object",
            http_status=502,
            error_code="DIFY_VISIBLE_APPS_BAD_RESPONSE",
            retryable=True,
        )
    return payload


def _sanitize_app(app: Any) -> dict[str, Any] | None:
    if not isinstance(app, Mapping):
        return None

    api_keys = app.get("api_keys")
    if not isinstance(api_keys, list):
        api_keys = []
    api_key_count = len(
        [key for key in api_keys if isinstance(key, str) and key.strip()]
    )
    api_enabled = bool(app.get("api_enabled"))

    return {
        "id": str(app.get("id") or ""),
        "name": str(app.get("name") or ""),
        "app_type": str(app.get("app_type") or ""),
        "agent_type": app.get("agent_type")
        if app.get("agent_type") is not None
        else None,
        "service_api_url": str(app.get("service_api_url") or ""),
        "api_enabled": api_enabled,
        "has_api_key": api_key_count > 0,
        "api_key_count": api_key_count,
        "callable": api_enabled and api_key_count > 0,
    }


def _visible_apps_data(
    ruoyi_token: str,
    console_api_url: str = "",
    *,
    session=None,
) -> list[Mapping[str, Any]]:
    token = strip_bearer_prefix(ruoyi_token)
    if not token:
        raise DifyVisibleAppsError(
            "RuoYi token is required",
            http_status=401,
            error_code="RUOYI_TOKEN_REQUIRED",
            retryable=False,
        )

    client = session or requests
    timeout = float(os.getenv("DIFY_VISIBLE_APPS_TIMEOUT", "10"))
    url = _visible_apps_url(console_api_url)
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
        "X-RuoYi-Authorization": f"Bearer {token}",
    }
    _log_dify_outbound_request("GET", url, headers=headers)
    response = client.get(
        url,
        headers=headers,
        timeout=timeout,
    )
    payload = _decode_response(response)
    data = payload.get("data", [])
    if not isinstance(data, list):
        raise DifyVisibleAppsError(
            "Dify visible apps response data must be an array",
            http_status=502,
            error_code="DIFY_VISIBLE_APPS_BAD_RESPONSE",
            retryable=True,
        )
    return [item for item in data if isinstance(item, Mapping)]


def list_visible_apps(
    ruoyi_token: str,
    console_api_url: str = "",
    *,
    session=None,
) -> list[dict[str, Any]]:
    apps = [
        _sanitize_app(item)
        for item in _visible_apps_data(
            ruoyi_token,
            console_api_url,
            session=session,
        )
    ]
    return [item for item in apps if item and item["id"] and item["name"]]


def _service_endpoint_url(service_api_url: str, endpoint: str) -> str:
    base_url = service_api_url.strip().rstrip("/")
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise DifyVisibleAppsError(
            "Dify app service API URL is invalid",
            http_status=502,
            error_code="DIFY_APP_SERVICE_URL_INVALID",
            retryable=False,
        )
    return f"{base_url}/{endpoint.lstrip('/')}"


def _service_api_key(app: Mapping[str, Any]) -> str:
    api_keys = app.get("api_keys")
    if not isinstance(api_keys, list):
        api_keys = []
    return next(
        (key.strip() for key in api_keys if isinstance(key, str) and key.strip()),
        "",
    )


def _upstream_error_code(response) -> str:
    try:
        payload = response.json()
    except Exception:
        return ""
    if not isinstance(payload, Mapping):
        return ""

    error_code = payload.get("code")
    if not isinstance(error_code, str):
        return ""
    normalized = "".join(
        character
        for character in error_code.strip()
        if character.isascii() and (character.isalnum() or character in {"_", "-"})
    )
    return normalized[:80]


def _service_headers(api_key: str, ruoyi_token: str = "") -> dict[str, str]:
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    token = strip_bearer_prefix(ruoyi_token)
    if token:
        headers["X-RuoYi-Authorization"] = f"Bearer {token}"
    return headers


def _resolve_service_app(
    app_id: str,
    ruoyi_token: str,
    console_api_url: str,
    *,
    session=None,
) -> tuple[Mapping[str, Any], str]:
    normalized_app_id = str(app_id or "").strip()
    if not normalized_app_id:
        raise DifyVisibleAppsError(
            "Dify app ID is required",
            http_status=400,
            error_code="DIFY_APP_ID_REQUIRED",
            retryable=False,
        )

    app = next(
        (
            item
            for item in _visible_apps_data(
                ruoyi_token,
                console_api_url,
                session=session,
            )
            if str(item.get("id") or "").strip() == normalized_app_id
        ),
        None,
    )
    if app is None:
        raise DifyVisibleAppsError(
            "Dify app is not visible to the current user",
            http_status=404,
            error_code="DIFY_APP_NOT_VISIBLE",
            retryable=False,
        )
    if not bool(app.get("api_enabled")):
        raise DifyVisibleAppsError(
            "Dify app API is disabled",
            http_status=409,
            error_code="DIFY_APP_API_DISABLED",
            retryable=False,
        )

    api_key = _service_api_key(app)
    if not api_key:
        raise DifyVisibleAppsError(
            "Dify app does not have a Service API key configured",
            http_status=409,
            error_code="DIFY_APP_API_KEY_MISSING",
            retryable=False,
        )
    return app, api_key


def _decode_service_response(response, operation: str) -> Mapping[str, Any]:
    if response.status_code < 200 or response.status_code >= 300:
        upstream_error_code = _upstream_error_code(response)
        upstream_error_suffix = (
            f" (Dify error: {upstream_error_code})"
            if upstream_error_code
            else ""
        )
        raise DifyVisibleAppsError(
            f"Dify app {operation} request failed with HTTP {response.status_code}{upstream_error_suffix}",
            http_status=502,
            error_code=f"DIFY_APP_{operation.upper()}_HTTP_ERROR",
            retryable=response.status_code >= 500,
        )

    try:
        payload = response.json()
    except Exception as exc:
        raise DifyVisibleAppsError(
            f"Dify app {operation} response is not valid JSON",
            http_status=502,
            error_code=f"DIFY_APP_{operation.upper()}_BAD_RESPONSE",
            retryable=True,
        ) from exc
    if not isinstance(payload, Mapping):
        raise DifyVisibleAppsError(
            f"Dify app {operation} response is invalid",
            http_status=502,
            error_code=f"DIFY_APP_{operation.upper()}_BAD_RESPONSE",
            retryable=True,
        )
    return payload


def _normalize_app_mode(value: Any) -> str:
    mode = str(value or "").strip().lower()
    if mode in {
        "chat",
        "advanced-chat",
        "agent-chat",
        "agent",
        "completion",
        "workflow",
    }:
        return mode
    raise DifyVisibleAppsError(
        "Dify app mode is not supported",
        http_status=409,
        error_code="DIFY_APP_MODE_UNSUPPORTED",
        retryable=False,
    )


def _sanitize_input_forms(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []

    forms: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping) or len(item) != 1:
            continue
        input_type, raw_form = next(iter(item.items()))
        if not isinstance(raw_form, Mapping):
            continue
        variable = str(raw_form.get("variable") or "").strip()
        if not variable:
            continue

        options: list[dict[str, str]] = []
        raw_options = raw_form.get("options")
        if isinstance(raw_options, list):
            for raw_option in raw_options:
                if isinstance(raw_option, Mapping):
                    option_value = str(
                        raw_option.get("value") or raw_option.get("label") or ""
                    ).strip()
                    option_label = str(
                        raw_option.get("label") or option_value
                    ).strip()
                else:
                    option_value = str(raw_option or "").strip()
                    option_label = option_value
                if option_value:
                    options.append({"value": option_value, "label": option_label})

        forms.append(
            {
                "variable": variable,
                "label": str(raw_form.get("label") or variable),
                "type": str(input_type or "text-input"),
                "required": bool(raw_form.get("required")),
                "placeholder": str(raw_form.get("placeholder") or ""),
                "default": raw_form.get("default"),
                "options": options,
            }
        )
    return forms


def _load_app_configuration(
    app_id: str,
    ruoyi_token: str,
    console_api_url: str,
    *,
    session=None,
) -> tuple[Mapping[str, Any], str, dict[str, Any]]:
    app, api_key = _resolve_service_app(
        app_id,
        ruoyi_token,
        console_api_url,
        session=session,
    )
    client = session or requests
    timeout = float(os.getenv("DIFY_APP_CHAT_TIMEOUT", "120"))
    service_api_url = str(app.get("service_api_url") or "")
    headers = _service_headers(api_key, ruoyi_token)
    app_type = str(app.get("app_type") or "").strip()
    if app_type:
        mode = _normalize_app_mode(app_type)
    else:
        info_url = _service_endpoint_url(service_api_url, "info")
        _log_dify_outbound_request("GET", info_url, headers=headers)
        info = _decode_service_response(
            client.get(
                info_url,
                headers=headers,
                timeout=timeout,
            ),
            "info",
        )
        mode = _normalize_app_mode(info.get("mode"))
    parameters_url = _service_endpoint_url(service_api_url, "parameters")
    _log_dify_outbound_request("GET", parameters_url, headers=headers)
    parameters = _decode_service_response(
        client.get(
            parameters_url,
            headers=headers,
            timeout=timeout,
        ),
        "parameters",
    )
    return app, api_key, {
        "mode": mode,
        "input_forms": _sanitize_input_forms(parameters.get("user_input_form")),
    }


def get_app_parameters(
    app_id: str,
    ruoyi_token: str,
    console_api_url: str = "",
    *,
    server_managed_variables: Iterable[str] = (),
    session=None,
) -> dict[str, Any]:
    _app, _api_key, configuration = _load_app_configuration(
        app_id,
        ruoyi_token,
        console_api_url,
        session=session,
    )
    server_managed = {
        str(variable).strip()
        for variable in server_managed_variables
        if str(variable).strip()
    }
    if not server_managed:
        return configuration
    return {
        **configuration,
        "input_forms": [
            form
            for form in configuration["input_forms"]
            if str(form.get("variable") or "") not in server_managed
        ],
    }


def _is_empty_input(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return isinstance(value, (list, tuple, Mapping)) and not value


def _normalize_inputs(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise DifyVisibleAppsError(
            "Dify app inputs must be an object",
            http_status=400,
            error_code="DIFY_APP_INPUTS_INVALID",
            retryable=False,
        )
    return {
        str(key): item
        for key, item in value.items()
        if str(key).strip()
    }


def _apply_trusted_inputs(
    inputs: Mapping[str, Any],
    trusted_inputs: Mapping[str, Any] | None,
    input_forms: list[Mapping[str, Any]],
) -> dict[str, Any]:
    if not trusted_inputs:
        return dict(inputs)

    declared_variables = {
        str(form.get("variable") or "").strip() for form in input_forms
    }
    result = dict(inputs)
    for variable, value in trusted_inputs.items():
        normalized_variable = str(variable).strip()
        if normalized_variable in declared_variables:
            # Never accept identity values supplied by the browser.
            result[normalized_variable] = value
    return result


def _validate_required_inputs(
    inputs: Mapping[str, Any], input_forms: list[Mapping[str, Any]]
) -> None:
    missing = [
        str(form.get("label") or form.get("variable") or "input")
        for form in input_forms
        if form.get("required") and _is_empty_input(inputs.get(str(form.get("variable") or "")))
    ]
    if missing:
        raise DifyVisibleAppsError(
            f"Dify app input is required: {', '.join(missing)}",
            http_status=400,
            error_code="DIFY_APP_INPUT_REQUIRED",
            retryable=False,
        )


def _workflow_answer(result: Mapping[str, Any]) -> str:
    data = result.get("data")
    if not isinstance(data, Mapping):
        raise DifyVisibleAppsError(
            "Dify workflow response is invalid",
            http_status=502,
            error_code="DIFY_APP_WORKFLOW_BAD_RESPONSE",
            retryable=True,
        )
    if str(data.get("status") or "").lower() != "succeeded":
        raise DifyVisibleAppsError(
            "Dify workflow did not complete successfully",
            http_status=502,
            error_code="DIFY_APP_WORKFLOW_FAILED",
            retryable=False,
        )
    outputs = data.get("outputs")
    if not isinstance(outputs, Mapping):
        raise DifyVisibleAppsError(
            "Dify workflow outputs are invalid",
            http_status=502,
            error_code="DIFY_APP_WORKFLOW_BAD_RESPONSE",
            retryable=True,
        )
    for key in ("answer", "text", "result", "output"):
        if isinstance(outputs.get(key), str):
            return outputs[key]
    return json.dumps(outputs, ensure_ascii=False, default=str)


def send_app_chat_message(
    app_id: str,
    query: str,
    user: str,
    conversation_id: str = "",
    inputs: Mapping[str, Any] | None = None,
    *,
    trusted_inputs: Mapping[str, Any] | None = None,
    ruoyi_token: str,
    console_api_url: str = "",
    session=None,
) -> dict[str, str]:
    normalized_query = str(query or "").strip()
    if not normalized_query:
        raise DifyVisibleAppsError(
            "Message query is required",
            http_status=400,
            error_code="DIFY_MESSAGE_QUERY_REQUIRED",
            retryable=False,
        )

    app, api_key, configuration = _load_app_configuration(
        app_id,
        ruoyi_token,
        console_api_url,
        session=session,
    )
    normalized_inputs = _apply_trusted_inputs(
        _normalize_inputs(inputs),
        trusted_inputs,
        configuration["input_forms"],
    )
    _validate_required_inputs(normalized_inputs, configuration["input_forms"])

    mode = configuration["mode"]
    body: dict[str, Any] = {
        "inputs": normalized_inputs,
        "response_mode": "blocking",
        "user": str(user or "ragflow-user"),
    }
    endpoint = ""
    operation = ""
    if mode in {"chat", "advanced-chat", "agent-chat", "agent"}:
        endpoint = "chat-messages"
        operation = "chat"
        body["query"] = normalized_query
        if conversation_id.strip():
            body["conversation_id"] = conversation_id.strip()
    elif mode == "completion":
        endpoint = "completion-messages"
        operation = "completion"
    else:
        endpoint = "workflows/run"
        operation = "workflow"

    client = session or requests
    timeout = float(os.getenv("DIFY_APP_CHAT_TIMEOUT", "120"))
    request_headers = _service_headers(api_key, ruoyi_token)
    forwarded_ruoyi_token = strip_bearer_prefix(request_headers.get("X-RuoYi-Authorization", ""))
    if forwarded_ruoyi_token:
        logger.info(
            "Dify execution request: app_id=%s operation=%s endpoint=%s "
            "has_x_ruoyi_authorization=true token_length=%d token_sha256_prefix=%s",
            app_id,
            operation,
            endpoint,
            len(forwarded_ruoyi_token),
            hashlib.sha256(forwarded_ruoyi_token.encode("utf-8")).hexdigest()[:12],
        )
    else:
        logger.warning(
            "Dify execution request: app_id=%s operation=%s endpoint=%s "
            "has_x_ruoyi_authorization=false",
            app_id,
            operation,
            endpoint,
        )
    url = _service_endpoint_url(str(app.get("service_api_url") or ""), endpoint)
    _log_dify_outbound_request(
        "POST",
        url,
        headers=request_headers,
        json_body=body,
    )
    result = _decode_service_response(
        client.post(
            url,
            headers=request_headers,
            json=body,
            timeout=timeout,
        ),
        operation,
    )
    if mode == "workflow":
        answer = _workflow_answer(result)
    else:
        answer = result.get("answer")
        if not isinstance(answer, str):
            raise DifyVisibleAppsError(
                f"Dify app {operation} response is invalid",
                http_status=502,
                error_code=f"DIFY_APP_{operation.upper()}_BAD_RESPONSE",
                retryable=True,
            )

    return {
        "answer": answer,
        "conversation_id": str(result.get("conversation_id") or ""),
        "mode": mode,
    }
