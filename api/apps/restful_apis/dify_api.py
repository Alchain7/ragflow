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

import asyncio
import json
import logging
import re
import time
from contextlib import suppress

from quart import Response, g, request

from api.apps import current_user, login_required
from api.apps.services.dify_app_service import (
    DifyVisibleAppsError,
    get_app_parameters,
    log_dify_call_chain_diagnostic,
    list_visible_apps,
    log_dify_plaintext_debug_request,
    open_app_chat_stream,
    run_jump_app,
    stop_app_task,
    upload_app_file,
)
from api.apps.services.ruoyi_auth_service import (
    resolve_ruoyi_user_from_token,
    strip_bearer_prefix,
)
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
    "user_name",
    "username",
    "dept_name",
    "department_name",
    "userName",
    "deptName",
)


logger = logging.getLogger(__name__)

_DIFY_PROGRESS_HEARTBEAT_SECONDS = 5.0


async def _current_ruoyi_token() -> str:
    x_ruoyi_authorization = request.headers.get(
        "X-RuoYi-Authorization", ""
    ) or request.headers.get("X-Ruoyi-Authorization", "")
    inbound_headers = {
        "Authorization": request.headers.get("Authorization", ""),
        "X-RuoYi-Authorization": x_ruoyi_authorization,
    }
    log_dify_plaintext_debug_request(
        "inbound",
        request.method,
        str(request.url),
        headers={key: value for key, value in inbound_headers.items() if value},
    )
    context_token = str(getattr(g, "ruoyi_token", "") or "")
    supplied_token = strip_bearer_prefix(x_ruoyi_authorization)
    authenticated_token = strip_bearer_prefix(context_token)

    if authenticated_token:
        if supplied_token and supplied_token != authenticated_token:
            raise DifyVisibleAppsError(
                "X-RuoYi-Authorization does not belong to the authenticated user",
                http_status=403,
                error_code="RUOYI_TOKEN_USER_MISMATCH",
                retryable=False,
            )
        return authenticated_token

    if not supplied_token:
        raise DifyVisibleAppsError(
            "RuoYi token is required",
            http_status=401,
            error_code="RUOYI_TOKEN_REQUIRED",
            retryable=False,
        )

    try:
        resolved_user, _payload = await thread_pool_exec(
            resolve_ruoyi_user_from_token, supplied_token
        )
    except Exception as exc:
        raise DifyVisibleAppsError(
            "RuoYi token is invalid or expired",
            http_status=401,
            error_code="RUOYI_TOKEN_INVALID",
            retryable=False,
        ) from exc

    expected_ragflow_id = str(current_user.id)
    expected_ruoyi_id = str(getattr(current_user, "ruoyi_user_id", "") or "")
    resolved_ragflow_id = str(getattr(resolved_user, "id", "") or "")
    resolved_ruoyi_id = str(getattr(resolved_user, "ruoyi_user_id", "") or "")
    if resolved_ragflow_id != expected_ragflow_id and (
        not expected_ruoyi_id or resolved_ruoyi_id != expected_ruoyi_id
    ):
        raise DifyVisibleAppsError(
            "X-RuoYi-Authorization does not belong to the authenticated user",
            http_status=403,
            error_code="RUOYI_TOKEN_USER_MISMATCH",
            retryable=False,
        )
    return supplied_token


def _current_dify_console_api_url() -> str:
    # The destination is server-managed and re-read from runtime-config.json.
    return ""


def _trace_session_id(session_id: str = "", message_id: str = "") -> str:
    supplied = str(request.headers.get("X-Trace-Session-Id", "") or "").strip()
    context_parts = [part for part in (session_id, message_id) if part]
    candidate = supplied or "-".join(context_parts) or str(request.path)
    return re.sub(r"[^A-Za-z0-9_.:-]+", "-", candidate)[:200]


def _dify_error_response(
    exc: DifyVisibleAppsError,
    *,
    code_suffix: int,
    trace_session_id: str = "",
):
    log_dify_call_chain_diagnostic(
        "ragflow_error_response",
        trace_session_id,
        {
            "http_status": exc.http_status,
            "error_code": exc.error_code,
            "message": str(exc),
            "retryable": exc.retryable,
            "request_id": exc.request_id,
            "upstream_status": exc.upstream_status,
            "upstream_code": exc.upstream_code,
        },
        force=True,
    )
    return get_integration_error_result(
        code=exc.http_status * 100 + code_suffix,
        error_code=exc.error_code,
        message=str(exc),
        http_status=exc.http_status,
        retryable=exc.retryable,
        request_id=exc.request_id,
        upstream_status=exc.upstream_status,
        upstream_code=exc.upstream_code,
        trace_session_id=trace_session_id or None,
    )


def _next_stream_event(events):
    try:
        return True, next(events)
    except StopIteration:
        return False, None


def _current_agent_context_inputs() -> dict[str, str]:
    department_id = str(getattr(current_user, "org_code", "") or "").strip()
    idcard = str(getattr(current_user, "id_card", "") or "").strip()
    user_name = str(
        getattr(current_user, "name", "")
        or getattr(current_user, "nickname", "")
        or ""
    ).strip()
    department_name = str(getattr(current_user, "org_name", "") or "").strip()
    return {
        "dept_id": department_id,
        "id_card": idcard,
        "department_id": department_id,
        "idcard": idcard,
        "user_name": user_name,
        "username": user_name,
        "dept_name": department_name,
        "department_name": department_name,
        "userName": user_name,
        "deptName": department_name,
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
        ruoyi_token = await _current_ruoyi_token()
        apps = await thread_pool_exec(
            list_visible_apps,
            ruoyi_token,
            _current_dify_console_api_url(),
        )
    except DifyVisibleAppsError as exc:
        return _dify_error_response(exc, code_suffix=1)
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
        ruoyi_token = await _current_ruoyi_token()
        configuration = await thread_pool_exec(
            get_app_parameters,
            app_id,
            ruoyi_token,
            _current_dify_console_api_url(),
            server_managed_variables=_SERVER_MANAGED_DIFY_INPUTS,
        )
    except DifyVisibleAppsError as exc:
        return _dify_error_response(exc, code_suffix=3)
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


@manager.route("/dify/apps/<app_id>/jump", methods=["POST"])  # noqa: F821
@login_required(integration_errors=True)
async def run_dify_jump_application(app_id):
    trace_session_id = _trace_session_id()
    try:
        ruoyi_token = await _current_ruoyi_token()
        url = await thread_pool_exec(
            run_jump_app,
            app_id,
            str(current_user.id),
            trusted_inputs=_current_agent_context_inputs(),
            ruoyi_token=ruoyi_token,
            console_api_url=_current_dify_console_api_url(),
            trace_session_id=trace_session_id,
        )
    except DifyVisibleAppsError as exc:
        return _dify_error_response(
            exc,
            code_suffix=6,
            trace_session_id=trace_session_id,
        )
    except Exception:
        logger.exception(
            "Dify jump workflow failed: app_id=%s trace_session_id=%s",
            app_id,
            trace_session_id,
        )
        return get_integration_error_result(
            code=50306,
            error_code="DIFY_JUMP_WORKFLOW_ERROR",
            message="Dify jump workflow is temporarily unavailable",
            http_status=503,
            retryable=True,
            trace_session_id=trace_session_id,
        )

    response = get_json_result(data={"url": url})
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
    trace_session_id = _trace_session_id(session_id, message_id)
    log_dify_call_chain_diagnostic(
        "ragflow_inbound_request",
        trace_session_id,
        {
            "method": request.method,
            "path": request.path,
            "app_id": app_id,
            "user_id": user_id,
            "headers": {
                "Content-Type": request.headers.get("Content-Type", ""),
                "Authorization": request.headers.get("Authorization", ""),
                "X-RuoYi-Authorization": request.headers.get(
                    "X-RuoYi-Authorization", ""
                )
                or request.headers.get("X-Ruoyi-Authorization", ""),
                "X-Trace-Session-Id": request.headers.get(
                    "X-Trace-Session-Id", ""
                ),
            },
            "body": req,
        },
    )

    try:
        ruoyi_token = await _current_ruoyi_token()
        stream = await thread_pool_exec(
            open_app_chat_stream,
            app_id,
            query,
            user_id,
            str(req.get("conversation_id") or ""),
            req.get("inputs"),
            req.get("files"),
            trusted_inputs=_current_agent_context_inputs(),
            ruoyi_token=ruoyi_token,
            console_api_url=_current_dify_console_api_url(),
            trace_session_id=trace_session_id,
        )
    except DifyVisibleAppsError as exc:
        return _dify_error_response(
            exc,
            code_suffix=2,
            trace_session_id=trace_session_id,
        )
    except Exception:
        logger.exception(
            "Dify app chat initialization failed: app_id=%s "
            "trace_session_id=%s",
            app_id,
            trace_session_id,
        )
        log_dify_call_chain_diagnostic(
            "ragflow_error_response",
            trace_session_id,
            {
                "http_status": 503,
                "error_code": "DIFY_APP_CHAT_ERROR",
                "message": "Dify app chat service is temporarily unavailable",
            },
            force=True,
        )
        return get_integration_error_result(
            code=50302,
            error_code="DIFY_APP_CHAT_ERROR",
            message="Dify app chat service is temporarily unavailable",
            http_status=503,
            retryable=True,
            trace_session_id=trace_session_id,
        )

    async def response_stream():
        answer = ""
        metadata = {
            "conversation_id": "",
            "task_id": "",
            "message_id": "",
            "workflow_run_id": "",
            "request_id": "",
            "status": "",
        }
        completed = False
        frontend_event_index = 0
        started_at = time.monotonic()
        last_event_at = started_at
        pending_next_event = None

        def build_payload(
            *,
            event_answer: str = "",
            final: bool = False,
            agent_progress: dict | None = None,
        ) -> dict:
            payload = {
                "answer": event_answer,
                "dify_app_id": app_id,
                "dify_conversation_id": metadata["conversation_id"],
                "dify_mode": stream.mode,
                "final": final,
                "id": message_id,
                "session_id": session_id,
                "chat_id": chat_id,
                "reference": {"chunks": [], "doc_aggs": []},
                **{key: value for key, value in metadata.items() if value},
            }
            if agent_progress:
                payload["agent_progress"] = agent_progress
            return payload

        def progress(
            stage: str,
            message: str,
            *,
            source: dict | None = None,
        ) -> dict:
            now = time.monotonic()
            result = {
                "stage": stage,
                "message": message,
                "elapsed_seconds": int(now - started_at),
                "silent_seconds": int(now - last_event_at),
            }
            if source:
                for key in ("node_name", "upstream_event"):
                    value = source.get(key)
                    if value:
                        result[key] = str(value)
            return result

        def as_sse(payload: dict, *, code: int = 0, message: str = "success"):
            nonlocal frontend_event_index
            body = {"code": code, "message": message, "data": payload}
            frontend_event_index += 1
            log_dify_call_chain_diagnostic(
                "ragflow_frontend_sse",
                trace_session_id,
                body,
                event_index=frontend_event_index,
            )
            return f"data: {json.dumps(body, ensure_ascii=False)}\n\n"

        try:
            yield as_sse(
                build_payload(
                    agent_progress=progress("accepted", "Agent 已接收请求")
                )
            )

            while True:
                if pending_next_event is None:
                    pending_next_event = asyncio.create_task(
                        thread_pool_exec(_next_stream_event, stream.events)
                    )
                try:
                    has_event, event = await asyncio.wait_for(
                        asyncio.shield(pending_next_event),
                        timeout=_DIFY_PROGRESS_HEARTBEAT_SECONDS,
                    )
                    pending_next_event = None
                except asyncio.TimeoutError:
                    elapsed_seconds = int(time.monotonic() - started_at)
                    progress_message = (
                        "Agent 执行时间较长，仍在等待返回"
                        if elapsed_seconds >= 30
                        else "Agent 正在处理"
                    )
                    yield as_sse(
                        build_payload(
                            agent_progress=progress(
                                "running",
                                progress_message,
                            )
                        )
                    )
                    continue

                if not has_event:
                    break
                last_event_at = time.monotonic()
                event_answer = str(event.get("answer") or "")
                event_final = bool(event.get("final"))
                for key in metadata:
                    if event.get(key):
                        metadata[key] = str(event[key])

                event_progress = event.get("agent_progress")
                if isinstance(event_progress, dict):
                    yield as_sse(
                        build_payload(
                            agent_progress=progress(
                                str(event_progress.get("stage") or "running"),
                                str(
                                    event_progress.get("message")
                                    or "Agent 正在处理"
                                ),
                                source=event_progress,
                            )
                        )
                    )

                if event_answer:
                    answer = (
                        event_answer
                        if answer and event_answer.startswith(answer)
                        else answer + event_answer
                    )
                    yield as_sse(build_payload(event_answer=event_answer))

                if event_final:
                    completed = True
                    break

            if not completed or not answer:
                raise DifyVisibleAppsError(
                    "Dify app stream ended before a complete answer was received",
                    http_status=502,
                    error_code="DIFY_APP_STREAM_INCOMPLETE",
                    retryable=True,
                )

            await thread_pool_exec(
                _persist_dify_chat_result,
                chat_id=chat_id,
                session_id=session_id,
                message_id=message_id,
                user_id=user_id,
                app_id=app_id,
                query=query,
                answer=answer,
                dify_conversation_id=metadata["conversation_id"],
                dify_mode=stream.mode,
            )
            log_dify_call_chain_diagnostic(
                "ragflow_completed",
                trace_session_id,
                {
                    "app_id": app_id,
                    "mode": stream.mode,
                    "query": query,
                    "answer": answer,
                    "chat_id": chat_id,
                    "session_id": session_id,
                    "message_id": message_id,
                    "metadata": metadata,
                },
            )
            yield as_sse(
                build_payload(
                    final=True,
                    agent_progress=progress("completed", "Agent 执行完成"),
                )
            )
            yield 'data: {"code":0,"message":"success","data":true}\n\n'
        except DifyVisibleAppsError as exc:
            logger.warning(
                "Dify stream failed: app_id=%s mode=%s trace_session_id=%s error_code=%s upstream_status=%s",
                app_id,
                stream.mode,
                trace_session_id,
                exc.error_code,
                exc.upstream_status,
            )
            safe_answer = f"Agent 调用失败：{exc}"
            payload = {
                "answer": safe_answer,
                "dify_app_id": app_id,
                "dify_mode": stream.mode,
                "final": False,
                "id": message_id,
                "session_id": session_id,
                "chat_id": chat_id,
                "error_code": exc.error_code,
                "retryable": exc.retryable,
                "request_id": exc.request_id or metadata["request_id"],
                "trace_session_id": trace_session_id,
                "reference": {"chunks": [], "doc_aggs": []},
                "agent_progress": progress("failed", "Agent 执行失败"),
            }
            yield as_sse(
                payload,
                code=exc.http_status * 100 + 2,
                message=str(exc),
            )
            yield 'data: {"code":0,"message":"success","data":true}\n\n'
        finally:
            if pending_next_event is not None:
                if not pending_next_event.done():
                    pending_next_event.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await pending_next_event
            close = getattr(stream, "close", None)
            if callable(close):
                await thread_pool_exec(close)

    response = Response(response_stream(), mimetype="text/event-stream")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Connection"] = "keep-alive"
    response.headers["X-Accel-Buffering"] = "no"
    response.headers["Content-Type"] = "text/event-stream; charset=utf-8"
    return response


@manager.route("/dify/apps/<app_id>/files/upload", methods=["POST"])  # noqa: F821
@login_required(integration_errors=True)
async def upload_dify_app_file(app_id):
    trace_session_id = _trace_session_id()
    try:
        ruoyi_token = await _current_ruoyi_token()
        uploaded_files = await request.files
        uploaded = uploaded_files.get("file")
        if uploaded is None:
            raise DifyVisibleAppsError(
                "File is required",
                http_status=400,
                error_code="DIFY_APP_FILE_REQUIRED",
                retryable=False,
            )
        content = uploaded.stream.read()
        if not content:
            raise DifyVisibleAppsError(
                "Uploaded file is empty",
                http_status=400,
                error_code="DIFY_APP_FILE_EMPTY",
                retryable=False,
            )
        if len(content) > 50 * 1024 * 1024:
            raise DifyVisibleAppsError(
                "Uploaded file is too large",
                http_status=413,
                error_code="DIFY_APP_FILE_TOO_LARGE",
                retryable=False,
            )
        result = await thread_pool_exec(
            upload_app_file,
            app_id,
            str(current_user.id),
            str(uploaded.filename or "upload.bin"),
            content,
            str(uploaded.content_type or "application/octet-stream"),
            ruoyi_token=ruoyi_token,
            console_api_url=_current_dify_console_api_url(),
            trace_session_id=trace_session_id,
        )
        return get_json_result(data=result)
    except DifyVisibleAppsError as exc:
        return _dify_error_response(
            exc, code_suffix=4, trace_session_id=trace_session_id
        )
    except Exception:
        logger.exception("Dify file upload failed: app_id=%s", app_id)
        return get_integration_error_result(
            code=50304,
            error_code="DIFY_APP_FILE_UPLOAD_ERROR",
            message="Dify app file upload service is temporarily unavailable",
            http_status=503,
            retryable=True,
            trace_session_id=trace_session_id,
        )


@manager.route("/dify/apps/<app_id>/tasks/<task_id>/stop", methods=["POST"])  # noqa: F821
@login_required(integration_errors=True)
async def stop_dify_app_task(app_id, task_id):
    trace_session_id = _trace_session_id()
    try:
        ruoyi_token = await _current_ruoyi_token()
        result = await thread_pool_exec(
            stop_app_task,
            app_id,
            task_id,
            str(current_user.id),
            ruoyi_token=ruoyi_token,
            console_api_url=_current_dify_console_api_url(),
            trace_session_id=trace_session_id,
        )
        return get_json_result(data=result)
    except DifyVisibleAppsError as exc:
        return _dify_error_response(
            exc, code_suffix=5, trace_session_id=trace_session_id
        )
    except Exception:
        logger.exception("Dify stop task failed: app_id=%s", app_id)
        return get_integration_error_result(
            code=50305,
            error_code="DIFY_APP_STOP_ERROR",
            message="Dify app stop service is temporarily unavailable",
            http_status=503,
            retryable=True,
            trace_session_id=trace_session_id,
        )
