from quart import g, request

from api.apps import current_user, login_required
from api.apps.services.third_party_access_service import (
    ThirdPartyAccessError,
    authenticate_external_client,
    create_application,
    delete_application,
    get_application_secret,
    list_applications,
    list_audit_logs,
    list_binding_users,
    list_external_datasets,
    require_platform_admin,
    reset_application_secret,
    update_application,
)
from api.utils.api_utils import (
    get_integration_error_result,
    get_json_result,
    get_request_json,
    server_error_response,
)
from common.constants import RetCode


def _client_ip() -> str:
    forwarded_for = request.headers.get("X-Forwarded-For", "")
    return (
        forwarded_for.split(",", 1)[0].strip()
        or request.headers.get("X-Real-IP", "").strip()
        or str(request.remote_addr or "")
    )


def _request_id() -> str:
    return request.headers.get("X-Request-ID", "") or request.headers.get("X-Trace-ID", "")


def _ruoyi_token() -> str:
    return str(getattr(g, "ruoyi_token", "") or "")


def _error_response(error: ThirdPartyAccessError):
    return get_integration_error_result(
        code=error.business_code,
        error_code=error.error_code,
        message=str(error),
        http_status=error.http_status,
        retryable=error.http_status in (429, 503, 504),
    )


def _argument_error(error: Exception):
    response = get_json_result(code=RetCode.ARGUMENT_ERROR, message=str(error), data=False)
    response.status_code = 400
    return response


@manager.route("/external/auth/token", methods=["POST"])  # noqa: F821
async def exchange_external_client_token():
    try:
        payload = await get_request_json() or {}
        data = authenticate_external_client(
            payload.get("client_id", ""),
            payload.get("client_secret", ""),
            client_ip=_client_ip(),
            request_id=_request_id(),
        )
        return get_json_result(data=data)
    except ThirdPartyAccessError as error:
        return _error_response(error)
    except Exception as error:
        return server_error_response(error)


@manager.route("/external/datasets", methods=["GET"])  # noqa: F821
@login_required
async def get_external_datasets():
    try:
        if not str(getattr(g, "third_party_application_id", "") or ""):
            raise ThirdPartyAccessError(
                "A third-party access token is required",
                error_code="EXTERNAL_TOKEN_REQUIRED",
                http_status=401,
                business_code=40101,
            )
        page = request.args.get("page", 1, type=int)
        page_size = request.args.get("page_size", 30, type=int)
        if page is None or page < 1:
            raise ValueError("page must be greater than or equal to 1")
        if page_size is None or page_size < 1 or page_size > 100:
            raise ValueError("page_size must be between 1 and 100")
        orderby = str(request.args.get("orderby", "update_time") or "update_time")
        if orderby not in {"create_time", "update_time", "name"}:
            raise ValueError("orderby must be create_time, update_time or name")
        desc_value = str(request.args.get("desc", "true") or "true").lower()
        if desc_value not in {"true", "false"}:
            raise ValueError("desc must be true or false")
        return get_json_result(
            data=list_external_datasets(
                str(current_user.id),
                {
                    "page": page,
                    "page_size": page_size,
                    "name": str(request.args.get("name", "") or "").strip(),
                    "orderby": orderby,
                    "desc": desc_value,
                },
            )
        )
    except ValueError as error:
        return _argument_error(error)
    except ThirdPartyAccessError as error:
        return _error_response(error)
    except Exception as error:
        return server_error_response(error)


@manager.route("/third-party-applications", methods=["GET"])  # noqa: F821
@login_required
async def get_third_party_applications():
    try:
        require_platform_admin(current_user)
        return get_json_result(
            data=list_applications(
                keyword=request.args.get("keyword", ""),
                page=request.args.get("page", 1, type=int),
                page_size=request.args.get("page_size", 20, type=int),
            )
        )
    except ThirdPartyAccessError as error:
        return _error_response(error)
    except Exception as error:
        return server_error_response(error)


@manager.route("/third-party-applications/users", methods=["GET"])  # noqa: F821
@login_required
async def get_third_party_binding_users():
    try:
        require_platform_admin(current_user)
        return get_json_result(
            data=list_binding_users(
                token=_ruoyi_token(),
                keyword=request.args.get("keyword", ""),
                page=request.args.get("page", 1, type=int),
                page_size=request.args.get("page_size", 50, type=int),
            )
        )
    except ThirdPartyAccessError as error:
        return _error_response(error)
    except Exception as error:
        return server_error_response(error)


@manager.route("/third-party-applications", methods=["POST"])  # noqa: F821
@login_required
async def add_third_party_application():
    try:
        require_platform_admin(current_user)
        payload = await get_request_json() or {}
        return get_json_result(
            data=create_application(payload, admin_user=current_user, token=_ruoyi_token())
        )
    except ValueError as error:
        return _argument_error(error)
    except ThirdPartyAccessError as error:
        return _error_response(error)
    except Exception as error:
        return server_error_response(error)


@manager.route("/third-party-applications/<application_id>", methods=["PUT"])  # noqa: F821
@login_required
async def edit_third_party_application(application_id: str):
    try:
        require_platform_admin(current_user)
        payload = await get_request_json() or {}
        return get_json_result(
            data=update_application(
                application_id,
                payload,
                admin_user=current_user,
                token=_ruoyi_token(),
            )
        )
    except ValueError as error:
        return _argument_error(error)
    except ThirdPartyAccessError as error:
        return _error_response(error)
    except Exception as error:
        return server_error_response(error)


@manager.route("/third-party-applications/<application_id>", methods=["DELETE"])  # noqa: F821
@login_required
async def remove_third_party_application(application_id: str):
    try:
        require_platform_admin(current_user)
        if not delete_application(application_id):
            response = get_json_result(code=RetCode.NOT_FOUND, message="Third-party application not found")
            response.status_code = 404
            return response
        return get_json_result(data=True)
    except ThirdPartyAccessError as error:
        return _error_response(error)
    except Exception as error:
        return server_error_response(error)


@manager.route("/third-party-applications/<application_id>/reset-secret", methods=["POST"])  # noqa: F821
@login_required
async def reset_third_party_application_secret(application_id: str):
    try:
        require_platform_admin(current_user)
        return get_json_result(
            data=reset_application_secret(application_id, admin_user=current_user)
        )
    except ThirdPartyAccessError as error:
        return _error_response(error)
    except Exception as error:
        return server_error_response(error)


@manager.route("/third-party-applications/<application_id>/secret", methods=["GET"])  # noqa: F821
@login_required
async def get_third_party_application_secret(application_id: str):
    try:
        require_platform_admin(current_user)
        return get_json_result(data=get_application_secret(application_id))
    except ThirdPartyAccessError as error:
        return _error_response(error)
    except Exception as error:
        return server_error_response(error)


@manager.route("/third-party-applications/audit-logs", methods=["GET"])  # noqa: F821
@login_required
async def get_third_party_audit_logs():
    try:
        require_platform_admin(current_user)
        return get_json_result(
            data=list_audit_logs(
                application_id=request.args.get("application_id", ""),
                page=request.args.get("page", 1, type=int),
                page_size=request.args.get("page_size", 20, type=int),
            )
        )
    except ThirdPartyAccessError as error:
        return _error_response(error)
    except Exception as error:
        return server_error_response(error)
