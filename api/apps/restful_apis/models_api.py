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
import logging

from quart import g, request

from api.apps import current_user, login_required
from api.apps.services import dataset_api_service, model_catalog_service, model_config_service
from api.utils.api_utils import (
    get_error_argument_result,
    get_error_data_result,
    get_error_permission_result,
    get_result,
)


def _current_ruoyi_token():
    token = getattr(g, "ruoyi_token", None)
    if token:
        return token
    authorization = request.headers.get("Authorization", "")
    if authorization[:7].lower() == "bearer ":
        return authorization[7:].strip()
    return ""


@manager.route("/models", methods=["GET"])  # noqa: F821
@login_required
def get_added_models():
    """
    List tenant all added models.
    ---
    tags:
      - Models
    security:
      - ApiKeyAuth: []
    parameters:
      - in: header
        name: Authorization
        type: string
        required: true
        description: Bearer token for authentication.
    responses:
      200:
        description: List of added models.
        schema:
          type: object
          properties:
            data:
              type: object
              properties:
                models:
                  type: array
                  items:
                    type: object
                    properties:
                      model_provider:
                        type: string
                      model_instance:
                        type: string
                      model_name:
                        type: string
                      model_type:
                        type: string
                      enable:
                        type: boolean
    """
    model_type_filter = request.args.get("type")
    scope = request.args.get("scope", model_config_service.SCOPE_EFFECTIVE)
    try:
        success, result = model_config_service.list_models_for_scope(current_user, scope, model_type_filter)
        if success:
            return get_result(data=result["models"])
        elif "permission" in str(result).lower():
            return get_error_permission_result(message=result)
        else:
            return get_error_data_result(message=result)
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/models/catalog", methods=["GET"])  # noqa: F821
@login_required
def get_model_catalog():
    """List models by ownership/share relationship without exposing credentials."""
    category = request.args.get("category", "created")
    keyword = request.args.get("keyword", "")
    try:
        success, result = model_catalog_service.list_model_catalog(current_user, category, keyword)
        if success:
            return get_result(data=result)
        if "permission" in str(result).lower() or "only admin" in str(result).lower():
            return get_error_permission_result(message=result)
        return get_error_argument_result(message=result)
    except Exception:
        logging.exception("Failed to list model catalog")
        return get_error_data_result(message="Internal server error")


@manager.route("/models/shares", methods=["PUT"])  # noqa: F821
@login_required
async def replace_model_shares():
    """Replace user recipients for one configured model."""
    data = await request.get_json()
    required = ("provider_id", "instance_id", "model_name")
    if not data or any(not data.get(field) for field in required):
        return get_error_argument_result(message="provider_id, instance_id and model_name are required")
    recipients = data.get("recipients") or []
    if not isinstance(recipients, list):
        return get_error_argument_result(message="recipients must be a list")
    try:
        success, result = model_catalog_service.replace_model_shares(
            current_user,
            data["provider_id"],
            data["instance_id"],
            data["model_name"],
            recipients,
            data.get("share_description", ""),
            _current_ruoyi_token(),
        )
        if success:
            return get_result(data=result)
        if "permission" in str(result).lower():
            return get_error_permission_result(message=result)
        return get_error_data_result(message=result)
    except Exception:
        logging.exception("Failed to update model shares")
        return get_error_data_result(message="Internal server error")


@manager.route("/models/share/departments", methods=["GET"])  # noqa: F821
@login_required
def list_model_share_departments():
    try:
        success, result = model_catalog_service.get_model_share_department_scope(
            current_user, _current_ruoyi_token()
        )
        if success:
            return get_result(data={"items": result.get("items") or []})
        return get_error_data_result(message=result)
    except Exception:
        logging.exception("Failed to list model share department scope")
        return get_error_data_result(message="Internal server error")


@manager.route("/models/share/options", methods=["GET"])  # noqa: F821
@login_required
def list_model_share_options():
    required = ("provider_id", "instance_id", "model_name")
    if any(not request.args.get(field) for field in required):
        return get_error_argument_result(
            message="provider_id, instance_id and model_name are required"
        )
    try:
        page = max(int(request.args.get("page", 1)), 1)
        page_size = min(max(int(request.args.get("page_size", 30)), 1), 100)
        success, scope = model_catalog_service.get_model_share_department_scope(
            current_user, _current_ruoyi_token()
        )
        if not success:
            return get_error_data_result(message=scope)
        requested_department_id = str(
            request.args.get("department_id", "") or ""
        ).strip()
        allowed_department_ids = set(scope.get("department_ids") or [])
        if (
            requested_department_id
            and requested_department_id not in allowed_department_ids
        ):
            return get_error_permission_result(
                message="Department is outside the model sharing scope"
            )
        effective_department_id = (
            requested_department_id or scope.get("department_id") or ""
        )
        success, result = dataset_api_service.get_share_options(
            _current_ruoyi_token(),
            "user",
            request.args.get("keyword", ""),
            page,
            page_size,
            department_id=effective_department_id,
        )
        if not success:
            return get_error_data_result(message=result)
        result = model_catalog_service.merge_model_share_admin_options(
            result,
            keyword=request.args.get("keyword", ""),
            page=page,
            ruoyi_token=_current_ruoyi_token(),
        )
        success, result = model_catalog_service.annotate_model_share_options(
            current_user,
            request.args["provider_id"],
            request.args["instance_id"],
            request.args["model_name"],
            result,
        )
        if success:
            return get_result(data=result)
        if "permission" in str(result).lower():
            return get_error_permission_result(message=result)
        return get_error_data_result(message=result)
    except ValueError as exc:
        return get_error_argument_result(message=str(exc))
    except Exception:
        logging.exception("Failed to list model share options")
        return get_error_data_result(message="Internal server error")


@manager.route("/models/unified", methods=["PATCH"])  # noqa: F821
@login_required
async def set_model_unified():
    """Mark or unmark one model as an admin-managed unified model candidate."""
    data = await request.get_json()
    required = ("provider_id", "instance_id", "model_name")
    if not data or any(not data.get(field) for field in required) or "enabled" not in data:
        return get_error_argument_result(message="provider_id, instance_id, model_name and enabled are required")
    try:
        success, result = model_catalog_service.set_model_unified(
            current_user,
            data["provider_id"],
            data["instance_id"],
            data["model_name"],
            data["enabled"],
        )
        if success:
            return get_result(data=result)
        if "permission" in str(result).lower():
            return get_error_permission_result(message=result)
        return get_error_data_result(message=result)
    except Exception:
        logging.exception("Failed to update unified model marker")
        return get_error_data_result(message="Internal server error")


@manager.route("/models/default", methods=["GET"])  # noqa: F821
@login_required
def get_default_models():
    """
    List tenant default models.
    ---
    tags:
      - Models
    security:
      - ApiKeyAuth: []
    parameters:
      - in: header
        name: Authorization
        type: string
        required: true
        description: Bearer token for authentication.
    responses:
      200:
        description: List of default models.
        schema:
          type: object
          properties:
            data:
              type: object
              properties:
                models:
                  type: array
                  items:
                    type: object
                    properties:
                      model_provider:
                        type: string
                      model_instance:
                        type: string
                      model_name:
                        type: string
                      model_type:
                        type: string
                      enable:
                        type: boolean
    """
    scope = request.args.get("scope", model_config_service.SCOPE_EFFECTIVE)
    try:
        success, result = model_config_service.list_default_models_for_scope(current_user, scope)
        if success:
            return get_result(data=result)
        elif "permission" in str(result).lower():
            return get_error_permission_result(message=result)
        else:
            return get_error_data_result(message=result)
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/models/default", methods=["PATCH"])  # noqa: F821
@login_required
async def set_default_models():
    """
    Set or clear a tenant default model.
    ---
    tags:
      - Models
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
        description: Model configuration.
        required: true
        schema:
          type: object
          required:
            - model_type
          properties:
            model_provider:
              type: string
              description: Provider name. Required when setting a model; omit to clear.
            model_instance:
              type: string
              description: Instance name. Required when setting a model; omit to clear.
            model_name:
              type: string
              description: Model name. Required when setting a model; omit to clear.
            model_type:
              type: string
              description: "Model type: chat, embedding, rerank, asr, vision, tts, ocr"
    responses:
      200:
        description: Default model updated.
        schema:
          type: object
    """
    data = await request.get_json()
    if not data or "model_type" not in data:
        return get_error_argument_result(message="model_type is required")

    model_provider = data.get("model_provider", "")
    model_instance = data.get("model_instance", "")
    model_name = data.get("model_name", "")
    model_type = data["model_type"]
    role = model_config_service.get_user_model_config_role(current_user)
    scope = request.args.get("scope") or data.get("scope") or model_config_service.default_write_scope(role)

    try:
        success, msg = model_config_service.set_default_model_for_scope(
            current_user, scope, model_provider, model_instance, model_name, model_type
        )
        if success:
            logging.info(f"success: {success}, msg: {msg}")
            return get_result(message=msg)
        elif "permission" in str(msg).lower():
            return get_error_permission_result(message=msg)
        else:
            return get_error_data_result(message=msg)
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/models/config", methods=["GET"])  # noqa: F821
@login_required
def get_model_config():
    """
    Get platform, personal, or effective model config.
    """
    scope = request.args.get("scope", model_config_service.SCOPE_EFFECTIVE)
    model_type_filter = request.args.get("type")
    try:
        success, result = model_config_service.get_model_config_for_scope(current_user, scope, model_type_filter)
        if success:
            return get_result(data=result)
        elif "permission" in str(result).lower():
            return get_error_permission_result(message=result)
        else:
            return get_error_data_result(message=result)
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/models/config", methods=["PUT"])  # noqa: F821
@login_required
async def set_platform_model_config():
    """
    Save platform model config. Only admin users are allowed.
    """
    scope = request.args.get("scope", model_config_service.SCOPE_PLATFORM)
    if scope != model_config_service.SCOPE_PLATFORM:
        return get_error_argument_result(message="only platform scope can be saved by this endpoint")

    data = await request.get_json()
    if data is None:
        return get_error_argument_result(message="request body is required")

    try:
        success, result = model_config_service.save_platform_config_from_payload(current_user, data)
        if success:
            return get_result(data=result)
        elif "permission" in str(result).lower():
            return get_error_permission_result(message=result)
        else:
            return get_error_data_result(message=result)
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")


@manager.route("/models/resolve", methods=["POST"])  # noqa: F821
@login_required
async def resolve_model_for_request():
    """
    Resolve which model should be used for a runtime request.
    """
    data = await request.get_json()
    if not data or "model_type" not in data:
        return get_error_argument_result(message="model_type is required")

    try:
        success, result = model_config_service.resolve_model_for_request(
            current_user,
            data["model_type"],
            data.get("model_id") or data.get("requested_model_id"),
        )
        if success:
            return get_result(data=result)
        elif "permission" in str(result).lower():
            return get_error_permission_result(message=result)
        else:
            return get_error_data_result(message=result)
    except Exception as e:
        logging.exception(e)
        return get_error_data_result(message="Internal server error")
