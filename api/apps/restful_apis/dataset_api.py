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
import logging
import uuid

from peewee import OperationalError
from quart import g, request
from common.constants import RetCode
from api.apps import login_required, current_user
from api.utils.api_utils import (
    add_tenant_id_to_kwargs,
    construct_json_result,
    get_error_argument_result,
    get_error_data_result,
    get_integration_error_result,
    get_json_result,
    get_request_json,
    get_result,
)
from api.utils.pagination_utils import validate_rest_api_page_size
from api.utils.validation_utils import (
    CreateDatasetReq,
    DeleteDatasetReq,
    ListDatasetReq,
    SearchDatasetReq,
    SearchDatasetsReq,
    UpdateDatasetReq,
    validate_and_parse_json_request,
    validate_and_parse_request_args,
)
from api.apps.services import dataset_api_service
from api.apps.services.knowledge_storage_quota_service import (
    DEFAULT_DEPARTMENT_STORAGE_LIMIT_BYTES,
    KnowledgeStorageQuotaConflictError,
    KnowledgeStorageQuotaError,
    KnowledgeStorageQuotaService,
)
from api.db.services.knowledgebase_approval_service import KnowledgebaseApprovalService
from api.db.services.knowledgebase_usage_service import KnowledgebaseUsageService
from common.misc_utils import thread_pool_exec


def _current_ruoyi_token():
    token = getattr(g, "ruoyi_token", None)
    if token:
        return token
    authorization = request.headers.get("Authorization", "")
    if authorization[:7].lower() == "bearer ":
        return authorization.split(maxsplit=1)[1].strip()
    return authorization.strip()


def _approval_configuration_forbidden():
    return get_error_data_result(
        message="You do not have permission to manage knowledgebase approval settings.",
        code=RetCode.AUTHENTICATION_ERROR,
    )


def _approval_review_forbidden():
    return get_error_data_result(
        message="You do not have permission to review this knowledgebase approval request.",
        code=RetCode.AUTHENTICATION_ERROR,
    )


def _storage_quota_configuration_forbidden():
    return get_error_data_result(
        message="You do not have permission to manage department storage quotas.",
        code=RetCode.AUTHENTICATION_ERROR,
    )


def _retrieval_request_id():
    request_id = getattr(g, "retrieval_request_id", None)
    if not request_id:
        request_id = request.headers.get("X-Request-ID") or request.headers.get("X-Trace-ID") or uuid.uuid4().hex
        g.retrieval_request_id = request_id
    return str(request_id)


def _retrieval_success(data):
    response = get_result(data=data)
    response.headers["X-Request-ID"] = _retrieval_request_id()
    return response


def _retrieval_error(code, error_code, message, http_status, retryable=False, request_id=None):
    return get_integration_error_result(
        code=code,
        error_code=error_code,
        message=message,
        http_status=http_status,
        retryable=retryable,
        request_id=request_id or _retrieval_request_id(),
    )


def _retrieval_service_error(message, request_id=None):
    mappings = {
        "DATASET_APPROVAL_PENDING": (40901, "DATASET_APPROVAL_PENDING", "Knowledgebase approval is pending.", 409, False),
        "NO_ACCESSIBLE_DATASET": (40301, "NO_ACCESSIBLE_DATASET", "当前用户没有可检索的知识库", 403, False),
        "NO_USABLE_DATASET": (
            40902,
            "EMBEDDING_MODEL_UNAVAILABLE",
            "当前调用用户无法使用知识库关联的 Embedding 模型，请联系管理员授权该模型，或使用统一平台 Embedding 模型重新解析知识库后再分享。",
            409,
            False,
        ),
        "Datasets not found!": (40401, "DATASET_NOT_FOUND", "知识库不存在或已被删除", 404, False),
        "Invalid search_id": (40402, "SEARCH_CONFIG_NOT_FOUND", "检索配置不存在", 404, False),
        "Datasets use different embedding models.": (40002, "EMBEDDING_MODEL_MISMATCH", "多个知识库的向量模型不一致", 400, False),
    }
    values = mappings.get(str(message))
    if values:
        return _retrieval_error(*values, request_id=request_id)
    return _retrieval_error(50301, "SERVICE_UNAVAILABLE", "检索服务暂时不可用", 503, True, request_id=request_id)


def _retrieval_exception_error(error, request_id=None):
    message = str(error).lower()
    if isinstance(error, (asyncio.TimeoutError, TimeoutError)) or "timeout" in message or "timed out" in message:
        return _retrieval_error(50401, "RETRIEVAL_TIMEOUT", "检索超时", 504, True, request_id=request_id)
    if "429" in message or "rate limit" in message or "too many requests" in message:
        return _retrieval_error(42901, "RATE_LIMITED", "检索请求过于频繁", 429, True, request_id=request_id)
    if "not_found" in message or "index_not_found" in message or "index is not ready" in message:
        return _retrieval_error(50302, "INDEX_NOT_READY", "知识库索引尚未完成", 503, True, request_id=request_id)
    return _retrieval_error(50301, "SERVICE_UNAVAILABLE", "检索服务暂时不可用", 503, True, request_id=request_id)


def _current_user_object():
    """Resolve Flask-Login's LocalProxy before work moves to a worker thread."""
    resolver = getattr(current_user, "_get_current_object", None)
    return resolver() if resolver else current_user


def _approval_int_arg(name: str):
    value = request.args.get(name)
    if value in (None, ""):
        return None
    return int(value)


def _approval_bool_arg(name: str) -> bool:
    return str(request.args.get(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def _usage_query_args():
    page = max(1, int(request.args.get("page") or 1))
    page_size = max(1, min(100, int(request.args.get("page_size") or 20)))
    return {
        "date_from": request.args.get("date_from") or "",
        "date_to": request.args.get("date_to") or "",
        "source": request.args.get("source") or "",
        "status": request.args.get("status") or "",
        "keyword": request.args.get("keyword") or "",
        "page": page,
        "page_size": page_size,
    }


@manager.route("/datasets/usage/summary", methods=["GET"])  # noqa: F821
@login_required
async def get_global_knowledgebase_usage_summary():
    """Return global knowledgebase invocation metrics and ranking for administrators."""
    user = _current_user_object()
    if not KnowledgebaseUsageService.is_admin(user):
        return get_error_data_result(
            message="Only administrators can view global knowledgebase usage analytics.",
            code=RetCode.AUTHENTICATION_ERROR,
        )
    try:
        return get_result(
            data=await thread_pool_exec(
                KnowledgebaseUsageService.get_global_summary,
                **_usage_query_args(),
            )
        )
    except (TypeError, ValueError) as exc:
        return get_error_argument_result(str(exc))
    except Exception:
        logging.exception("Failed to load global knowledgebase usage summary")
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/usage/summary", methods=["GET"])  # noqa: F821
@login_required
async def get_knowledgebase_usage_summary(dataset_id):
    """Return count-only usage metrics to owners and the same summary to administrators."""
    user = _current_user_object()
    if not KnowledgebaseUsageService.can_view_summary(user, dataset_id):
        return get_error_data_result(
            message="Only the knowledgebase owner or an administrator can view usage statistics.",
            code=RetCode.AUTHENTICATION_ERROR,
        )
    try:
        args = _usage_query_args()
        data = await thread_pool_exec(
            KnowledgebaseUsageService.get_dataset_summary,
            dataset_id,
            date_from=args["date_from"],
            date_to=args["date_to"],
            source=args["source"],
            status=args["status"],
        )
        can_view_details = KnowledgebaseUsageService.is_admin(user)
        data["can_view_details"] = can_view_details
        if not can_view_details:
            data["metrics"] = {
                "total_calls": int((data.get("metrics") or {}).get("total_calls") or 0)
            }
            data["trend"] = [
                {
                    "date": item.get("date") or "",
                    "call_count": int(item.get("call_count") or 0),
                }
                for item in data.get("trend") or []
            ]
        return get_result(data=data)
    except LookupError as exc:
        return get_error_data_result(message=str(exc))
    except (TypeError, ValueError) as exc:
        return get_error_argument_result(str(exc))
    except Exception:
        logging.exception("Failed to load knowledgebase usage summary: kb_id=%s", dataset_id)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/usage/logs", methods=["GET"])  # noqa: F821
@login_required
async def list_knowledgebase_usage_logs(dataset_id):
    """Return sensitive invocation details to administrators and audit the read."""
    user = _current_user_object()
    if not KnowledgebaseUsageService.is_admin(user):
        return get_error_data_result(
            message="Only administrators can view detailed knowledgebase invocation records.",
            code=RetCode.AUTHENTICATION_ERROR,
        )
    try:
        args = _usage_query_args()
        data = await thread_pool_exec(
            KnowledgebaseUsageService.list_dataset_logs,
            dataset_id,
            **args,
        )
        await thread_pool_exec(
            KnowledgebaseUsageService.record_detail_access,
            user,
            dataset_id,
            args,
        )
        return get_result(data=data)
    except (TypeError, ValueError) as exc:
        return get_error_argument_result(str(exc))
    except Exception:
        logging.exception("Failed to load knowledgebase usage logs: kb_id=%s", dataset_id)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/approval/config-admins", methods=["GET"])  # noqa: F821
@login_required
def list_approval_config_admins():
    """List users whose synchronized RuoYi permissions can manage approval policy."""
    return get_result(data={"items": KnowledgebaseApprovalService.list_config_admins()})


@manager.route("/datasets/approval/access", methods=["GET"])  # noqa: F821
@login_required
def get_approval_access():
    user = _current_user_object()
    can_review = KnowledgebaseApprovalService.has_review_permission(user)
    return get_result(
        data={
            "can_manage": KnowledgebaseApprovalService.has_config_permission(user),
            "can_review": can_review,
            "default_tab": KnowledgebaseApprovalService.default_tab(user),
            "pending_count": KnowledgebaseApprovalService.pending_count(
                user,
                _current_ruoyi_token(),
            )
            if can_review
            else 0,
        }
    )


@manager.route("/datasets/approval/directory", methods=["GET"])  # noqa: F821
@login_required
def get_approval_configuration_directory():
    if not KnowledgebaseApprovalService.has_config_permission(current_user):
        return _approval_configuration_forbidden()
    try:
        return get_result(
            data=KnowledgebaseApprovalService.get_configuration_directory(
                _current_user_object(),
                _current_ruoyi_token(),
            )
        )
    except ValueError as exc:
        return get_error_argument_result(str(exc))


@manager.route("/datasets/approval/reviewers", methods=["GET"])  # noqa: F821
@login_required
def list_approval_reviewers():
    if not KnowledgebaseApprovalService.has_config_permission(current_user):
        return _approval_configuration_forbidden()
    try:
        return get_result(
            data={
                "items": KnowledgebaseApprovalService.list_reviewer_configs(
                    _current_user_object(),
                    _current_ruoyi_token(),
                ),
                "config_admins": KnowledgebaseApprovalService.list_config_admins(),
            }
        )
    except ValueError as exc:
        return get_error_argument_result(str(exc))


@manager.route("/datasets/approval/reviewers", methods=["PUT"])  # noqa: F821
@login_required
async def replace_approval_reviewers():
    if not KnowledgebaseApprovalService.has_config_permission(current_user):
        return _approval_configuration_forbidden()
    req = await get_request_json()
    items = (req or {}).get("items")
    if not isinstance(items, list):
        return get_error_argument_result("`items` must be a list.")
    try:
        result = await thread_pool_exec(
            KnowledgebaseApprovalService.replace_reviewers,
            items,
            _current_user_object(),
            _current_ruoyi_token(),
        )
        return get_result(data={"items": result})
    except PermissionError as exc:
        return get_error_data_result(
            message=str(exc),
            code=RetCode.AUTHENTICATION_ERROR,
        )
    except ValueError as exc:
        return get_error_argument_result(str(exc))
    except Exception as exc:
        logging.exception("Failed to replace knowledgebase approval reviewers")
        return get_error_data_result(message=str(exc), code=RetCode.DATA_ERROR)


@manager.route("/datasets/approval/requests", methods=["GET"])  # noqa: F821
@login_required
async def list_approval_requests():
    if not KnowledgebaseApprovalService.has_review_permission(current_user):
        return _approval_review_forbidden()
    try:
        page = max(1, int(request.args.get("page", 1)))
        page_size = validate_rest_api_page_size(int(request.args.get("page_size", 30)))
        created_from = _approval_int_arg("created_from")
        created_to = _approval_int_arg("created_to")
    except ValueError:
        return get_error_argument_result("Approval pagination and time filters must be integers.")
    items, total = await thread_pool_exec(
        KnowledgebaseApprovalService.list_requests,
        _current_user_object(),
        request.args.get("status") or None,
        request.args.get("resource_type") or None,
        page,
        page_size,
        _current_ruoyi_token(),
        _approval_bool_arg("reviewed_by_me"),
        request.args.get("keyword") or None,
        request.args.get("department_id") or None,
        _approval_bool_arg("include_children"),
        created_from,
        created_to,
    )
    return get_result(
        data={
            "total": total,
            "items": [KnowledgebaseApprovalService.request_to_dict(item) for item in items],
        }
    )


@manager.route("/datasets/approval/my-submissions", methods=["GET"])  # noqa: F821
@login_required
async def list_my_approval_submissions():
    try:
        page = max(1, int(request.args.get("page", 1)))
        page_size = validate_rest_api_page_size(int(request.args.get("page_size", 30)))
        created_from = _approval_int_arg("created_from")
        created_to = _approval_int_arg("created_to")
    except ValueError:
        return get_error_argument_result("Approval pagination and time filters must be integers.")
    items, total = await thread_pool_exec(
        KnowledgebaseApprovalService.list_submitted_requests,
        _current_user_object(),
        request.args.get("status") or None,
        request.args.get("resource_type") or None,
        page,
        page_size,
        request.args.get("keyword") or None,
        request.args.get("department_id") or None,
        _approval_bool_arg("include_children"),
        created_from,
        created_to,
        _current_ruoyi_token(),
    )
    return get_result(
        data={
            "total": total,
            "items": [KnowledgebaseApprovalService.request_to_dict(item) for item in items],
        }
    )


async def _decide_approval_request(request_id: str, approved: bool):
    req = await get_request_json()
    reason = str((req or {}).get("reason") or "")
    try:
        result = await thread_pool_exec(
            KnowledgebaseApprovalService.decide,
            request_id,
            _current_user_object(),
            approved,
            reason,
            _current_ruoyi_token(),
        )
        return get_result(data=KnowledgebaseApprovalService.request_to_dict(result))
    except PermissionError:
        return _approval_review_forbidden()
    except ValueError as exc:
        return get_error_argument_result(str(exc))
    except Exception as exc:
        logging.exception("Failed to decide knowledgebase approval request")
        return get_error_data_result(message=str(exc), code=RetCode.DATA_ERROR)


@manager.route("/datasets/approval/requests/<request_id>/approve", methods=["POST"])  # noqa: F821
@login_required
async def approve_approval_request(request_id):
    return await _decide_approval_request(request_id, True)


@manager.route("/datasets/approval/requests/<request_id>/reject", methods=["POST"])  # noqa: F821
@login_required
async def reject_approval_request(request_id):
    return await _decide_approval_request(request_id, False)


@manager.route("/datasets/approval/requests/<request_id>/withdraw", methods=["POST"])  # noqa: F821
@login_required
async def withdraw_approval_request(request_id):
    try:
        await thread_pool_exec(
            KnowledgebaseApprovalService.withdraw,
            request_id,
            _current_user_object(),
        )
        return get_result(data=True)
    except PermissionError:
        return get_error_data_result(message="Only the submitter can withdraw this request.", code=RetCode.AUTHENTICATION_ERROR)
    except ValueError as exc:
        return get_error_argument_result(str(exc))


@manager.route("/datasets/approval/requests/<request_id>/resubmit", methods=["POST"])  # noqa: F821
@login_required
async def resubmit_approval_request(request_id):
    try:
        result = await thread_pool_exec(
            KnowledgebaseApprovalService.resubmit,
            request_id,
            _current_user_object(),
            _current_ruoyi_token(),
        )
        return get_result(data=KnowledgebaseApprovalService.request_to_dict(result))
    except PermissionError:
        return get_error_data_result(message="Only the submitter can resubmit this request.", code=RetCode.AUTHENTICATION_ERROR)
    except ValueError as exc:
        return get_error_argument_result(str(exc))


@manager.route("/datasets/storage-quota", methods=["GET"])  # noqa: F821
@login_required
async def get_storage_quota():
    """Return the shared quota that applies to the current user's department."""
    try:
        user = _current_user_object()
        status = await thread_pool_exec(
            KnowledgeStorageQuotaService.get_status,
            str(getattr(user, "org_code", "") or ""),
        )
        result = status.to_dict()
        result["department_name"] = str(getattr(user, "org_name", "") or "").strip() or None
        return get_result(data=result)
    except KnowledgeStorageQuotaError as exc:
        return get_error_data_result(message=str(exc), code=RetCode.DATA_ERROR)


@manager.route("/datasets/<dataset_id>/storage-quota", methods=["GET"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
async def get_dataset_storage_quota(tenant_id, dataset_id):
    """Return the department quota that applies to an accessible dataset."""
    user = _current_user_object()
    ruoyi_token = _current_ruoyi_token()
    try:
        success, dataset = await thread_pool_exec(
            dataset_api_service.get_dataset,
            dataset_id,
            tenant_id,
            user,
            ruoyi_token,
        )
        if not success:
            return get_error_data_result(message=dataset)
        if not isinstance(dataset, dict):
            return get_error_data_result(message="Knowledgebase not found.")

        department_id = str(dataset.get("department_id") or "").strip()
        status = await thread_pool_exec(
            KnowledgeStorageQuotaService.get_status,
            department_id,
        )
        result = status.to_dict()
        result["department_name"] = str(dataset.get("department_name") or "").strip() or None
        return get_result(data=result)
    except ValueError as exc:
        return get_error_argument_result(str(exc))
    except KnowledgeStorageQuotaError as exc:
        return get_error_data_result(message=str(exc), code=RetCode.DATA_ERROR)
    except Exception as exc:
        logging.exception(exc)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/storage-quota/configurations", methods=["GET"])  # noqa: F821
@login_required
async def list_storage_quota_configurations():
    user = _current_user_object()
    if not KnowledgeStorageQuotaService.has_manage_permission(user):
        return _storage_quota_configuration_forbidden()
    try:
        result = await thread_pool_exec(KnowledgeStorageQuotaService.list_configurations)
        return get_result(data=result)
    except KnowledgeStorageQuotaError as exc:
        return get_error_data_result(message=str(exc), code=RetCode.DATA_ERROR)
    except OperationalError:
        logging.exception("Failed to list department storage quota configurations")
        return get_error_data_result(message="读取存储空间配置失败，请稍后重试。", code=RetCode.DATA_ERROR)


@manager.route("/datasets/storage-quota/configurations", methods=["POST"])  # noqa: F821
@login_required
async def save_storage_quota_configuration():
    user = _current_user_object()
    if not KnowledgeStorageQuotaService.has_manage_permission(user):
        return _storage_quota_configuration_forbidden()

    req = await request.get_json() or {}
    department_ids = req.get("department_ids") or []
    if not isinstance(department_ids, list):
        return get_error_argument_result("department_ids must be a list")
    department_names = req.get("department_names") or {}
    if not isinstance(department_names, dict):
        return get_error_argument_result("department_names must be an object")
    merge_conflicts = req.get("merge_conflicts") is True
    try:
        result = await thread_pool_exec(
            KnowledgeStorageQuotaService.save_configuration,
            root_department_id=req.get("root_department_id", ""),
            root_department_name=req.get("root_department_name", ""),
            department_ids=department_ids,
            department_names=department_names,
            limit_bytes=req.get("limit_bytes", DEFAULT_DEPARTMENT_STORAGE_LIMIT_BYTES),
            user_id=str(getattr(user, "id", "") or ""),
            ruoyi_token=_current_ruoyi_token(),
            merge_conflicts=merge_conflicts,
        )
        return get_result(data=result)
    except KnowledgeStorageQuotaConflictError as exc:
        return construct_json_result(
            code=RetCode.OPERATING_ERROR,
            message=str(exc),
            data={"conflicts": exc.conflicts},
        )
    except KnowledgeStorageQuotaError as exc:
        return get_error_data_result(message=str(exc), code=RetCode.DATA_ERROR)
    except OperationalError:
        logging.exception("Failed to save department storage quota configuration")
        return get_error_data_result(message="保存存储空间配置失败，请稍后重试。", code=RetCode.DATA_ERROR)


@manager.route("/datasets/tags/aggregation", methods=["GET"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
def aggregate_tags(tenant_id):
    dataset_ids = request.args.get("dataset_ids", "").split(",")
    dataset_ids = [d for d in dataset_ids if d]
    if not dataset_ids:
        return get_error_data_result(message="Lack of dataset_ids in query parameters")

    try:
        success, result = dataset_api_service.aggregate_tags(dataset_ids, tenant_id)
        if success:
            return get_result(data=result)
        else:
            return get_error_data_result(message=result)
    except ValueError as e:
        return get_error_argument_result(str(e))
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/metadata/flattened", methods=["GET"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
def get_flattened_metadata(tenant_id):
    dataset_ids = request.args.get("dataset_ids", "").split(",")
    dataset_ids = [d for d in dataset_ids if d]
    if not dataset_ids:
        return get_error_data_result(message="Lack of dataset_ids in query parameters")

    try:
        success, result = dataset_api_service.get_flattened_metadata(dataset_ids, tenant_id)
        if success:
            return get_result(data=result)
        else:
            return get_error_data_result(message=result)
    except ValueError as e:
        return get_error_argument_result(str(e))
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets", methods=["POST"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
async def create(tenant_id: str = None):
    """
    Create a new dataset.
    ---
    tags:
      - Datasets
    security:
      - ApiKeyAuth: []
    parameters:
      - in: header
        name: Authorization
        type: string
        required: true
        description: Bearer token for authentication.
      - in: body
        name: body
        description: Dataset creation parameters.
        required: true
        schema:
          type: object
          required:
            - name
            - category
          properties:
            name:
              type: string
              description: Dataset name (required).
            avatar:
              type: string
              description: Optional base64-encoded avatar image.
            description:
              type: string
              description: Optional dataset description.
            category:
              type: string
              description: 知识库分类（必填），传入知识库分类字典接口返回的字典值。
            embedding_model:
              type: string
              description: Optional embedding model name; if omitted, the tenant's default embedding model is used.
            permission:
              type: string
              enum: ['me', 'team']
              description: Visibility of the dataset (private to me or shared with team).
            chunk_method:
              type: string
              enum: ["naive", "book", "email", "laws", "manual", "one", "paper",
                     "picture", "presentation", "qa", "table", "tag"]
              description: Chunking method; if omitted, defaults to "naive".
            parser_config:
              type: object
              description: Optional parser configuration; server-side defaults will be applied.
    responses:
      200:
        description: Successful operation.
        schema:
          type: object
          properties:
            data:
              type: object
    """
    req, err = await validate_and_parse_json_request(request, CreateDatasetReq)
    if err is not None:
        return get_error_argument_result(err)

    try:
        if not tenant_id:
            tenant_id = current_user.id
        success, result = await dataset_api_service.create_dataset(
            tenant_id,
            req,
            user=current_user,
            token=_current_ruoyi_token(),
        )
        if success:
            return get_result(data=result)
        else:
            return get_error_data_result(message=result)
    except LookupError as e:
        return get_error_argument_result(str(e))
    except ValueError as e:
        return get_error_argument_result(str(e))
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets", methods=["DELETE"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
async def delete(tenant_id):
    """
    Delete datasets.
    ---
    tags:
      - Datasets
    security:
      - ApiKeyAuth: []
    parameters:
      - in: header
        name: Authorization
        type: string
        required: true
        description: Bearer token for authentication.
      - in: body
        name: body
        description: Dataset deletion parameters.
        required: true
        schema:
          type: object
          required:
            - ids
          properties:
            ids:
              type: array or null
              items:
                type: string
              description: |
                Specifies the datasets to delete:
                - If `null`, all datasets will be deleted.
                - If an array of IDs, only the specified datasets will be deleted.
                - If an empty array, no datasets will be deleted.
    responses:
      200:
        description: Successful operation.
        schema:
          type: object
    """
    req, err = await validate_and_parse_json_request(request, DeleteDatasetReq)
    if err is not None:
        return get_error_argument_result(err)

    try:
        success, result = await dataset_api_service.delete_datasets(tenant_id, req.get("ids"), req.get("delete_all", False))
        if success:
            return get_result(data=result)
        else:
            return get_error_data_result(message=result)
    except OperationalError as e:
        logging.exception(e)
        return get_error_data_result(message="Database operation failed")
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>", methods=["PUT"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
async def update(tenant_id, dataset_id):
    """
    Update a dataset.
    ---
    tags:
      - Datasets
    security:
      - ApiKeyAuth: []
    parameters:
      - in: path
        name: dataset_id
        type: string
        required: true
        description: ID of the dataset to update.
      - in: header
        name: Authorization
        type: string
        required: true
        description: Bearer token for authentication.
      - in: body
        name: body
        description: Dataset update parameters.
        required: true
        schema:
          type: object
          properties:
            name:
              type: string
              description: New name of the dataset.
            avatar:
              type: string
              description: Updated base64 encoding of the avatar.
            description:
              type: string
              description: Updated description of the dataset.
            embedding_model:
              type: string
              description: Updated embedding model Name.
            permission:
              type: string
              enum: ['me', 'team']
              description: Updated dataset permission.
            chunk_method:
              type: string
              enum: ["naive", "book", "email", "laws", "manual", "one", "paper",
                     "picture", "presentation", "qa", "table", "tag"
                     ]
              description: Updated chunking method.
            pagerank:
              type: integer
              description: Updated page rank.
            parser_config:
              type: object
              description: Updated parser configuration.
    responses:
      200:
        description: Successful operation.
        schema:
          type: object
    """
    # Field name transformations during model dump:
    # | Original       | Dump Output  |
    # |----------------|-------------|
    # | embedding_model| embd_id     |
    # | chunk_method   | parser_id   |
    extras = {"dataset_id": dataset_id}
    req, err = await validate_and_parse_json_request(request, UpdateDatasetReq, extras=extras, exclude_unset=True)
    if err is not None:
        return get_error_argument_result(err)

    try:
        success, result = await dataset_api_service.update_dataset(tenant_id, dataset_id, req)
        if success:
            return get_result(data=result)
        else:
            return get_error_data_result(message=result)
    except OperationalError as e:
        logging.exception(e)
        return get_error_data_result(message="Database operation failed")
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets", methods=["GET"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
def list_datasets(tenant_id):
    """
    List datasets.
    ---
    tags:
      - Datasets
    security:
      - ApiKeyAuth: []
    parameters:
      - in: query
        name: id
        type: string
        required: false
        description: Dataset ID to filter.
      - in: query
        name: name
        type: string
        required: false
        description: Dataset name to filter.
      - in: query
        name: page
        type: integer
        required: false
        default: 1
        description: Page number.
      - in: query
        name: page_size
        type: integer
        required: false
        default: 30
        description: Number of items per page.
      - in: query
        name: orderby
        type: string
        required: false
        default: "create_time"
        description: Field to order by.
      - in: query
        name: desc
        type: boolean
        required: false
        default: true
        description: Order in descending.
      - in: header
        name: Authorization
        type: string
        required: true
        description: Bearer token for authentication.
    responses:
      200:
        description: Successful operation.
        schema:
          type: array
          items:
            type: object
    """
    args, err = validate_and_parse_request_args(request, ListDatasetReq)
    if err is not None:
        return get_error_argument_result(err)

    try:
        success, result = dataset_api_service.list_datasets(tenant_id, args, _current_ruoyi_token())
        if success:
            return get_result(data=result.get("data"), total=result.get("total"))
        else:
            return get_error_data_result(message=result)
    except OperationalError as e:
        logging.exception(e)
        return get_error_data_result(message="Database operation failed")
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/categories", methods=["GET"])  # noqa: F821
@login_required
def list_categories():
    try:
        success, result = dataset_api_service.get_dataset_categories(_current_ruoyi_token())
        if success:
            return get_result(data=result)
        return get_error_data_result(message=result)
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/share/options", methods=["GET"])  # noqa: F821
@login_required
def list_share_options():
    try:
        target_type = request.args.get("type", "")
        keyword = request.args.get("keyword", "")
        page = int(request.args.get("page", 1))
        page_size = validate_rest_api_page_size(int(request.args.get("page_size", 20)))
        success, result = dataset_api_service.get_share_options(
            _current_ruoyi_token(),
            target_type,
            keyword,
            page,
            page_size,
            request.args.get("dataset_id", ""),
            str(getattr(current_user, "id", "") or ""),
            request.args.get("department_id", ""),
        )
        if success:
            return get_result(data=result)
        return get_error_data_result(message=result)
    except ValueError as e:
        return get_error_argument_result(str(e))
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/departments/tree", methods=["GET"])  # noqa: F821
@login_required
def list_department_tree():
    try:
        success, result = dataset_api_service.get_department_tree(_current_ruoyi_token())
        if success:
            return get_result(data=result)
        return get_error_data_result(message=result)
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>", methods=["GET"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
def get_dataset(tenant_id, dataset_id):
    try:
        success, result = dataset_api_service.get_dataset(
            dataset_id,
            tenant_id,
            current_user,
            _current_ruoyi_token(),
        )
        if success:
            return get_result(data=result)
        else:
            return get_error_data_result(message=result)
    except ValueError as e:
        return get_error_argument_result(str(e))
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/acl", methods=["GET"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
def get_dataset_acl(tenant_id, dataset_id):
    try:
        success, result = dataset_api_service.get_dataset_acl(dataset_id, tenant_id)
        if success:
            return get_result(data=result)
        return get_error_data_result(message=result)
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/acl", methods=["PUT"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
async def update_dataset_acl(tenant_id, dataset_id):
    req = await request.get_json() or {}
    items = req if isinstance(req, list) else req.get("items", [])
    normal_role_sync = None if isinstance(req, list) else req.get("normal_role_sync")
    if not isinstance(items, list):
        return get_error_argument_result("items must be a list")
    if normal_role_sync is not None and not isinstance(normal_role_sync, dict):
        return get_error_argument_result("normal_role_sync must be an object")
    try:
        success, result = dataset_api_service.update_dataset_acl(dataset_id, tenant_id, items, normal_role_sync)
        if success:
            return get_result(data=result)
        if isinstance(result, dict):
            return construct_json_result(
                code=RetCode.DATA_ERROR,
                message=result.get("message") or "无法保存知识库分享权限",
                data=result,
            )
        return get_error_data_result(message=result)
    except ValueError as e:
        return get_error_argument_result(str(e))
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/normal-role-sync/preview", methods=["POST"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
async def preview_normal_role_sync(tenant_id, dataset_id):
    req = await request.get_json() or {}
    items = req.get("items", [])
    if not isinstance(items, list):
        return get_error_argument_result("items must be a list")
    try:
        success, result = dataset_api_service.preview_normal_role_sync(dataset_id, tenant_id, items)
        if success:
            return get_result(data=result)
        return get_error_data_result(message=result)
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/normal-role-sync", methods=["GET"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
def get_normal_role_sync_status(tenant_id, dataset_id):
    try:
        success, result = dataset_api_service.get_normal_role_sync_status(dataset_id, tenant_id)
        if success:
            return get_result(data=result)
        return get_error_data_result(message=result)
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/normal-role-sync", methods=["POST"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
async def start_normal_role_sync(tenant_id, dataset_id):
    config = await request.get_json() or {}
    if not isinstance(config, dict):
        return get_error_argument_result("normal role sync config must be an object")
    try:
        success, result = dataset_api_service.start_normal_role_sync(dataset_id, tenant_id, config)
        if success:
            return get_result(data=result)
        return get_error_data_result(message=result)
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/ingestions/summary", methods=["GET"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
def get_ingestion_summary(tenant_id, dataset_id):
    try:
        success, result = dataset_api_service.get_ingestion_summary(dataset_id, tenant_id)
        if success:
            return get_result(data=result)
        else:
            return get_error_data_result(message=result)
    except ValueError as e:
        return get_error_argument_result(str(e))
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/tags", methods=["GET"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
def list_tags(tenant_id, dataset_id):
    try:
        success, result = dataset_api_service.list_tags(dataset_id, tenant_id)
        if success:
            return get_result(data=result)
        else:
            return get_error_data_result(message=result)
    except ValueError as e:
        return get_error_argument_result(str(e))
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/tags", methods=["DELETE"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
async def delete_tags(tenant_id, dataset_id):
    req = await request.get_json()
    if not req or "tags" not in req:
        return get_error_data_result(message="Lack of tags in request body")
    if not isinstance(req["tags"], list) or not all(isinstance(t, str) for t in req["tags"]):
        return get_error_argument_result("tags must be a list of strings")

    try:
        success, result = dataset_api_service.delete_tags(dataset_id, tenant_id, req["tags"])
        if success:
            return get_result(data=result)
        else:
            return get_error_data_result(message=result)
    except ValueError as e:
        return get_error_argument_result(str(e))
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/tags", methods=["PUT"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
async def rename_tag(tenant_id, dataset_id):
    req = await request.get_json()
    if not req or "from_tag" not in req or "to_tag" not in req:
        return get_error_data_result(message="Lack of from_tag or to_tag in request body")
    if not isinstance(req["from_tag"], str) or not isinstance(req["to_tag"], str):
        return get_error_argument_result("from_tag and to_tag must be strings")

    if not req["from_tag"].strip() or not req["to_tag"].strip():
        return get_error_argument_result("from_tag and to_tag must not be empty")

    try:
        success, result = dataset_api_service.rename_tag(dataset_id, tenant_id, req["from_tag"], req["to_tag"])
        if success:
            return get_result(data=result)
        else:
            return get_error_data_result(message=result)
    except ValueError as e:
        return get_error_argument_result(str(e))
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/search", methods=["POST"])  # noqa: F821
@login_required(integration_errors=True)
@add_tenant_id_to_kwargs
async def search_datasets(tenant_id):
    """Production retrieval across the caller's accessible dataset intersection.

    POST /api/v1/datasets/search
    JSON body: {"dataset_ids": list[str] (required), "question": str (required), "doc_ids": list[str], "top_k": int, "page": int, "size": int,
               "similarity_threshold": float, "vector_similarity_weight": float, "use_kg": bool,
               "cross_languages": list[str], "keyword": bool, "meta_data_filter": dict, "debug": bool}
    Success: {"code": 0, "data": {"chunks": [...], "total": int, "doc_aggs": [...], "labels": [...], "access": {...}}}
    Inaccessible datasets are filtered; an empty intersection returns NO_ACCESSIBLE_DATASET.
    """
    req, err = await validate_and_parse_json_request(request, SearchDatasetsReq)
    if err is not None:
        return _retrieval_error(40001, "INVALID_REQUEST", err, 400, False)
    request_id = _retrieval_request_id()
    req["_usage_source"] = "knowledge_search"
    req["_usage_request_id"] = request_id
    try:
        success, result = await dataset_api_service.search_datasets(tenant_id, req)
        if success:
            return _retrieval_success(result)
        return _retrieval_service_error(result)
    except Exception as e:
        await KnowledgebaseUsageService.safe_record_retrieval(
            kb_ids=req.get("dataset_ids") or [],
            caller_user_id=tenant_id,
            query_text=req.get("question") or "",
            result=None,
            source="knowledge_search",
            status="failed",
            error_message=str(e),
            request_id=request_id,
        )
        logging.exception("Multi-dataset retrieval failed: request_id=%s", request_id)
        return _retrieval_exception_error(e, request_id=request_id)


@manager.route("/datasets/<dataset_id>/search", methods=["POST"])  # noqa: F821
@login_required(integration_errors=True)
@add_tenant_id_to_kwargs
async def search(tenant_id, dataset_id):
    """Search within one accessible dataset using the production retrieval contract.

    POST /api/v1/datasets/<dataset_id>/search
    JSON body: {"question": str (required), "doc_ids": list[str], "top_k": int, "page": int, "size": int,
               "similarity_threshold": float, "vector_similarity_weight": float, "use_kg": bool,
               "cross_languages": list[str], "keyword": bool, "meta_data_filter": dict}
    Success: {"code": 0, "data": {"chunks": [...], "total": int, "labels": [...]}}
    Errors: ARGUMENT_ERROR (101) for invalid payload; DATA_ERROR (102) for access denied or internal errors.
    """
    req, err = await validate_and_parse_json_request(request, SearchDatasetReq)
    if err is not None:
        return _retrieval_error(40001, "INVALID_REQUEST", err, 400, False)
    req['dataset_ids'] = [dataset_id]
    request_id = _retrieval_request_id()
    req["_usage_source"] = "retrieval_test"
    req["_usage_request_id"] = request_id
    try:
        success, result = await dataset_api_service.search_datasets(tenant_id, req)
        if success:
            return _retrieval_success(result)
        return _retrieval_service_error(result)
    except Exception as e:
        await KnowledgebaseUsageService.safe_record_retrieval(
            kb_ids=[dataset_id],
            caller_user_id=tenant_id,
            query_text=req.get("question") or "",
            result=None,
            source="retrieval_test",
            status="failed",
            error_message=str(e),
            request_id=request_id,
        )
        logging.exception("Single-dataset retrieval failed: request_id=%s", request_id)
        return _retrieval_exception_error(e, request_id=request_id)


@manager.route("/datasets/<dataset_id>/graph", methods=["GET"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
async def get_knowledge_graph(tenant_id, dataset_id):
    """Get the knowledge graph of a dataset.

    GET /api/v1/datasets/<dataset_id>/graph
    Query params: optional filter params.
    Success: {"code": 0, "data": {...}}
    Errors: AUTHENTICATION_ERROR for access denied; DATA_ERROR for internal errors.
    """
    try:
        success, result = await dataset_api_service.get_knowledge_graph(dataset_id, tenant_id)
        if success:
            return get_result(data=result)
        else:
            return get_result(data=False, message=result, code=RetCode.AUTHENTICATION_ERROR)
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/index", methods=["POST"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
async def run_index(tenant_id, dataset_id):
    index_type = request.args.get("type", "")
    index_type = index_type.lower()
    try:
        success, result = dataset_api_service.run_index(dataset_id, tenant_id, index_type)
        if success:
            return get_result(data=result)
        else:
            return get_error_data_result(message=result)
    except ValueError as e:
        return get_error_argument_result(str(e))
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/index", methods=["GET"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
def trace_index(tenant_id, dataset_id):
    index_type = request.args.get("type", "")
    index_type = index_type.lower()
    try:
        success, result = dataset_api_service.trace_index(dataset_id, tenant_id, index_type)
        if success:
            return get_result(data=result)
        else:
            return get_error_data_result(message=result)
    except ValueError as e:
        return get_error_argument_result(str(e))
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/<index_type>", methods=["DELETE"])  # noqa: F821
@manager.route("/datasets/<dataset_id>/index", methods=["DELETE"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
def delete_index(tenant_id, dataset_id, index_type=None):
    index_type = (index_type or request.args.get("type", "")).lower()
    if index_type not in dataset_api_service._VALID_INDEX_TYPES:
        return get_error_argument_result(f"Invalid index type '{index_type}'")
    # `wipe` controls whether the persisted index artefacts (graph rows /
    # raptor summaries) are removed. Default true preserves historical
    # behaviour; pass wipe=false to cancel the running task while keeping
    # prior progress so it can be resumed later.
    wipe_arg = (request.args.get("wipe", "true") or "true").strip().lower()
    wipe = wipe_arg not in ("false", "0", "no", "off")
    try:
        success, result = dataset_api_service.delete_index(dataset_id, tenant_id, index_type, wipe=wipe)
        if success:
            return get_result(data=result)
        else:
            return get_error_data_result(message=result)
    except ValueError as e:
        return get_error_argument_result(str(e))
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/embedding", methods=["POST"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
async def run_embedding(tenant_id, dataset_id):
    try:
        success, result = dataset_api_service.run_embedding(dataset_id, tenant_id)
        if success:
            return get_result(data=result)
        else:
            return get_error_data_result(message=result)
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/embedding/check", methods=["POST"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
async def check_embedding(tenant_id, dataset_id):
    try:
        req = await request.get_json()
        if not req or not req.get("embd_id"):
            return get_error_data_result(message="`embd_id` is required.")
        status, result = dataset_api_service.check_embedding(dataset_id, tenant_id, req)
        if status is True:
            return get_result(data=result)
        elif status == "not_effective":
            return get_json_result(code=result["code"], message=result["message"], data=result["data"])
        else:
            return get_error_data_result(message=result)
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/ingestions", methods=["GET"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
def list_ingestion_logs(tenant_id, dataset_id):
    try:
        page = int(request.args.get("page", 0))
        page_size = validate_rest_api_page_size(int(request.args.get("page_size", 0)))
        orderby = request.args.get("orderby", "create_time")
        desc = request.args.get("desc", "true").lower() != "false"
        operation_status = request.args.getlist("operation_status")
        create_date_from = request.args.get("create_date_from", None)
        create_date_to = request.args.get("create_date_to", None)
        log_type = request.args.get("log_type", "dataset")
        keywords = request.args.get("keywords", None)
        success, result = dataset_api_service.list_ingestion_logs(dataset_id, tenant_id, page, page_size, orderby, desc, operation_status, create_date_from, create_date_to, log_type, keywords)
        if success:
            return get_result(data=result)
        else:
            return get_error_data_result(message=result)
    except ValueError as e:
        return get_error_argument_result(str(e))
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/ingestions/<log_id>", methods=["GET"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
def get_ingestion_log(tenant_id, dataset_id, log_id):
    try:
        success, result = dataset_api_service.get_ingestion_log(dataset_id, tenant_id, log_id)
        if success:
            return get_result(data=result)
        else:
            return get_error_data_result(message=result)
    except ValueError as e:
        return get_error_argument_result(str(e))
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/metadata/config", methods=["GET"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
def get_auto_metadata(tenant_id, dataset_id):
    """
    Get auto-metadata configuration for a dataset.
    ---
    tags:
      - Datasets
    security:
      - ApiKeyAuth: []
    parameters:
      - in: path
        name: dataset_id
        type: string
        required: true
        description: ID of the dataset.
      - in: header
        name: Authorization
        type: string
        required: true
        description: Bearer token for authentication.
    responses:
      200:
        description: Successful operation.
        schema:
          type: object
    """
    try:
        success, result = dataset_api_service.get_auto_metadata(dataset_id, tenant_id)
        if success:
            return get_result(data=result)
        else:
            return get_error_data_result(message=result)
    except ValueError as e:
        return get_error_argument_result(str(e))
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/datasets/<dataset_id>/metadata/config", methods=["PUT"])  # noqa: F821
@login_required
@add_tenant_id_to_kwargs
async def update_auto_metadata(tenant_id, dataset_id):
    """
    Update auto-metadata configuration for a dataset.
    ---
    tags:
      - Datasets
    security:
      - ApiKeyAuth: []
    parameters:
      - in: path
        name: dataset_id
        type: string
        required: true
        description: ID of the dataset.
      - in: header
        name: Authorization
        type: string
        required: true
        description: Bearer token for authentication.
      - in: body
        name: body
        description: Auto-metadata configuration.
        required: true
        schema:
          type: object
    responses:
      200:
        description: Successful operation.
        schema:
          type: object
    """
    from api.utils.validation_utils import AutoMetadataConfig

    cfg, err = await validate_and_parse_json_request(request, AutoMetadataConfig)
    if err is not None:
        return get_error_argument_result(err)

    try:
        success, result = await dataset_api_service.update_auto_metadata(dataset_id, tenant_id, cfg)
        if success:
            return get_result(data=result)
        else:
            return get_error_data_result(message=result)
    except ValueError as e:
        return get_error_argument_result(str(e))
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")
