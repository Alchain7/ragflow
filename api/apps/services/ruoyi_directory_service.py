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
RAGFLOW_KB_CATEGORY_CACHE_TTL_SECONDS = 300
RAGFLOW_DEPARTMENT_TREE_CACHE_KEY = "ragflow:ruoyi:department_tree:v1"
RAGFLOW_DEPARTMENT_TREE_CACHE_TTL_SECONDS = 300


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


def _clean_department_value(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _department_order(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _user_department_values(row: Mapping[str, Any]) -> tuple[str, str]:
    department = row.get("dept")
    if not isinstance(department, Mapping):
        department = {}
    department_id = _clean_department_value(
        row.get("deptId")
        or row.get("dept_id")
        or row.get("orgCode")
        or row.get("org_code")
        or department.get("deptId")
        or department.get("dept_id")
        or department.get("id")
    )
    department_name = _clean_department_value(
        row.get("deptName")
        or row.get("dept_name")
        or row.get("orgName")
        or row.get("org_name")
        or department.get("deptName")
        or department.get("dept_name")
        or department.get("name")
    )
    return department_id, department_name


def _normalize_department_tree(rows: list[Any]) -> list[dict[str, Any]]:
    nodes: dict[str, dict[str, Any]] = {}

    def visit(row: Any, parent_hint: str = "") -> None:
        if not isinstance(row, Mapping):
            return

        department_id = _clean_department_value(row.get("deptId") or row.get("dept_id") or row.get("id"))
        if not department_id:
            return
        parent_id = _clean_department_value(
            row.get("parentId")
            or row.get("parent_id")
            or parent_hint
        )
        raw = dict(row)
        children = raw.pop("children", None)
        nodes[department_id] = {
            "id": department_id,
            "label": _clean_department_value(
                row.get("deptName")
                or row.get("dept_name")
                or row.get("label")
                or department_id
            ),
            "parent_id": parent_id,
            "ancestors": _clean_department_value(row.get("ancestors")),
            "order": _department_order(row.get("orderNum") or row.get("order_num") or row.get("order")),
            "children": [],
            "raw": raw,
        }
        if isinstance(children, list):
            for child in children:
                visit(child, department_id)

    for row in rows:
        visit(row)

    roots: list[dict[str, Any]] = []
    for node in nodes.values():
        parent = nodes.get(node["parent_id"])
        if parent and parent["id"] != node["id"]:
            parent["children"].append(node)
        else:
            roots.append(node)

    def sort_tree(items: list[dict[str, Any]]) -> None:
        items.sort(key=lambda item: (item.get("order", 0), item.get("label", ""), item.get("id", "")))
        for item in items:
            sort_tree(item["children"])

    sort_tree(roots)
    return roots


def _load_department_tree_from_redis() -> list[dict[str, Any]]:
    raw = REDIS_CONN.get(RAGFLOW_DEPARTMENT_TREE_CACHE_KEY)
    if not raw:
        return []
    try:
        payload = json.loads(raw)
    except Exception:
        logging.warning("RuoYi department tree Redis value is not JSON")
        return []
    return payload if isinstance(payload, list) else []


def list_department_tree(
    token: str | None = None,
    *,
    client: "RuoyiDirectoryClient | None" = None,
) -> list[dict[str, Any]]:
    cached_tree = _load_department_tree_from_redis()
    if cached_tree:
        return cached_tree
    if not token:
        return []

    payload = (client or RuoyiDirectoryClient.from_settings()).get("/system/dept/list", token)
    tree = _normalize_department_tree(_extract_payload_list(payload))
    if tree:
        REDIS_CONN.set_obj(
            RAGFLOW_DEPARTMENT_TREE_CACHE_KEY,
            tree,
            RAGFLOW_DEPARTMENT_TREE_CACHE_TTL_SECONDS,
        )
    return tree


def list_department_ids(
    department_id: str,
    *,
    include_children: bool,
    token: str | None = None,
    client: "RuoyiDirectoryClient | None" = None,
) -> list[str]:
    department_id = _clean_department_value(department_id)
    if not department_id:
        return []
    if not include_children:
        return [department_id]

    result: list[str] = []

    def collect(node: Mapping[str, Any]) -> bool:
        node_id = _clean_department_value(node.get("id"))
        if node_id == department_id:
            stack = [node]
            while stack:
                current = stack.pop()
                current_id = _clean_department_value(current.get("id"))
                if current_id:
                    result.append(current_id)
                children = current.get("children")
                if isinstance(children, list):
                    stack.extend(reversed(children))
            return True
        children = node.get("children")
        return isinstance(children, list) and any(
            collect(child) for child in children if isinstance(child, Mapping)
        )

    for root in list_department_tree(token, client=client):
        if collect(root):
            break
    return list(dict.fromkeys(result)) or [department_id]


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

    def search_options(
        self,
        target_type: str,
        token: str,
        keyword: str = "",
        page: int = 1,
        page_size: int = 20,
        department_id: str = "",
        all_departments: bool = False,
    ) -> dict[str, Any]:
        target_type = (target_type or "").strip().lower()
        keyword = (keyword or "").strip()
        department_id = _clean_department_value(department_id)
        page = max(int(page or 1), 1)
        page_size = max(int(page_size or 20), 1)
        if target_type == "user":
            user_list_path = (
                "/system/user/knowledge-share/list"
                if all_departments
                else "/system/user/list"
            )
            base_params = {"pageNum": page, "pageSize": page_size}
            if department_id:
                base_params["deptId"] = department_id

            # RuoYi combines userName and nickName with AND. Query them
            # independently so one keyword can match either field.
            queries = [{**base_params, "userName": keyword}, {**base_params, "nickName": keyword}] if keyword else [base_params]
            payloads = [self.get(user_list_path, token, params) for params in queries]
            rows = []
            seen_user_ids: set[str] = set()
            for payload in payloads:
                for row in _extract_payload_list(payload):
                    if not isinstance(row, Mapping):
                        continue
                    user_id = str(row.get("userId") or row.get("user_id") or "").strip()
                    if not user_id or user_id in seen_user_ids:
                        continue
                    seen_user_ids.add(user_id)
                    rows.append(row)
            items = []
            for row in rows:
                if not isinstance(row, Mapping) or not (row.get("userId") or row.get("user_id")):
                    continue
                department_id, department_name = _user_department_values(row)
                items.append(
                    {
                        "type": "user",
                        "id": str(row.get("userId") or row.get("user_id") or ""),
                        "label": str(row.get("nickName") or row.get("userName") or row.get("user_id") or ""),
                        "description": str(row.get("userName") or ""),
                        "department_id": department_id,
                        "department_name": department_name,
                        "raw": dict(row),
                    }
                )
            totals = [int(payload.get("total") or 0) for payload in payloads]
            total = sum(totals) if keyword else (totals[0] if totals else len(items))
            has_more = any(page * page_size < item_total for item_total in totals)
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
            total = int(payload.get("total") or len(items))
            has_more = page * page_size < total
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
            total = int(payload.get("total") or len(items))
            has_more = False
        else:
            raise ValueError("target_type must be one of user, role, dept")

        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "has_more": has_more,
        }


def list_knowledgebase_categories(token: str | None = None, *, client: RuoyiDirectoryClient | None = None) -> list[dict[str, Any]]:
    categories = _load_dict_from_redis(RAGFLOW_KB_CATEGORY_DICT_TYPE)
    if categories:
        return categories
    if token:
        try:
            categories = (client or RuoyiDirectoryClient.from_settings()).get_dict_data(RAGFLOW_KB_CATEGORY_DICT_TYPE, token)
            if categories:
                REDIS_CONN.set_obj(
                    _dict_cache_key(RAGFLOW_KB_CATEGORY_DICT_TYPE),
                    categories,
                    RAGFLOW_KB_CATEGORY_CACHE_TTL_SECONDS,
                )
                return categories
        except Exception as exc:
            logging.warning("Failed to load RuoYi dict %s: %s", RAGFLOW_KB_CATEGORY_DICT_TYPE, exc)
    return []


def search_share_options(
    target_type: str,
    token: str,
    keyword: str = "",
    page: int = 1,
    page_size: int = 20,
    department_id: str = "",
    all_departments: bool = False,
) -> dict[str, Any]:
    return RuoyiDirectoryClient.from_settings().search_options(
        target_type,
        token,
        keyword,
        page,
        page_size,
        department_id,
        all_departments,
    )
