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

import hashlib
import json
import logging
import time

from quart import Response, g, request

from api.apps import current_user, login_required
from api.apps.services.dify_app_service import (
    DifyVisibleAppsError,
    get_app_parameters,
    list_visible_apps,
    send_app_chat_message,
)
from api.apps.services.ruoyi_auth_service import strip_bearer_prefix
from api.db.services.conversation_service import ConversationService
from api.db.services.dialog_service import DialogService
from api.utils.api_utils import (
    get_integration_error_result,
    get_json_result,
    get_request_json,
)
from common.constants import StatusEnum
from common.misc_utils import thread_pool_exec


_SERVER_MANAGED_DIFY_INPUTS = (
    "dept_id",
    "id_card",
    "department_id",
    "idcard",
)


logger = logging.getLogger(__name__)


def _token_log_metadata(token: str) -> tuple[bool, int, str]:
    normalized = strip_bearer_prefix(token)
    if not normalized:
        return False, 0, ""
    return (
        True,
        len(normalized),
        hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12],
    )


def _current_ruoyi_token() -> str:
    x_ruoyi_authorization = request.headers.get(
        "X-RuoYi-Authorization", ""
    ) or request.headers.get("X-Ruoyi-Authorization", "")
    authorization = request.headers.get("Authorization", "")
    context_token = str(getattr(g, "ruoyi_token", "") or "")
    selected_source = "X-RuoYi-Authorization" if x_ruoyi_authorization else "g.ruoyi_token"
    selected_token = strip_bearer_prefix(x_ruoyi_authorization or context_token)

    x_present, x_length, x_digest = _token_log_metadata(x_ruoyi_authorization)
    auth_present, auth_length, auth_digest = _token_log_metadata(authorization)
    context_present, context_length, context_digest = _token_log_metadata(context_token)
    selected_present, selected_length, selected_digest = _token_log_metadata(selected_token)
    logger.info(
        "Dify RuoYi token audit: method=%s path=%s source=%s "
        "x_present=%s x_length=%d x_sha256_prefix=%s "
        "authorization_present=%s authorization_length=%d authorization_sha256_prefix=%s "
        "context_present=%s context_length=%d context_sha256_prefix=%s "
        "selected_present=%s selected_length=%d selected_sha256_prefix=%s "
        "x_matches_authorization=%s authorization_matches_context=%s",
        request.method,
        request.path,
        selected_source,
        x_present,
        x_length,
        x_digest,
        auth_present,
        auth_length,
        auth_digest,
        context_present,
        context_length,
        context_digest,
        selected_present,
        selected_length,
        selected_digest,
        (not x_present or not auth_present or x_digest == auth_digest),
        (not auth_present or not context_present or auth_digest == context_digest),
    )
    return selected_token


def _current_dify_console_api_url() -> str:
    return request.headers.get("X-Dify-Console-Api-Url", "")


def _current_agent_context_inputs() -> dict[str, str]:
    department_id = str(getattr(current_user, "org_code", "") or "").strip()
    idcard = str(getattr(current_user, "id_card", "") or "").strip()
    return {
        "dept_id": department_id,
        "id_card": idcard,
        "department_id": department_id,
        "idcard": idcard,
    }


def _persist_dify_chat_result(
    *,
    chat_id: str,
    session_id: str,
    message_id: str,
    user_id: str,
    app_id: str,
    query: str,
    answer: str,
    dify_conversation_id: str,
    dify_mode: str,
) -> None:
    if not chat_id or not session_id or not message_id:
        raise DifyVisibleAppsError(
            "chat_id, session_id, and message_id are required",
            http_status=400,
            error_code="DIFY_CHAT_CONTEXT_REQUIRED",
            retryable=False,
        )

    if not DialogService.query(
        tenant_id=user_id,
        id=chat_id,
        status=StatusEnum.VALID.value,
    ):
        raise DifyVisibleAppsError(
            "Dify chat is not authorized for this chat",
            http_status=403,
            error_code="DIFY_CHAT_NOT_AUTHORIZED",
            retryable=False,
        )

    exists, conversation = ConversationService.get_by_id(session_id)
    if not exists:
        raise DifyVisibleAppsError(
            "Chat session was not found",
            http_status=404,
            error_code="DIFY_CHAT_SESSION_NOT_FOUND",
            retryable=False,
        )
    if conversation.dialog_id != chat_id:
        raise DifyVisibleAppsError(
            "Chat session does not belong to this chat",
            http_status=403,
            error_code="DIFY_CHAT_SESSION_FORBIDDEN",
            retryable=False,
        )

    now = time.time()
    messages = list(conversation.message or [])
    messages.extend(
        [
            {
                "role": "user",
                "content": query,
                "created_at": now,
                "id": message_id,
                "dify_app_id": app_id,
                "dify_mode": dify_mode,
            },
            {
                "role": "assistant",
                "content": answer,
                "created_at": now,
                "id": message_id,
                "dify_app_id": app_id,
                "dify_conversation_id": dify_conversation_id,
                "dify_mode": dify_mode,
            },
        ]
    )
    conversation.message = messages
    references = list(conversation.reference or [])
    references.append({"chunks": [], "doc_aggs": []})
    conversation.reference = references
    ConversationService.update_by_id(conversation.id, conversation.to_dict())


@manager.route("/dify/apps", methods=["GET"])  # noqa: F821
@login_required(integration_errors=True)
async def list_dify_visible_apps():
    try:
        apps = await thread_pool_exec(
            list_visible_apps,
            _current_ruoyi_token(),
            _current_dify_console_api_url(),
        )
    except DifyVisibleAppsError as exc:
        return get_integration_error_result(
            code=exc.http_status * 100 + 1,
            error_code=exc.error_code,
            message=str(exc),
            http_status=exc.http_status,
            retryable=exc.retryable,
        )
    except Exception:
        return get_integration_error_result(
            code=50301,
            error_code="DIFY_VISIBLE_APPS_ERROR",
            message="Dify visible apps service is temporarily unavailable",
            http_status=503,
            retryable=True,
        )

    response = get_json_result(data={"apps": apps, "total": len(apps)})
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return response


@manager.route("/dify/apps/<app_id>/parameters", methods=["GET"])  # noqa: F821
@login_required(integration_errors=True)
async def get_dify_app_parameters(app_id):
    try:
        configuration = await thread_pool_exec(
            get_app_parameters,
            app_id,
            _current_ruoyi_token(),
            _current_dify_console_api_url(),
            server_managed_variables=_SERVER_MANAGED_DIFY_INPUTS,
        )
    except DifyVisibleAppsError as exc:
        return get_integration_error_result(
            code=exc.http_status * 100 + 3,
            error_code=exc.error_code,
            message=str(exc),
            http_status=exc.http_status,
            retryable=exc.retryable,
        )
    except Exception:
        return get_integration_error_result(
            code=50303,
            error_code="DIFY_APP_PARAMETERS_ERROR",
            message="Dify app configuration service is temporarily unavailable",
            http_status=503,
            retryable=True,
        )

    response = get_json_result(data=configuration)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return response


@manager.route("/dify/apps/<app_id>/chat-messages", methods=["POST"])  # noqa: F821
@login_required(integration_errors=True)
async def chat_with_dify_app(app_id):
    req = await get_request_json()
    if not isinstance(req, dict):
        req = {}
    user_id = str(current_user.id)
    query = str(req.get("query") or "")
    chat_id = str(req.get("chat_id") or "")
    session_id = str(req.get("session_id") or "")
    message_id = str(req.get("message_id") or "")

    try:
        result = await thread_pool_exec(
            send_app_chat_message,
            app_id,
            query,
            user_id,
            str(req.get("conversation_id") or ""),
            inputs=req.get("inputs"),
            trusted_inputs=_current_agent_context_inputs(),
            ruoyi_token=_current_ruoyi_token(),
            console_api_url=_current_dify_console_api_url(),
        )
        await thread_pool_exec(
            _persist_dify_chat_result,
            chat_id=chat_id,
            session_id=session_id,
            message_id=message_id,
            user_id=user_id,
            app_id=app_id,
            query=query,
            answer=result["answer"],
            dify_conversation_id=result["conversation_id"],
            dify_mode=result["mode"],
        )
    except DifyVisibleAppsError as exc:
        return get_integration_error_result(
            code=exc.http_status * 100 + 2,
            error_code=exc.error_code,
            message=str(exc),
            http_status=exc.http_status,
            retryable=exc.retryable,
        )
    except Exception:
        return get_integration_error_result(
            code=50302,
            error_code="DIFY_APP_CHAT_ERROR",
            message="Dify app chat service is temporarily unavailable",
            http_status=503,
            retryable=True,
        )

    async def response_stream():
        yield f"data: {json.dumps({'code': 0, 'message': 'success', 'data': {'answer': result['answer'], 'dify_app_id': app_id, 'dify_conversation_id': result['conversation_id'], 'dify_mode': result['mode'], 'final': True, 'id': message_id, 'session_id': session_id, 'chat_id': chat_id, 'reference': {'chunks': [], 'doc_aggs': []}}}, ensure_ascii=False)}\n\n"
        yield 'data: {"code":0,"message":"success","data":true}\n\n'

    response = Response(response_stream(), mimetype="text/event-stream")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Connection"] = "keep-alive"
    response.headers["X-Accel-Buffering"] = "no"
    response.headers["Content-Type"] = "text/event-stream; charset=utf-8"
    return response
