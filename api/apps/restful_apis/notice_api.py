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

from quart import g

from api.apps import current_user, login_required
from api.apps.services.global_notice_service import list_active_notices
from api.apps.services.ruoyi_auth_service import strip_bearer_prefix
from api.utils.api_utils import get_json_result
from common.misc_utils import thread_pool_exec


@manager.route("/notices/active", methods=["GET"])  # noqa: F821
@login_required
async def active_notices():
    token = strip_bearer_prefix(getattr(g, "ruoyi_token", ""))
    if not token:
        return get_json_result(data=[])

    user_id = str(
        getattr(current_user, "ruoyi_user_id", "")
        or getattr(current_user, "id", "")
    ).strip()
    try:
        notices = await thread_pool_exec(list_active_notices, token, user_id)
    except Exception:
        logging.exception("Failed to load active RuoYi notices for user_id=%s", user_id)
        return get_json_result(data=[])
    return get_json_result(data=notices)
