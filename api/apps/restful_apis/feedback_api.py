from quart import request

from api.apps import current_user, login_required
from api.apps.services.user_feedback_service import (
    close_feedback,
    create_feedback,
    get_feedback_summary,
    get_feedback,
    list_feedbacks,
    mark_feedback_read,
    reply_to_feedback,
    update_feedback,
)
from api.utils.api_utils import get_json_result, get_request_json, server_error_response
from common.constants import RetCode


def _error(code: RetCode, message: str, http_status: int):
    response = get_json_result(code=code, message=message, data=False)
    response.status_code = http_status
    return response


def _list_arguments() -> dict:
    return {
        "page": request.args.get("page", 1, type=int),
        "page_size": request.args.get("page_size", 20, type=int),
        "keyword": request.args.get("keyword", ""),
        "target_type": request.args.get("target_type", ""),
        "status": request.args.get("status", ""),
        "priority": request.args.get("priority", ""),
    }


@manager.route("/feedbacks", methods=["POST"])  # noqa: F821
@login_required
async def submit_user_feedback():
    try:
        payload = await get_request_json() or {}
        return get_json_result(data=create_feedback(payload, current_user))
    except ValueError as error:
        return _error(RetCode.ARGUMENT_ERROR, str(error), 400)
    except PermissionError as error:
        return _error(RetCode.FORBIDDEN, str(error), 403)
    except Exception as error:
        return server_error_response(error)


@manager.route("/feedbacks", methods=["GET"])  # noqa: F821
@login_required
async def get_my_feedbacks():
    try:
        return get_json_result(
            data=list_feedbacks(user=current_user, admin_scope=False, **_list_arguments())
        )
    except ValueError as error:
        return _error(RetCode.ARGUMENT_ERROR, str(error), 400)
    except Exception as error:
        return server_error_response(error)


@manager.route("/feedbacks/summary", methods=["GET"])  # noqa: F821
@login_required
async def get_user_feedback_summary():
    try:
        return get_json_result(data=get_feedback_summary(current_user))
    except Exception as error:
        return server_error_response(error)


@manager.route("/feedbacks/admin", methods=["GET"])  # noqa: F821
@login_required
async def get_all_feedbacks():
    try:
        return get_json_result(
            data=list_feedbacks(user=current_user, admin_scope=True, **_list_arguments())
        )
    except ValueError as error:
        return _error(RetCode.ARGUMENT_ERROR, str(error), 400)
    except PermissionError as error:
        return _error(RetCode.FORBIDDEN, str(error), 403)
    except Exception as error:
        return server_error_response(error)


@manager.route("/feedbacks/<feedback_id>", methods=["GET"])  # noqa: F821
@login_required
async def get_user_feedback(feedback_id: str):
    try:
        feedback = get_feedback(feedback_id, current_user)
        if not feedback:
            return _error(RetCode.NOT_FOUND, "Feedback not found", 404)
        return get_json_result(data=feedback)
    except PermissionError as error:
        return _error(RetCode.FORBIDDEN, str(error), 403)
    except Exception as error:
        return server_error_response(error)


@manager.route("/feedbacks/<feedback_id>/read", methods=["POST"])  # noqa: F821
@login_required
async def read_user_feedback(feedback_id: str):
    try:
        feedback = mark_feedback_read(feedback_id, current_user)
        if not feedback:
            return _error(RetCode.NOT_FOUND, "Feedback not found", 404)
        return get_json_result(data=feedback)
    except PermissionError as error:
        return _error(RetCode.FORBIDDEN, str(error), 403)
    except Exception as error:
        return server_error_response(error)


@manager.route("/feedbacks/<feedback_id>/messages", methods=["POST"])  # noqa: F821
@login_required
async def reply_user_feedback(feedback_id: str):
    try:
        payload = await get_request_json() or {}
        feedback = reply_to_feedback(feedback_id, payload, current_user)
        if not feedback:
            return _error(RetCode.NOT_FOUND, "Feedback not found", 404)
        return get_json_result(data=feedback)
    except ValueError as error:
        return _error(RetCode.ARGUMENT_ERROR, str(error), 400)
    except PermissionError as error:
        return _error(RetCode.FORBIDDEN, str(error), 403)
    except Exception as error:
        return server_error_response(error)


@manager.route("/feedbacks/<feedback_id>/close", methods=["POST"])  # noqa: F821
@login_required
async def close_user_feedback(feedback_id: str):
    try:
        feedback = close_feedback(feedback_id, current_user)
        if not feedback:
            return _error(RetCode.NOT_FOUND, "Feedback not found", 404)
        return get_json_result(data=feedback)
    except PermissionError as error:
        return _error(RetCode.FORBIDDEN, str(error), 403)
    except Exception as error:
        return server_error_response(error)


@manager.route("/feedbacks/<feedback_id>", methods=["PUT"])  # noqa: F821
@login_required
async def handle_user_feedback(feedback_id: str):
    try:
        payload = await get_request_json() or {}
        feedback = update_feedback(feedback_id, payload, current_user)
        if not feedback:
            return _error(RetCode.NOT_FOUND, "Feedback not found", 404)
        return get_json_result(data=feedback)
    except ValueError as error:
        return _error(RetCode.ARGUMENT_ERROR, str(error), 400)
    except PermissionError as error:
        return _error(RetCode.FORBIDDEN, str(error), 403)
    except Exception as error:
        return server_error_response(error)
