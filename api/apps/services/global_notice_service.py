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
from datetime import datetime
from typing import Any, Mapping

import requests

from api.apps.services.ruoyi_auth_service import (
    RuoyiAuthError,
    get_ruoyi_auth_config,
    strip_bearer_prefix,
)
from rag.utils.redis_conn import REDIS_CONN


NOTICE_CACHE_KEY_PREFIX = "ragflow:ruoyi:active_notices:v2"
NOTICE_CACHE_TTL_SECONDS = 60
NOTICE_QUERY_PAGE_SIZE = 100
NOTICE_TYPES = ("1", "2")


def _payload_rows(payload: Any) -> list[Any]:
    if not isinstance(payload, Mapping):
        return []
    rows = payload.get("rows")
    if isinstance(rows, list):
        return rows
    data = payload.get("data")
    if isinstance(data, list):
        return data
    if isinstance(data, Mapping) and isinstance(data.get("rows"), list):
        return data["rows"]
    return []


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _parse_local_datetime(value: Any) -> datetime | None:
    text = _text(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def _is_active(row: Mapping[str, Any], now: datetime) -> bool:
    if _text(row.get("status")) not in {"", "0"}:
        return False
    start = _parse_local_datetime(row.get("noticeStartTime") or row.get("startTime"))
    end = _parse_local_datetime(row.get("noticeEndTime") or row.get("endTime"))
    return (start is None or start <= now) and (end is None or now <= end)


def _normalize_notice(row: Mapping[str, Any]) -> dict[str, Any] | None:
    notice_id = _text(row.get("noticeId") or row.get("id"))
    title = _text(row.get("noticeTitle") or row.get("title"))
    if not notice_id or not title:
        return None
    notice_type = _text(row.get("noticeType") or row.get("type")) or "2"
    return {
        "id": notice_id,
        "title": title,
        "content": _text(row.get("noticeContent") or row.get("content")),
        "type": notice_type,
        "severity": "important" if notice_type == "1" else "normal",
        "start_time": _text(row.get("noticeStartTime") or row.get("startTime")),
        "end_time": _text(row.get("noticeEndTime") or row.get("endTime")),
        "published_at": _text(row.get("createTime") or row.get("publishedAt")),
    }


def normalize_active_notices(payload: Any, *, now: datetime | None = None) -> list[dict[str, Any]]:
    current_time = now or datetime.now()
    notices = []
    for row in _payload_rows(payload):
        if not isinstance(row, Mapping) or not _is_active(row, current_time):
            continue
        notice = _normalize_notice(row)
        if notice:
            notices.append(notice)
    return notices


class RuoyiNoticeClient:
    def __init__(self, *, base_url: str = "", timeout: float = 5, session=None):
        self.base_url = (base_url or "").rstrip("/")
        self.timeout = timeout
        self.session = session or requests

    @classmethod
    def from_settings(cls):
        config = get_ruoyi_auth_config()
        return cls(base_url=config["base_url"], timeout=config["timeout"])

    def _query_visible_by_type(self, token: str, notice_type: str) -> Mapping[str, Any]:
        if not self.base_url:
            raise RuoyiAuthError("RuoYi gateway base_url is not configured")
        response = self.session.post(
            f"{self.base_url}/system/notice/query",
            headers={"Authorization": f"Bearer {strip_bearer_prefix(token)}"},
            json={
                "pageNum": 1,
                "pageSize": NOTICE_QUERY_PAGE_SIZE,
                "status": "0",
                "noticeType": notice_type,
            },
            timeout=self.timeout,
        )
        if response.status_code < 200 or response.status_code >= 300:
            raise RuoyiAuthError(
                f"RuoYi notice request failed with HTTP {response.status_code}: {response.text}"
            )
        try:
            payload = response.json()
        except Exception as exc:
            raise RuoyiAuthError("RuoYi notice response is not valid JSON") from exc
        if not isinstance(payload, Mapping):
            raise RuoyiAuthError("RuoYi notice response must be a JSON object")
        if payload.get("code") not in (None, 0, 200):
            raise RuoyiAuthError(
                _text(payload.get("msg") or payload.get("message"))
                or "RuoYi notice query failed"
            )
        return payload

    def query_visible(self, token: str) -> Mapping[str, Any]:
        rows = []
        for notice_type in NOTICE_TYPES:
            rows.extend(_payload_rows(self._query_visible_by_type(token, notice_type)))
        return {"code": 200, "rows": rows}


def _cache_key(user_id: str) -> str:
    return f"{NOTICE_CACHE_KEY_PREFIX}:{user_id}"


def _load_cache(user_id: str) -> list[dict[str, Any]] | None:
    raw = REDIS_CONN.get(_cache_key(user_id))
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, list) else None


def list_active_notices(
    token: str,
    user_id: str,
    *,
    client: RuoyiNoticeClient | None = None,
) -> list[dict[str, Any]]:
    user_id = _text(user_id)
    cached = _load_cache(user_id) if user_id else None
    if cached is not None:
        return cached

    payload = (client or RuoyiNoticeClient.from_settings()).query_visible(token)
    notices = normalize_active_notices(payload)
    if user_id:
        REDIS_CONN.set_obj(
            _cache_key(user_id),
            notices,
            NOTICE_CACHE_TTL_SECONDS,
        )
    return notices
