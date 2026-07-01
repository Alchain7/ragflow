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
from typing import Any, Mapping

import requests

from api.apps.services.ruoyi_auth_service import RuoyiAuthError, get_ruoyi_auth_config, strip_bearer_prefix
from rag.utils.redis_conn import REDIS_CONN


RAGFLOW_KB_CATEGORY_DICT_TYPE = "ragflow_kb_category"

DEFAULT_KB_CATEGORIES = [
    {"label": "通识类", "value": "general", "sort": 1},
    {"label": "指挥决策类", "value": "command_decision", "sort": 2},
    {"label": "刑事侦查类", "value": "criminal_investigation", "sort": 3},
    {"label": "基础管控类", "value": "basic_control", "sort": 4},
    {"label": "执法监督类", "value": "law_supervision", "sort": 5},
    {"label": "民生服务类", "value": "public_service", "sort": 6},
    {"label": "交通管理类", "value": "traffic_management", "sort": 7},
]


def _dict_cache_key(dict_type: str) -> str:
    return f"sys_dict:{dict_type}"


def _extract_payload_list(payload: Any) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, Mapping):
        data = payload.get("data")
        if isinstance(data, list):
            return data
        rows = payload.get("rows")
        if isinstance(rows, list):
            return rows
        if isinstance(data, Mapping):
            rows = data.get("rows")
            if isinstance(rows, list):
                return rows
            nested_data = data.get("data")
            if isinstance(nested_data, list):
                return nested_data
    return []


def _normalize_dict_item(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, Mapping):
        return None
    label = str(item.get("dictLabel") or item.get("label") or item.get("name") or "").strip()
    value = str(item.get("dictValue") or item.get("value") or label).strip()
    if not label and not value:
        return None
    sort = item.get("dictSort", item.get("sort", 0))
    try:
        sort = int(sort)
    except Exception:
        sort = 0
    return {
        "label": label or value,
        "value": value or label,
        "sort": sort,
        "raw": dict(item),
    }


def _normalize_dict_items(items: list[Any]) -> list[dict[str, Any]]:
    normalized = [_normalize_dict_item(item) for item in items]
    normalized = [item for item in normalized if item]
    return sorted(normalized, key=lambda item: item.get("sort", 0))


def _load_dict_from_redis(dict_type: str) -> list[dict[str, Any]]:
    raw = REDIS_CONN.get(_dict_cache_key(dict_type))
    if not raw:
        return []
    try:
        payload = json.loads(raw)
    except Exception:
        logging.warning("RuoYi dict Redis value is not JSON: %s", dict_type)
        return []
    return _normalize_dict_items(_extract_payload_list(payload))


class RuoyiDirectoryClient:
    def __init__(self, *, base_url: str = "", timeout: float = 5, session=None):
        self.base_url = (base_url or "").rstrip("/")
        self.timeout = timeout
        self.session = session or requests

    @classmethod
    def from_settings(cls):
        config = get_ruoyi_auth_config()
        return cls(base_url=config["base_url"], timeout=config["timeout"])

    def _url(self, path: str) -> str:
        if not self.base_url:
            raise RuoyiAuthError("RuoYi gateway base_url is not configured")
        path = path if path.startswith("/") else f"/{path}"
        return f"{self.base_url}{path}"

    def get(self, path: str, token: str, params: dict[str, Any] | None = None) -> Mapping[str, Any]:
        response = self.session.get(
            self._url(path),
            headers={"Authorization": f"Bearer {strip_bearer_prefix(token)}"},
            params=params or {},
            timeout=self.timeout,
        )
        if response.status_code < 200 or response.status_code >= 300:
            raise RuoyiAuthError(f"RuoYi request failed with HTTP {response.status_code}: {response.text}")
        payload = response.json()
        if not isinstance(payload, Mapping):
            raise RuoyiAuthError("RuoYi response must be a JSON object")
        code = payload.get("code")
        if code is not None and code not in (0, 200):
            raise RuoyiAuthError(str(payload.get("msg") or payload.get("message") or "RuoYi request failed"))
        return payload

    def get_dict_data(self, dict_type: str, token: str) -> list[dict[str, Any]]:
        payload = self.get(f"/system/dict/data/type/{dict_type}", token)
        return _normalize_dict_items(_extract_payload_list(payload))

    def search_options(self, target_type: str, token: str, keyword: str = "", page: int = 1, page_size: int = 20) -> dict[str, Any]:
        target_type = (target_type or "").strip().lower()
        keyword = (keyword or "").strip()
        if target_type == "user":
            payload = self.get(
                "/system/user/list",
                token,
                {"pageNum": page, "pageSize": page_size, "userName": keyword, "nickName": keyword},
            )
            rows = _extract_payload_list(payload)
            items = [
                {
                    "type": "user",
                    "id": str(row.get("userId") or row.get("user_id") or ""),
                    "label": str(row.get("nickName") or row.get("userName") or row.get("user_id") or ""),
                    "description": str(row.get("userName") or ""),
                    "raw": dict(row),
                }
                for row in rows
                if isinstance(row, Mapping) and (row.get("userId") or row.get("user_id"))
            ]
        elif target_type == "role":
            payload = self.get("/system/role/list", token, {"pageNum": page, "pageSize": page_size, "roleName": keyword})
            rows = _extract_payload_list(payload)
            items = [
                {
                    "type": "role",
                    "id": str(row.get("roleKey") or row.get("roleId") or row.get("role_id") or ""),
                    "label": str(row.get("roleName") or row.get("roleKey") or ""),
                    "description": str(row.get("roleKey") or ""),
                    "raw": dict(row),
                }
                for row in rows
                if isinstance(row, Mapping) and (row.get("roleKey") or row.get("roleId") or row.get("role_id"))
            ]
        elif target_type == "dept":
            payload = self.get("/system/dept/list", token, {"deptName": keyword})
            rows = _extract_payload_list(payload)
            items = [
                {
                    "type": "dept",
                    "id": str(row.get("deptId") or row.get("dept_id") or ""),
                    "label": str(row.get("deptName") or row.get("dept_id") or ""),
                    "description": str(row.get("ancestors") or ""),
                    "raw": dict(row),
                }
                for row in rows
                if isinstance(row, Mapping) and (row.get("deptId") or row.get("dept_id"))
            ]
        else:
            raise ValueError("target_type must be one of user, role, dept")

        return {"items": items, "total": int(payload.get("total") or len(items))}


def list_knowledgebase_categories(token: str | None = None, *, client: RuoyiDirectoryClient | None = None) -> list[dict[str, Any]]:
    categories = _load_dict_from_redis(RAGFLOW_KB_CATEGORY_DICT_TYPE)
    if categories:
        return categories
    if token:
        try:
            categories = (client or RuoyiDirectoryClient.from_settings()).get_dict_data(RAGFLOW_KB_CATEGORY_DICT_TYPE, token)
            if categories:
                return categories
        except Exception as exc:
            logging.warning("Failed to load RuoYi dict %s: %s", RAGFLOW_KB_CATEGORY_DICT_TYPE, exc)
    return DEFAULT_KB_CATEGORIES


def search_share_options(target_type: str, token: str, keyword: str = "", page: int = 1, page_size: int = 20) -> dict[str, Any]:
    return RuoyiDirectoryClient.from_settings().search_options(target_type, token, keyword, page, page_size)
