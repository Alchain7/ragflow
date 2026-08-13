import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping
from urllib.parse import urlparse

import requests

from api.apps.services.ruoyi_auth_service import strip_bearer_prefix
from common.file_utils import get_project_base_directory


logger = logging.getLogger(__name__)


_DEBUG_PAYLOAD_MISSING = object()
_DIFY_RESPONSE_DEBUG_MAX_CHARS = 8192
_DIFY_RESPONSE_DEBUG_MAX_EVENTS = 200
_DIFY_RESPONSE_HEADER_ALLOWLIST = {
    "content-type",
    "server",
    "x-env",
    "x-request-id",
    "x-trace-id",
    "x-version",
}
_DIFY_DEBUG_SENSITIVE_KEY_MARKERS = {
    "accesstoken",
    "apikey",
    "authorization",
    "cookie",
    "credential",
    "idcard",
    "password",
    "secret",
    "token",
}
_DIFY_DEBUG_BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+[^\s\"',;]+")
_DIFY_DEBUG_API_KEY_PATTERN = re.compile(
    r"(?i)\b(?:app|sk)-[A-Za-z0-9_-]{8,}\b"
)
_DIFY_DEBUG_JWT_PATTERN = re.compile(
    r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"
)
_DIFY_DEBUG_ID_CARD_PATTERN = re.compile(r"(?<!\d)\d{17}[0-9Xx](?!\d)")


class DifyVisibleAppsError(Exception):
    def __init__(
        self,
        message: str,
        *,
        http_status: int = 503,
        error_code: str = "DIFY_VISIBLE_APPS_ERROR",
        retryable: bool = False,
        upstream_status: int | None = None,
        upstream_code: str | int | None = None,
        request_id: str | None = None,
    ):
        super().__init__(message)
        self.http_status = http_status
        self.error_code = error_code
        self.retryable = retryable
        self.upstream_status = upstream_status
        self.upstream_code = upstream_code
        self.request_id = request_id


@dataclass
class DifyAppMessageStream:
    mode: str
    events: Iterator[dict[str, Any]]
    close: Any


def _runtime_config_path() -> Path:
    return Path(get_project_base_directory()) / "conf" / "runtime-config.json"


def _runtime_dify_config() -> Mapping[str, Any]:
    config_path = _runtime_config_path()
    if not config_path.exists():
        return {}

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
    return config


def _runtime_console_api_url() -> str:
    return str(_runtime_dify_config().get("difyConsoleApiUrl") or "").strip()


def _runtime_service_api_allowed_origins() -> list[str]:
    value = _runtime_dify_config().get("difyServiceApiAllowedOrigins")
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return [item.strip() for item in value if item.strip()]
    raise DifyVisibleAppsError(
        "difyServiceApiAllowedOrigins must be a string or string array",
        http_status=503,
        error_code="DIFY_RUNTIME_CONFIG_INVALID",
        retryable=False,
    )


def _configured_console_api_url() -> str:
    return (
        _runtime_console_api_url()
        or os.getenv("DIFY_CONSOLE_API_URL", "").strip()
        or os.getenv("DIFY_CONSOLE_API_BASE_URL", "").strip()
        or os.getenv("DIFY_BASE_URL", "").strip()
    )


def _visible_apps_url(console_api_url: str = "") -> str:
    base_url = console_api_url.strip() or _configured_console_api_url()
    if not base_url:
        explicit_url = os.getenv("DIFY_VISIBLE_APPS_URL", "").strip()
        if explicit_url:
            return explicit_url
        base_url = _configured_console_api_url()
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


def is_dify_plaintext_debug_enabled() -> bool:
    runtime_value = _runtime_dify_config().get("difyPlaintextDebug")
    if isinstance(runtime_value, bool):
        return runtime_value
    if isinstance(runtime_value, str) and runtime_value.strip():
        return runtime_value.strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
    return False


def is_dify_response_debug_enabled() -> bool:
    """Return whether sanitized Dify success responses should be logged."""
    runtime_value = _runtime_dify_config().get("difyResponseDebug")
    if isinstance(runtime_value, bool):
        return runtime_value
    if isinstance(runtime_value, str) and runtime_value.strip():
        return runtime_value.strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
    return False


def _runtime_debug_positive_int(key: str, default: int, maximum: int) -> int:
    value = _runtime_dify_config().get(key)
    try:
        normalized = int(value)
    except (TypeError, ValueError):
        return default
    if normalized <= 0:
        return default
    return min(normalized, maximum)


def _dify_response_debug_max_chars() -> int:
    return _runtime_debug_positive_int(
        "difyResponseDebugMaxChars",
        _DIFY_RESPONSE_DEBUG_MAX_CHARS,
        65536,
    )


def _dify_response_debug_max_events() -> int:
    return _runtime_debug_positive_int(
        "difyResponseDebugMaxEvents",
        _DIFY_RESPONSE_DEBUG_MAX_EVENTS,
        2000,
    )


def _debug_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return str(value)


def log_dify_plaintext_debug_request(
    direction: str,
    method: str,
    url: str,
    *,
    headers: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
    json_body: Any = None,
) -> None:
    if not is_dify_plaintext_debug_enabled():
        return
    logger.warning(
        "Dify plaintext debug %s request: method=%s url=%s headers=%s "
        "params=%s json_body=%s",
        direction,
        method.upper(),
        url,
        _debug_json(dict(headers or {})),
        _debug_json(dict(params or {})),
        _debug_json(json_body),
    )


def _is_dify_debug_sensitive_key(key: Any) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", str(key or "").lower())
    return any(marker in normalized for marker in _DIFY_DEBUG_SENSITIVE_KEY_MARKERS)


def _redact_dify_debug_text(value: Any) -> str:
    text = str(value or "")
    text = _DIFY_DEBUG_BEARER_PATTERN.sub("Bearer <redacted>", text)
    text = _DIFY_DEBUG_API_KEY_PATTERN.sub("<redacted-api-key>", text)
    text = _DIFY_DEBUG_JWT_PATTERN.sub("<redacted-token>", text)
    return _DIFY_DEBUG_ID_CARD_PATTERN.sub("<redacted-id-card>", text)


def _sanitize_dify_debug_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 8:
        return "<max-depth>"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _redact_dify_debug_text(value)
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in list(value.items())[:200]:
            normalized_key = str(key)
            result[normalized_key] = (
                "<redacted>"
                if _is_dify_debug_sensitive_key(normalized_key)
                else _sanitize_dify_debug_value(item, depth=depth + 1)
            )
        if len(value) > 200:
            result["<truncated-fields>"] = len(value) - 200
        return result
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        result = [
            _sanitize_dify_debug_value(item, depth=depth + 1)
            for item in items[:200]
        ]
        if len(items) > 200:
            result.append(f"<truncated-items:{len(items) - 200}>")
        return result
    return _redact_dify_debug_text(value)


def _truncate_dify_debug_text(value: str) -> str:
    max_chars = _dify_response_debug_max_chars()
    if len(value) <= max_chars:
        return value
    omitted = len(value) - max_chars
    return f"{value[:max_chars]}...<truncated:{omitted} chars>"


def _dify_debug_url_target(url: str) -> str:
    parsed = urlparse(str(url or ""))
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    return parsed.path or "<unknown>"


def log_dify_call_chain_diagnostic(
    stage: str,
    trace_session_id: str,
    payload: Any,
    *,
    event_index: int | None = None,
    force: bool = False,
) -> None:
    """Log one sanitized step of the RAGFlow-to-Dify request lifecycle."""
    try:
        if not force and not is_dify_response_debug_enabled():
            return

        if event_index is not None:
            event_limit = _dify_response_debug_max_events()
            if event_index > event_limit:
                if event_index == event_limit + 1:
                    logger.warning(
                        "Dify call chain diagnostic limit reached: "
                        "trace_session_id=%s stage=%s max_events=%s",
                        _redact_dify_debug_text(trace_session_id),
                        stage,
                        event_limit,
                    )
                return

        safe_payload = _sanitize_dify_debug_value(payload)
        rendered_payload = _truncate_dify_debug_text(_debug_json(safe_payload))
        logger.info(
            "Dify call chain diagnostic: trace_session_id=%s stage=%s "
            "event_index=%s payload=%s",
            _redact_dify_debug_text(trace_session_id) or "<missing>",
            str(stage or "<missing>"),
            event_index if event_index is not None else "-",
            rendered_payload,
        )
    except Exception:
        logger.exception(
            "Dify call chain diagnostic logging failed: "
            "trace_session_id=%s stage=%s",
            _redact_dify_debug_text(trace_session_id),
            stage,
        )


def _dify_response_debug_headers(response) -> dict[str, str]:
    headers = getattr(response, "headers", None)
    if not isinstance(headers, Mapping):
        return {}
    return {
        str(name): _redact_dify_debug_text(value)
        for name, value in headers.items()
        if str(name).lower() in _DIFY_RESPONSE_HEADER_ALLOWLIST
    }


def _dify_response_debug_payload(response) -> Any:
    try:
        return response.json()
    except Exception:
        return getattr(response, "text", "") or ""


def _dify_response_debug_target(response) -> str:
    return _dify_debug_url_target(str(getattr(response, "url", "") or ""))


def _log_dify_response_diagnostic(
    response,
    operation: str,
    *,
    payload: Any = _DEBUG_PAYLOAD_MISSING,
    force: bool = False,
) -> None:
    try:
        status_code = int(getattr(response, "status_code", 0) or 0)
        failed = status_code < 200 or status_code >= 300
        if not force and not failed and not is_dify_response_debug_enabled():
            return

        if payload is _DEBUG_PAYLOAD_MISSING:
            payload = _dify_response_debug_payload(response)
        safe_payload = _sanitize_dify_debug_value(payload)
        rendered_payload = _truncate_dify_debug_text(_debug_json(safe_payload))
        log_method = logger.warning if failed or force else logger.info
        log_method(
            "Dify response diagnostic: operation=%s status=%s target=%s headers=%s payload=%s",
            operation,
            status_code,
            _dify_response_debug_target(response),
            _debug_json(_dify_response_debug_headers(response)),
            rendered_payload,
        )
    except Exception:
        logger.exception(
            "Dify response diagnostic logging failed: operation=%s",
            operation,
        )


def _log_dify_sse_diagnostic(
    operation: str,
    mode: str,
    event: Mapping[str, Any],
    *,
    trace_session_id: str = "",
    event_index: int | None = None,
    force: bool = False,
) -> None:
    try:
        if not force and not is_dify_response_debug_enabled():
            return
        safe_event = _sanitize_dify_debug_value(event)
        rendered_event = _truncate_dify_debug_text(_debug_json(safe_event))
        log_method = logger.warning if force else logger.info
        log_method(
            "Dify SSE response diagnostic: trace_session_id=%s operation=%s "
            "mode=%s event=%s payload=%s",
            _redact_dify_debug_text(trace_session_id) or "<missing>",
            operation,
            mode,
            str(event.get("event") or "<missing>"),
            rendered_event,
        )
        log_dify_call_chain_diagnostic(
            "agent_raw_response",
            trace_session_id,
            {
                "operation": operation,
                "mode": mode,
                "event": event,
            },
            event_index=event_index,
            force=force,
        )
    except Exception:
        logger.exception(
            "Dify SSE response diagnostic logging failed: operation=%s mode=%s",
            operation,
            mode,
        )


def _log_dify_outbound_request(
    method: str,
    url: str,
    *,
    headers: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
    json_body: Any = None,
) -> None:
    log_dify_plaintext_debug_request(
        "outbound",
        method,
        url,
        headers=headers,
        params=params,
        json_body=json_body,
    )
    parsed = urlparse(url)
    header_names = sorted(
        name
        for name in (headers or {})
        if name.lower() not in {"authorization", "x-ruoyi-authorization"}
    )
    body_fields = sorted(json_body) if isinstance(json_body, Mapping) else []
    logger.info(
        "Dify outbound request: method=%s target=%s path=%s header_names=%s "
        "has_app_authorization=%s has_ruoyi_authorization=%s param_names=%s body_fields=%s",
        method.upper(),
        parsed.netloc or parsed.hostname or "",
        parsed.path,
        header_names,
        bool((headers or {}).get("Authorization")),
        bool((headers or {}).get("X-RuoYi-Authorization")),
        sorted(params or {}),
        body_fields,
    )


def _decode_response(response) -> Mapping[str, Any]:
    if response.status_code < 200 or response.status_code >= 300:
        _log_dify_response_diagnostic(response, "visible_apps")
        upstream_error = _upstream_error_payload(response)
        public_status = _public_service_error_status(response.status_code)
        error_code = {
            401: "DIFY_VISIBLE_APPS_HTTP_ERROR",
            403: "RUOYI_USER_FORBIDDEN",
            502: "DIFY_RUOYI_BAD_GATEWAY",
            503: "DIFY_RUOYI_UNAVAILABLE",
        }.get(response.status_code, "DIFY_VISIBLE_APPS_HTTP_ERROR")
        raise DifyVisibleAppsError(
            f"Dify visible apps request failed with HTTP {response.status_code}",
            http_status=public_status,
            error_code=error_code,
            retryable=bool(upstream_error.get("retryable"))
            or response.status_code in {429, 502, 503, 504},
            upstream_status=response.status_code,
            upstream_code=upstream_error.get("code"),
            request_id=str(upstream_error.get("request_id") or "") or None,
        )

    try:
        payload = response.json()
    except Exception as exc:
        _log_dify_response_diagnostic(response, "visible_apps", force=True)
        raise DifyVisibleAppsError(
            "Dify visible apps response is not valid JSON",
            http_status=502,
            error_code="DIFY_VISIBLE_APPS_BAD_RESPONSE",
            retryable=True,
        ) from exc

    if not isinstance(payload, Mapping):
        _log_dify_response_diagnostic(
            response,
            "visible_apps",
            payload=payload,
            force=True,
        )
        raise DifyVisibleAppsError(
            "Dify visible apps response must be a JSON object",
            http_status=502,
            error_code="DIFY_VISIBLE_APPS_BAD_RESPONSE",
            retryable=True,
        )
    _log_dify_response_diagnostic(response, "visible_apps", payload=payload)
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
        "reference_type": str(app.get("reference_type") or "") or None,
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
    try:
        visible_apps = _visible_apps_data(
            ruoyi_token,
            console_api_url,
            session=session,
        )
    except DifyVisibleAppsError as exc:
        if exc.upstream_status not in {401, 403}:
            raise
        logger.warning(
            "Dify visible apps unavailable for authenticated user: "
            "upstream_status=%s upstream_code=%s request_id=%s",
            exc.upstream_status,
            exc.upstream_code or "",
            exc.request_id or "",
        )
        return []

    apps = [
        _sanitize_app(item)
        for item in visible_apps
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


def _http_origin(url: str) -> str:
    parsed = urlparse(str(url or "").strip())
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        return ""
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return ""
    hostname = parsed.hostname.lower()
    if ":" in hostname:
        hostname = f"[{hostname}]"
    return f"{parsed.scheme}://{hostname}:{port}"


def _trusted_dify_origins(console_api_url: str = "") -> set[str]:
    configured_urls = [
        console_api_url.strip(),
        _configured_console_api_url(),
        os.getenv("DIFY_VISIBLE_APPS_URL", "").strip(),
    ]
    configured_urls.extend(_runtime_service_api_allowed_origins())
    configured_urls.extend(
        value.strip()
        for value in os.getenv("DIFY_SERVICE_API_ALLOWED_ORIGINS", "").split(",")
        if value.strip()
    )
    return {origin for value in configured_urls if (origin := _http_origin(value))}


def _validate_service_api_url(service_api_url: str, console_api_url: str = "") -> None:
    parsed = urlparse(str(service_api_url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise DifyVisibleAppsError(
            "Dify app service API URL is invalid",
            http_status=502,
            error_code="DIFY_APP_SERVICE_URL_INVALID",
            retryable=False,
        )
    service_origin = _http_origin(service_api_url)
    if not service_origin:
        raise DifyVisibleAppsError(
            "Dify app service API URL is invalid",
            http_status=502,
            error_code="DIFY_APP_SERVICE_URL_INVALID",
            retryable=False,
        )
    trusted_origins = _trusted_dify_origins(console_api_url)
    if service_origin not in trusted_origins:
        logger.warning(
            "Rejected Dify service API origin: origin=%s allowed_origins=%s",
            service_origin,
            sorted(trusted_origins),
        )
        raise DifyVisibleAppsError(
            "Dify app service API URL is not in the server allowlist",
            http_status=502,
            error_code="DIFY_APP_SERVICE_URL_NOT_ALLOWED",
            retryable=False,
        )


def _service_api_key(app: Mapping[str, Any]) -> str:
    api_keys = app.get("api_keys")
    if not isinstance(api_keys, list):
        api_keys = []
    return next(
        (key.strip() for key in api_keys if isinstance(key, str) and key.strip()),
        "",
    )


def _public_service_error_status(upstream_status: int) -> int:
    if upstream_status == 401:
        return 502
    if upstream_status in {400, 403, 404, 409, 429, 502, 503, 504}:
        return upstream_status
    return 502


def _upstream_error_payload(response) -> dict[str, Any]:
    try:
        payload = response.json()
    except Exception:
        return {}
    if not isinstance(payload, Mapping):
        return {}

    error_code = payload.get("code")
    if isinstance(error_code, str):
        error_code = "".join(
            character
            for character in error_code.strip()
            if character.isascii()
            and (character.isalnum() or character in {"_", "-"})
        )[:80]
    elif not isinstance(error_code, int):
        error_code = ""
    request_id = payload.get("request_id")
    return {
        "code": error_code,
        "request_id": str(request_id or "")[:200],
        "retryable": bool(payload.get("retryable")),
    }


def _service_headers(
    api_key: str,
    ruoyi_token: str = "",
    *,
    trace_session_id: str = "",
    accept: str = "application/json",
) -> dict[str, str]:
    headers = {
        "Accept": accept,
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    token = strip_bearer_prefix(ruoyi_token)
    if token:
        headers["X-RuoYi-Authorization"] = f"Bearer {token}"
    if trace_session_id:
        headers["X-Trace-Session-Id"] = str(trace_session_id)[:200]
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

    _validate_service_api_url(str(app.get("service_api_url") or ""), console_api_url)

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
        _log_dify_response_diagnostic(response, operation)
        upstream_error = _upstream_error_payload(response)
        upstream_error_code = upstream_error.get("code")
        upstream_error_suffix = (
            f" (Dify error: {upstream_error_code})"
            if upstream_error_code
            else ""
        )
        public_status = _public_service_error_status(response.status_code)
        raise DifyVisibleAppsError(
            f"Dify app {operation} request failed with HTTP {response.status_code}{upstream_error_suffix}",
            http_status=public_status,
            error_code=f"DIFY_APP_{operation.upper()}_HTTP_ERROR",
            retryable=bool(upstream_error.get("retryable"))
            or response.status_code in {429, 502, 503, 504},
            upstream_status=response.status_code,
            upstream_code=upstream_error_code,
            request_id=str(upstream_error.get("request_id") or "") or None,
        )

    try:
        payload = response.json()
    except Exception as exc:
        _log_dify_response_diagnostic(response, operation, force=True)
        raise DifyVisibleAppsError(
            f"Dify app {operation} response is not valid JSON",
            http_status=502,
            error_code=f"DIFY_APP_{operation.upper()}_BAD_RESPONSE",
            retryable=True,
        ) from exc
    if not isinstance(payload, Mapping):
        _log_dify_response_diagnostic(
            response,
            operation,
            payload=payload,
            force=True,
        )
        raise DifyVisibleAppsError(
            f"Dify app {operation} response is invalid",
            http_status=502,
            error_code=f"DIFY_APP_{operation.upper()}_BAD_RESPONSE",
            retryable=True,
        )
    _log_dify_response_diagnostic(response, operation, payload=payload)
    return payload


def _iter_sse_payloads(response) -> Iterator[Mapping[str, Any]]:
    data_lines: list[str] = []
    for raw_line in response.iter_lines():
        line = (
            raw_line.decode("utf-8", errors="replace")
            if isinstance(raw_line, bytes)
            else str(raw_line or "")
        ).rstrip("\r\n")
        if not line:
            if data_lines:
                raw_data = "\n".join(data_lines).strip()
                data_lines = []
                if raw_data and raw_data != "[DONE]":
                    try:
                        payload = json.loads(raw_data)
                    except json.JSONDecodeError:
                        logger.warning("Ignoring invalid Dify SSE payload")
                    else:
                        if isinstance(payload, Mapping):
                            yield payload
            continue
        if line.startswith(":") or line.lower().startswith("event: ping"):
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())

    if data_lines:
        raw_data = "\n".join(data_lines).strip()
        if raw_data and raw_data != "[DONE]":
            try:
                payload = json.loads(raw_data)
            except json.JSONDecodeError:
                logger.warning("Ignoring invalid Dify SSE payload")
            else:
                if isinstance(payload, Mapping):
                    yield payload


class _ThinkStreamFilter:
    def __init__(self):
        self._pending = ""
        self._inside_think = False

    def feed(self, value: str, *, final: bool = False) -> str:
        text = self._pending + str(value or "")
        self._pending = ""
        output: list[str] = []
        while text:
            lowered = text.lower()
            if self._inside_think:
                close_index = lowered.find("</think>")
                if close_index < 0:
                    if not final:
                        self._pending = text[-7:]
                    return "".join(output)
                text = text[close_index + len("</think>") :]
                self._inside_think = False
                continue

            open_index = lowered.find("<think")
            if open_index < 0:
                if final:
                    output.append(text)
                else:
                    keep = min(6, len(text))
                    output.append(text[:-keep] if keep else text)
                    self._pending = text[-keep:] if keep else ""
                return "".join(output)

            output.append(text[:open_index])
            close_bracket = text.find(">", open_index)
            if close_bracket < 0:
                self._pending = text[open_index:]
                return "".join(output)
            text = text[close_bracket + 1 :]
            self._inside_think = True
        return "".join(output)


def _safe_stream_error(event: Mapping[str, Any], operation: str) -> DifyVisibleAppsError:
    upstream_status = event.get("status")
    try:
        upstream_status = int(upstream_status)
    except (TypeError, ValueError):
        upstream_status = 502
    public_status = _public_service_error_status(upstream_status)
    upstream_code = str(event.get("code") or "")[:80]
    suffix = f" (Dify error: {upstream_code})" if upstream_code else ""
    return DifyVisibleAppsError(
        f"Dify app {operation} stream failed{suffix}",
        http_status=public_status,
        error_code=f"DIFY_APP_{operation.upper()}_STREAM_ERROR",
        retryable=bool(event.get("retryable"))
        or upstream_status in {429, 502, 503, 504},
        upstream_status=upstream_status,
        upstream_code=event.get("upstream_code") or upstream_code,
        request_id=str(event.get("request_id") or "") or None,
    )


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


def _sanitize_parameter_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 5:
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        return [
            _sanitize_parameter_value(item, depth=depth + 1)
            for item in value[:100]
        ]
    if isinstance(value, Mapping):
        result = {}
        for key, item in list(value.items())[:100]:
            normalized_key = str(key)
            if any(
                marker in normalized_key.lower()
                for marker in ("token", "secret", "password", "api_key", "apikey")
            ):
                continue
            result[normalized_key] = _sanitize_parameter_value(
                item, depth=depth + 1
            )
        return result
    return str(value)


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
        "file_upload": _sanitize_parameter_value(parameters.get("file_upload")),
        "system_parameters": _sanitize_parameter_value(
            parameters.get("system_parameters")
        ),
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


def _jump_output_url(result: Mapping[str, Any]) -> str:
    data = result.get("data")
    if not isinstance(data, Mapping):
        raise DifyVisibleAppsError(
            "Dify jump workflow response is invalid",
            http_status=502,
            error_code="DIFY_JUMP_WORKFLOW_BAD_RESPONSE",
            retryable=True,
        )

    if str(data.get("status") or "").lower() != "succeeded":
        raise DifyVisibleAppsError(
            "Dify jump workflow did not complete successfully",
            http_status=502,
            error_code="DIFY_JUMP_WORKFLOW_FAILED",
            retryable=False,
        )

    outputs = data.get("outputs")
    if not isinstance(outputs, Mapping):
        raise DifyVisibleAppsError(
            "Dify jump workflow outputs are invalid",
            http_status=502,
            error_code="DIFY_JUMP_WORKFLOW_BAD_RESPONSE",
            retryable=True,
        )

    url = outputs.get("url")
    if not isinstance(url, str) or not url.strip():
        raise DifyVisibleAppsError(
            "Dify jump workflow did not return a URL",
            http_status=502,
            error_code="DIFY_JUMP_URL_MISSING",
            retryable=False,
        )

    normalized_url = url.strip()
    parsed = urlparse(normalized_url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username
        or parsed.password
    ):
        raise DifyVisibleAppsError(
            "Dify jump workflow returned an invalid URL",
            http_status=502,
            error_code="DIFY_JUMP_URL_INVALID",
            retryable=False,
        )
    return normalized_url


def run_jump_app(
    app_id: str,
    user: str,
    *,
    trusted_inputs: Mapping[str, Any] | None = None,
    ruoyi_token: str,
    console_api_url: str = "",
    trace_session_id: str = "",
    session=None,
) -> str:
    """Run a Dify web-jump workflow and return its validated target URL."""
    app, api_key, configuration = _load_app_configuration(
        app_id,
        ruoyi_token,
        console_api_url,
        session=session,
    )
    if str(app.get("reference_type") or "").strip().lower() != "jump":
        raise DifyVisibleAppsError(
            "Dify app is not a web-jump application",
            http_status=409,
            error_code="DIFY_APP_REFERENCE_UNSUPPORTED",
            retryable=False,
        )
    if configuration["mode"] != "workflow":
        raise DifyVisibleAppsError(
            "Dify web-jump application must be a workflow",
            http_status=409,
            error_code="DIFY_JUMP_APP_MODE_INVALID",
            retryable=False,
        )

    inputs = _apply_trusted_inputs(
        {},
        trusted_inputs,
        configuration["input_forms"],
    )
    _validate_required_inputs(inputs, configuration["input_forms"])
    headers = _service_headers(
        api_key,
        ruoyi_token,
        trace_session_id=trace_session_id,
    )
    url = _service_endpoint_url(
        str(app.get("service_api_url") or ""),
        "workflows/run",
    )
    body = {
        "inputs": inputs,
        "response_mode": "blocking",
        "user": str(user or "ragflow-user"),
    }
    _log_dify_outbound_request("POST", url, headers=headers, json_body=body)

    client = session or requests
    timeout = float(os.getenv("DIFY_APP_CHAT_TIMEOUT", "120"))
    response = client.post(url, headers=headers, json=body, timeout=timeout)
    try:
        result = _decode_service_response(response, "jump")
        return _jump_output_url(result)
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            close()


def _workflow_answer(result: Mapping[str, Any]) -> str:
    data = result.get("data")
    if not isinstance(data, Mapping):
        raise DifyVisibleAppsError(
            "Dify workflow response is invalid",
            http_status=502,
            error_code="DIFY_APP_WORKFLOW_BAD_RESPONSE",
            retryable=True,
        )
    status = str(data.get("status") or "").lower()
    if status == "paused":
        return "流程等待人工处理"
    if status != "succeeded":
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


def _normalize_dify_files(value: Any) -> list[dict[str, str]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise DifyVisibleAppsError(
            "Dify app files must be an array",
            http_status=400,
            error_code="DIFY_APP_FILES_INVALID",
            retryable=False,
        )
    normalized: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise DifyVisibleAppsError(
                "Dify app file item is invalid",
                http_status=400,
                error_code="DIFY_APP_FILES_INVALID",
                retryable=False,
            )
        file_type = str(item.get("type") or "document").strip().lower()
        transfer_method = str(item.get("transfer_method") or "").strip().lower()
        if file_type not in {"document", "image", "audio", "video", "custom"}:
            raise DifyVisibleAppsError(
                "Dify app file type is invalid",
                http_status=400,
                error_code="DIFY_APP_FILES_INVALID",
                retryable=False,
            )
        if transfer_method == "local_file":
            upload_file_id = str(item.get("upload_file_id") or "").strip()
            if not upload_file_id:
                raise DifyVisibleAppsError(
                    "Dify uploaded file ID is required",
                    http_status=400,
                    error_code="DIFY_APP_FILES_INVALID",
                    retryable=False,
                )
            normalized.append(
                {
                    "type": file_type,
                    "transfer_method": transfer_method,
                    "upload_file_id": upload_file_id,
                }
            )
        elif transfer_method == "remote_url":
            remote_url = str(item.get("url") or "").strip()
            parsed_url = urlparse(remote_url)
            if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
                raise DifyVisibleAppsError(
                    "Dify remote file URL is invalid",
                    http_status=400,
                    error_code="DIFY_APP_FILES_INVALID",
                    retryable=False,
                )
            normalized.append(
                {
                    "type": file_type,
                    "transfer_method": transfer_method,
                    "url": remote_url,
                }
            )
        else:
            raise DifyVisibleAppsError(
                "Dify app file transfer method is invalid",
                http_status=400,
                error_code="DIFY_APP_FILES_INVALID",
                retryable=False,
            )
    return normalized


def _map_query_to_workflow_input(
    inputs: dict[str, Any],
    query: str,
    input_forms: list[Mapping[str, Any]],
) -> dict[str, Any]:
    if not query:
        return inputs
    declared = {
        str(form.get("variable") or "").strip(): form
        for form in input_forms
        if str(form.get("variable") or "").strip()
    }
    for candidate in ("query", "question", "text", "input", "prompt"):
        if candidate in declared and _is_empty_input(inputs.get(candidate)):
            return {**inputs, candidate: query}
    empty_text_forms = [
        variable
        for variable, form in declared.items()
        if str(form.get("type") or "").lower()
        in {"text-input", "paragraph", "textarea"}
        and _is_empty_input(inputs.get(variable))
    ]
    if len(empty_text_forms) == 1:
        return {**inputs, empty_text_forms[0]: query}
    if not declared:
        return {**inputs, "query": query}
    if any(not _is_empty_input(value) for value in inputs.values()):
        return inputs
    raise DifyVisibleAppsError(
        "Workflow message cannot be mapped to a declared input",
        http_status=400,
        error_code="DIFY_WORKFLOW_QUERY_INPUT_UNMAPPED",
        retryable=False,
    )


def _prepare_app_request(
    app_id: str,
    query: str,
    user: str,
    conversation_id: str = "",
    inputs: Mapping[str, Any] | None = None,
    files: Any = None,
    *,
    trusted_inputs: Mapping[str, Any] | None = None,
    ruoyi_token: str,
    console_api_url: str = "",
    trace_session_id: str = "",
    session=None,
) -> tuple[str, str, str, dict[str, str], dict[str, Any]]:
    app, api_key, configuration = _load_app_configuration(
        app_id,
        ruoyi_token,
        console_api_url,
        session=session,
    )
    mode = configuration["mode"]
    normalized_query = str(query or "").strip()
    normalized_inputs = _apply_trusted_inputs(
        _normalize_inputs(inputs),
        trusted_inputs,
        configuration["input_forms"],
    )
    if mode == "workflow":
        normalized_inputs = _map_query_to_workflow_input(
            normalized_inputs,
            normalized_query,
            configuration["input_forms"],
        )
    _validate_required_inputs(normalized_inputs, configuration["input_forms"])

    if mode in {"chat", "advanced-chat", "agent-chat", "agent"} and not normalized_query:
        raise DifyVisibleAppsError(
            "Message query is required",
            http_status=400,
            error_code="DIFY_MESSAGE_QUERY_REQUIRED",
            retryable=False,
        )

    body: dict[str, Any] = {
        "inputs": normalized_inputs,
        "response_mode": "streaming",
        "user": str(user or "ragflow-user"),
    }
    normalized_files = _normalize_dify_files(files)
    if normalized_files:
        body["files"] = normalized_files

    if mode in {"chat", "advanced-chat", "agent-chat", "agent"}:
        endpoint = "chat-messages"
        operation = "chat"
        body["query"] = normalized_query
        if conversation_id.strip():
            body["conversation_id"] = conversation_id.strip()
    elif mode == "completion":
        endpoint = "completion-messages"
        operation = "completion"
        if normalized_query:
            body["query"] = normalized_query
    else:
        endpoint = "workflows/run"
        operation = "workflow"

    headers = _service_headers(
        api_key,
        ruoyi_token,
        trace_session_id=trace_session_id,
        accept="text/event-stream",
    )
    url = _service_endpoint_url(str(app.get("service_api_url") or ""), endpoint)
    log_dify_call_chain_diagnostic(
        "agent_outbound_request",
        trace_session_id,
        {
            "app_id": app_id,
            "mode": mode,
            "operation": operation,
            "method": "POST",
            "target": _dify_debug_url_target(url),
            "header_names": sorted(headers),
            "body": body,
        },
    )
    _log_dify_outbound_request("POST", url, headers=headers, json_body=body)
    return mode, operation, url, headers, body


def _stream_metadata(event: Mapping[str, Any], current: dict[str, Any]) -> None:
    data = event.get("data") if isinstance(event.get("data"), Mapping) else {}
    values = {
        "task_id": event.get("task_id"),
        "conversation_id": event.get("conversation_id"),
        "message_id": event.get("message_id") or event.get("id"),
        "workflow_run_id": event.get("workflow_run_id")
        or data.get("workflow_run_id")
        or data.get("id"),
        "request_id": event.get("request_id"),
    }
    for key, value in values.items():
        if value:
            current[key] = str(value)


def _safe_progress_node_name(event: Mapping[str, Any]) -> str:
    data = event.get("data") if isinstance(event.get("data"), Mapping) else {}
    value = (
        data.get("title")
        or data.get("node_name")
        or event.get("node_name")
        or ""
    )
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:80]


def _stream_progress(
    event_name: str,
    event: Mapping[str, Any],
) -> dict[str, str] | None:
    if event_name in {"message_start", "workflow_started"}:
        return {
            "stage": "accepted",
            "message": "Agent 已接收请求",
            "upstream_event": event_name,
        }

    if event_name == "agent_thought":
        return {
            "stage": "running",
            "message": "Agent 正在分析并调用工具",
            "upstream_event": event_name,
        }

    if event_name not in {"node_started", "node_finished"}:
        return None

    node_name = _safe_progress_node_name(event)
    if event_name == "node_started":
        message = f"正在执行：{node_name}" if node_name else "Agent 正在执行任务节点"
    else:
        message = f"已完成：{node_name}" if node_name else "Agent 已完成一个任务节点"

    progress = {
        "stage": "running",
        "message": message,
        "upstream_event": event_name,
    }
    if node_name:
        progress["node_name"] = node_name
    return progress


def _workflow_stream_answer(event: Mapping[str, Any]) -> tuple[str, str]:
    data = event.get("data")
    if not isinstance(data, Mapping):
        raise DifyVisibleAppsError(
            "Dify workflow stream response is invalid",
            http_status=502,
            error_code="DIFY_APP_WORKFLOW_BAD_RESPONSE",
            retryable=True,
        )
    status = str(data.get("status") or event.get("status") or "").lower()
    if status == "paused":
        return "流程等待人工处理", status
    if status != "succeeded":
        raise DifyVisibleAppsError(
            "Dify workflow did not complete successfully",
            http_status=502,
            error_code="DIFY_APP_WORKFLOW_FAILED",
            retryable=False,
            upstream_code=str(data.get("error") or "")[:80] or None,
            request_id=str(event.get("request_id") or "") or None,
        )
    return _workflow_answer({"data": data}), status


def _iter_app_stream_events(
    response,
    *,
    mode: str,
    operation: str,
    trace_session_id: str = "",
) -> Iterator[dict[str, Any]]:
    metadata: dict[str, Any] = {}
    think_filter = _ThinkStreamFilter()
    emitted_answer = False
    emitted_final = False
    observed_events: list[str] = []
    observed_key_sets: set[tuple[str, ...]] = set()
    last_progress_signature: tuple[str, str, str] | None = None
    response_debug_event_count = 0
    response_debug_limit_reported = False
    response_debug_event_limit = _dify_response_debug_max_events()
    try:
        for event in _iter_sse_payloads(response):
            _stream_metadata(event, metadata)
            event_name = str(event.get("event") or "").strip().lower()
            if event_name == "error":
                _log_dify_sse_diagnostic(
                    operation,
                    mode,
                    event,
                    trace_session_id=trace_session_id,
                    event_index=response_debug_event_count + 1,
                    force=True,
                )
            elif is_dify_response_debug_enabled():
                if response_debug_event_count < response_debug_event_limit:
                    _log_dify_sse_diagnostic(
                        operation,
                        mode,
                        event,
                        trace_session_id=trace_session_id,
                        event_index=response_debug_event_count + 1,
                    )
                    response_debug_event_count += 1
                elif not response_debug_limit_reported:
                    response_debug_limit_reported = True
                    logger.warning(
                        "Dify SSE response diagnostic limit reached: operation=%s mode=%s max_events=%s",
                        operation,
                        mode,
                        response_debug_event_limit,
                    )
            observed_events.append(event_name or "<missing>")
            observed_key_sets.add(tuple(sorted(str(key) for key in event.keys())))
            if event_name == "error":
                raise _safe_stream_error(event, operation)

            progress = _stream_progress(event_name, event)
            if progress:
                progress_signature = (
                    progress["stage"],
                    progress["message"],
                    progress["upstream_event"],
                )
                if progress_signature != last_progress_signature:
                    last_progress_signature = progress_signature
                    yield {
                        **metadata,
                        "answer": "",
                        "agent_progress": progress,
                        "final": False,
                    }

            if event_name == "agent_thought":
                continue
            if event_name in {"message", "agent_message"}:
                answer = event.get("answer")
                if isinstance(answer, str):
                    visible_answer = think_filter.feed(answer)
                    if visible_answer:
                        emitted_answer = True
                        yield {**metadata, "answer": visible_answer, "final": False}
                continue
            if event_name in {"workflow_paused", "human_input_required"}:
                tail = think_filter.feed("", final=True)
                if tail:
                    emitted_answer = True
                    yield {**metadata, "answer": tail, "final": False}
                emitted_final = True
                yield {
                    **metadata,
                    "answer": "流程等待人工处理",
                    "status": "paused",
                    "final": True,
                }
                break
            if event_name == "workflow_finished" and mode == "workflow":
                answer, status = _workflow_stream_answer(event)
                emitted_answer = bool(answer)
                emitted_final = True
                yield {
                    **metadata,
                    "answer": answer,
                    "status": status,
                    "final": True,
                }
                break
            if event_name == "message_end":
                tail = think_filter.feed("", final=True)
                if tail:
                    emitted_answer = True
                    yield {**metadata, "answer": tail, "final": False}
                emitted_final = True
                yield {**metadata, "answer": "", "final": True}
                break

        if not emitted_final:
            tail = think_filter.feed("", final=True)
            if tail:
                emitted_answer = True
                yield {**metadata, "answer": tail, "final": False}
            if emitted_answer:
                yield {**metadata, "answer": "", "final": True}
            else:
                logger.warning(
                    "Dify stream contained no result: mode=%s operation=%s events=%s key_sets=%s",
                    mode,
                    operation,
                    observed_events,
                    sorted(observed_key_sets),
                )
                raise DifyVisibleAppsError(
                    f"Dify app {operation} stream did not contain a result",
                    http_status=502,
                    error_code=f"DIFY_APP_{operation.upper()}_BAD_RESPONSE",
                    retryable=True,
                )
    except DifyVisibleAppsError:
        raise
    except Exception as exc:
        raise DifyVisibleAppsError(
            f"Dify app {operation} stream could not be read",
            http_status=502,
            error_code=f"DIFY_APP_{operation.upper()}_BAD_RESPONSE",
            retryable=True,
        ) from exc
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            close()


def open_app_chat_stream(
    app_id: str,
    query: str,
    user: str,
    conversation_id: str = "",
    inputs: Mapping[str, Any] | None = None,
    files: Any = None,
    *,
    trusted_inputs: Mapping[str, Any] | None = None,
    ruoyi_token: str,
    console_api_url: str = "",
    trace_session_id: str = "",
    session=None,
) -> DifyAppMessageStream:
    mode, operation, url, headers, body = _prepare_app_request(
        app_id,
        query,
        user,
        conversation_id,
        inputs,
        files,
        trusted_inputs=trusted_inputs,
        ruoyi_token=ruoyi_token,
        console_api_url=console_api_url,
        trace_session_id=trace_session_id,
        session=session,
    )
    client = session or requests
    timeout = float(os.getenv("DIFY_APP_CHAT_TIMEOUT", "120"))
    response = client.post(
        url,
        headers=headers,
        json=body,
        timeout=timeout,
        stream=True,
    )
    if response.status_code < 200 or response.status_code >= 300:
        try:
            _decode_service_response(response, operation)
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()
    return DifyAppMessageStream(
        mode=mode,
        events=_iter_app_stream_events(
            response,
            mode=mode,
            operation=operation,
            trace_session_id=trace_session_id,
        ),
        close=getattr(response, "close", lambda: None),
    )


def _append_stream_answer(current: str, value: str) -> str:
    if current and value.startswith(current):
        return value
    return current + value


def send_app_chat_message(
    app_id: str,
    query: str,
    user: str,
    conversation_id: str = "",
    inputs: Mapping[str, Any] | None = None,
    files: Any = None,
    *,
    trusted_inputs: Mapping[str, Any] | None = None,
    ruoyi_token: str,
    console_api_url: str = "",
    trace_session_id: str = "",
    session=None,
) -> dict[str, Any]:
    stream = open_app_chat_stream(
        app_id,
        query,
        user,
        conversation_id,
        inputs,
        files,
        trusted_inputs=trusted_inputs,
        ruoyi_token=ruoyi_token,
        console_api_url=console_api_url,
        trace_session_id=trace_session_id,
        session=session,
    )
    result: dict[str, Any] = {
        "answer": "",
        "conversation_id": "",
        "mode": stream.mode,
    }
    for event in stream.events:
        answer = event.get("answer")
        if isinstance(answer, str) and answer:
            result["answer"] = _append_stream_answer(result["answer"], answer)
        for key in (
            "conversation_id",
            "task_id",
            "message_id",
            "workflow_run_id",
            "request_id",
            "status",
        ):
            if event.get(key):
                result[key] = event[key]
    if not result["answer"]:
        raise DifyVisibleAppsError(
            "Dify app response did not contain an answer",
            http_status=502,
            error_code="DIFY_APP_BAD_RESPONSE",
            retryable=True,
        )
    return result


def _dify_file_type(filename: str, content_type: str) -> str:
    normalized_content_type = str(content_type or "").lower()
    if normalized_content_type.startswith("image/"):
        return "image"
    if normalized_content_type.startswith("audio/"):
        return "audio"
    if normalized_content_type.startswith("video/"):
        return "video"
    extension = Path(str(filename or "")).suffix.lower()
    if extension in {
        ".txt", ".md", ".pdf", ".doc", ".docx", ".xls", ".xlsx",
        ".ppt", ".pptx", ".csv", ".html", ".xml", ".json",
    }:
        return "document"
    return "custom"


def upload_app_file(
    app_id: str,
    user: str,
    filename: str,
    content: bytes,
    content_type: str,
    *,
    ruoyi_token: str,
    console_api_url: str = "",
    trace_session_id: str = "",
    session=None,
) -> dict[str, Any]:
    app, api_key = _resolve_service_app(
        app_id, ruoyi_token, console_api_url, session=session
    )
    url = _service_endpoint_url(str(app.get("service_api_url") or ""), "files/upload")
    headers = _service_headers(
        api_key,
        ruoyi_token,
        trace_session_id=trace_session_id,
    )
    headers.pop("Content-Type", None)
    _log_dify_outbound_request("POST", url, headers=headers)
    client = session or requests
    response = client.post(
        url,
        headers=headers,
        data={"user": str(user or "ragflow-user")},
        files={"file": (filename, content, content_type or "application/octet-stream")},
        timeout=float(os.getenv("DIFY_APP_FILE_UPLOAD_TIMEOUT", "120")),
    )
    result = _decode_service_response(response, "file_upload")
    file_id = str(result.get("id") or "").strip()
    if not file_id:
        raise DifyVisibleAppsError(
            "Dify file upload response is invalid",
            http_status=502,
            error_code="DIFY_APP_FILE_UPLOAD_BAD_RESPONSE",
            retryable=True,
        )
    return {
        "id": file_id,
        "name": str(result.get("name") or filename),
        "size": result.get("size") if isinstance(result.get("size"), int) else len(content),
        "mime_type": str(result.get("mime_type") or content_type or ""),
        "dify_type": _dify_file_type(filename, content_type),
    }


def stop_app_task(
    app_id: str,
    task_id: str,
    user: str,
    *,
    ruoyi_token: str,
    console_api_url: str = "",
    trace_session_id: str = "",
    session=None,
) -> dict[str, Any]:
    app, api_key = _resolve_service_app(
        app_id, ruoyi_token, console_api_url, session=session
    )
    mode = _normalize_app_mode(app.get("app_type"))
    if mode == "completion":
        endpoint = f"completion-messages/{task_id}/stop"
    elif mode == "workflow":
        endpoint = f"workflows/tasks/{task_id}/stop"
    else:
        endpoint = f"chat-messages/{task_id}/stop"
    url = _service_endpoint_url(str(app.get("service_api_url") or ""), endpoint)
    headers = _service_headers(
        api_key,
        ruoyi_token,
        trace_session_id=trace_session_id,
    )
    body = {"user": str(user or "ragflow-user")}
    _log_dify_outbound_request("POST", url, headers=headers, json_body=body)
    response = (session or requests).post(
        url,
        headers=headers,
        json=body,
        timeout=float(os.getenv("DIFY_APP_STOP_TIMEOUT", "15")),
    )
    return dict(_decode_service_response(response, "stop"))
