from __future__ import annotations

from datetime import datetime
from typing import Any

from peewee import IntegrityError, fn

from api.db.db_models import DB, UserFeedback, UserFeedbackMessage
from api.db.services.knowledgebase_service import KnowledgebaseService
from api.db.services.user_feedback_service import UserFeedbackService
from api.db.services.user_service import UserService
from common.misc_utils import get_uuid


TARGET_TYPES = {"knowledgebase", "agent", "other"}
CATEGORIES = {"issue", "suggestion", "content", "permission", "other"}
REPLY_STATUSES = {"pending_reply", "replied", "closed"}
PRIORITIES = {"low", "normal", "high", "urgent"}
FEEDBACK_REPLY_PERMISSION = "ragflow:feedbacker"


def _text(value: Any, *, field: str, max_length: int, required: bool = False) -> str:
    result = str(value or "").strip()
    if required and not result:
        raise ValueError(f"{field} is required")
    if len(result) > max_length:
        raise ValueError(f"{field} must not exceed {max_length} characters")
    return result


def _enum(value: Any, *, field: str, allowed: set[str]) -> str:
    result = str(value or "").strip().lower()
    if result not in allowed:
        raise ValueError(f"Invalid {field}")
    return result


def _user_name(user: Any) -> str:
    return str(
        getattr(user, "name", "")
        or getattr(user, "nickname", "")
        or getattr(user, "email", "")
        or ""
    )


def _datetime_text(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    return str(value or "")


def _is_admin(user: Any) -> bool:
    roles = {
        str(role).strip().lower()
        for role in (getattr(user, "ruoyi_roles", None) or [])
        if str(role).strip()
    }
    if bool(getattr(user, "is_superuser", False)) or "admin" in roles:
        return True
    return UserService.is_platform_admin(str(user.id))


def _can_manage_feedback(user: Any) -> bool:
    permissions = {
        str(permission).strip().lower()
        for permission in (getattr(user, "ruoyi_permissions", None) or [])
        if str(permission).strip()
    }
    if "*:*:*" in permissions or FEEDBACK_REPLY_PERMISSION in permissions:
        return True
    return _is_admin(user)


def _can_view(feedback: UserFeedback, user: Any) -> bool:
    return feedback.user_id == str(user.id) or _can_manage_feedback(user)


def _next_sequence(feedback_id: str) -> int:
    maximum = (
        UserFeedbackMessage.select(fn.MAX(UserFeedbackMessage.sequence))
        .where(UserFeedbackMessage.feedback_id == feedback_id)
        .scalar()
    )
    return int(maximum if maximum is not None else -1) + 1


def _restore_message_timestamp(
    message_id: str,
    *,
    create_time: Any,
    create_date: Any,
) -> None:
    if not create_time and not create_date:
        return
    values: dict[str, Any] = {}
    if create_time:
        values["create_time"] = create_time
        values["update_time"] = create_time
    if create_date:
        values["create_date"] = create_date
        values["update_date"] = create_date
    UserFeedbackMessage.update(values).where(UserFeedbackMessage.id == message_id).execute()


def _insert_message(
    *,
    feedback_id: str,
    sender_id: str,
    sender_name: str,
    sender_role: str,
    content: str,
    read_at: datetime | None = None,
    sequence: int | None = None,
    create_time: Any = None,
    create_date: Any = None,
) -> UserFeedbackMessage:
    message_id = get_uuid()
    message = UserFeedbackMessage.create(
        id=message_id,
        feedback_id=feedback_id,
        sequence=_next_sequence(feedback_id) if sequence is None else sequence,
        sender_id=sender_id or "system",
        sender_name=sender_name or "",
        sender_role=sender_role,
        content=content,
        read_at=read_at,
    )
    _restore_message_timestamp(
        message_id,
        create_time=create_time,
        create_date=create_date,
    )
    return UserFeedbackMessage.get_by_id(message.id)


def _ensure_legacy_messages(feedback: UserFeedback) -> None:
    if (
        UserFeedbackMessage.select()
        .where(UserFeedbackMessage.feedback_id == feedback.id)
        .exists()
    ):
        return

    try:
        with DB.atomic():
            if (
                UserFeedbackMessage.select()
                .where(UserFeedbackMessage.feedback_id == feedback.id)
                .exists()
            ):
                return
            initial_read_at = (
                feedback.handled_at or feedback.update_date
                if feedback.admin_reply
                else None
            )
            _insert_message(
                feedback_id=feedback.id,
                sequence=0,
                sender_id=feedback.user_id,
                sender_name=feedback.user_name or "",
                sender_role="user",
                content=feedback.content,
                read_at=initial_read_at,
                create_time=feedback.create_time,
                create_date=feedback.create_date,
            )
            if feedback.admin_reply:
                _insert_message(
                    feedback_id=feedback.id,
                    sequence=1,
                    sender_id=feedback.handler_id or "system",
                    sender_name=feedback.handler_name or "管理员",
                    sender_role="admin",
                    content=feedback.admin_reply,
                    create_time=feedback.update_time,
                    create_date=feedback.handled_at or feedback.update_date,
                )
    except IntegrityError:
        if (
            UserFeedbackMessage.select()
            .where(UserFeedbackMessage.feedback_id == feedback.id)
            .exists()
        ):
            return
        raise


def _message_rows(feedback: UserFeedback) -> list[UserFeedbackMessage]:
    _ensure_legacy_messages(feedback)
    return list(
        UserFeedbackMessage.select()
        .where(UserFeedbackMessage.feedback_id == feedback.id)
        .order_by(UserFeedbackMessage.sequence.asc())
    )


def serialize_message(message: UserFeedbackMessage) -> dict[str, Any]:
    return {
        "id": message.id,
        "feedback_id": message.feedback_id,
        "sequence": message.sequence,
        "sender_id": message.sender_id,
        "sender_name": message.sender_name or "",
        "sender_role": message.sender_role,
        "content": message.content,
        "read_at": _datetime_text(message.read_at),
        "create_time": message.create_time or 0,
        "create_date": _datetime_text(message.create_date),
    }


def _conversation_state(
    feedback: UserFeedback,
    user: Any,
) -> tuple[list[UserFeedbackMessage], str, int]:
    messages = _message_rows(feedback)
    if feedback.feedback_status == "closed":
        reply_status = "closed"
    else:
        reply_status = (
            "replied" if messages and messages[-1].sender_role == "admin" else "pending_reply"
        )
    incoming_role = "user" if _can_manage_feedback(user) else "admin"
    unread_count = sum(
        1
        for message in messages
        if message.sender_role == incoming_role and message.read_at is None
    )
    return messages, reply_status, unread_count


def serialize_feedback(
    feedback: UserFeedback,
    *,
    viewer: Any,
    include_messages: bool = False,
) -> dict[str, Any]:
    messages, reply_status, unread_count = _conversation_state(feedback, viewer)
    latest_admin_reply = next(
        (message.content for message in reversed(messages) if message.sender_role == "admin"),
        "",
    )
    is_owner = feedback.user_id == str(viewer.id)
    is_open = feedback.feedback_status != "closed"
    result = {
        "id": feedback.id,
        "user_id": feedback.user_id,
        "ruoyi_user_id": feedback.ruoyi_user_id or "",
        "user_name": feedback.user_name or "",
        "department_id": feedback.department_id or "",
        "department_name": feedback.department_name or "",
        "target_type": feedback.target_type,
        "target_id": feedback.target_id or "",
        "target_name": feedback.target_name or "",
        "category": feedback.category,
        "title": feedback.title,
        "content": feedback.content,
        "contact": feedback.contact or "",
        "source_path": feedback.source_path or "",
        "status": reply_status,
        "reply_status": reply_status,
        "priority": feedback.priority,
        "admin_reply": latest_admin_reply,
        "handler_id": feedback.handler_id or "",
        "handler_name": feedback.handler_name or "",
        "handled_at": _datetime_text(feedback.handled_at),
        "unread_count": unread_count,
        "message_count": len(messages),
        "can_reply": is_open and _can_view(feedback, viewer),
        "can_close": is_open and is_owner,
        "create_time": feedback.create_time or 0,
        "create_date": _datetime_text(feedback.create_date),
        "update_time": feedback.update_time or 0,
        "update_date": _datetime_text(feedback.update_date),
    }
    if include_messages:
        result["messages"] = [serialize_message(message) for message in messages]
    return result


def create_feedback(payload: dict[str, Any], user: Any) -> dict[str, Any]:
    target_type = _enum(payload.get("target_type"), field="target_type", allowed=TARGET_TYPES)
    category = _enum(payload.get("category"), field="category", allowed=CATEGORIES)
    target_id = _text(payload.get("target_id"), field="target_id", max_length=128)
    target_name = _text(payload.get("target_name"), field="target_name", max_length=256)

    if target_type == "knowledgebase":
        if not target_id:
            raise ValueError("target_id is required for knowledgebase feedback")
        if not KnowledgebaseService.accessible(target_id, str(user.id)):
            raise PermissionError("You cannot submit feedback for this knowledgebase")
        found, knowledgebase = KnowledgebaseService.get_by_id(target_id)
        if not found:
            raise ValueError("The selected knowledgebase does not exist")
        target_name = str(knowledgebase.name or "")
    elif target_type == "agent":
        if not target_id or not target_name:
            raise ValueError("A visible agent must be selected")
    else:
        target_id = ""
        target_name = ""

    feedback_id = get_uuid()
    content = _text(payload.get("content"), field="content", max_length=10000, required=True)
    UserFeedbackService.insert(
        id=feedback_id,
        user_id=str(user.id),
        ruoyi_user_id=str(getattr(user, "ruoyi_user_id", "") or "") or None,
        user_name=_user_name(user),
        department_id=str(getattr(user, "org_code", "") or "") or None,
        department_name=str(getattr(user, "org_name", "") or "") or None,
        target_type=target_type,
        target_id=target_id or None,
        target_name=target_name,
        category=category,
        title=_text(payload.get("title"), field="title", max_length=200, required=True),
        content=content,
        contact=_text(payload.get("contact"), field="contact", max_length=128) or None,
        source_path=_text(payload.get("source_path"), field="source_path", max_length=512) or None,
        feedback_status="pending",
        priority="normal",
    )
    _insert_message(
        feedback_id=feedback_id,
        sender_id=str(user.id),
        sender_name=_user_name(user),
        sender_role="user",
        content=content,
        sequence=0,
    )
    return serialize_feedback(
        UserFeedbackService.get(id=feedback_id),
        viewer=user,
        include_messages=True,
    )


def list_feedbacks(
    *,
    user: Any,
    admin_scope: bool,
    page: int = 1,
    page_size: int = 20,
    keyword: str = "",
    target_type: str = "",
    status: str = "",
    priority: str = "",
) -> dict[str, Any]:
    page = max(int(page or 1), 1)
    page_size = min(max(int(page_size or 20), 1), 100)
    query = UserFeedback.select()

    if admin_scope:
        if not _can_manage_feedback(user):
            raise PermissionError("Feedback reply permission is required")
    else:
        query = query.where(UserFeedback.user_id == str(user.id))

    keyword = str(keyword or "").strip()
    if keyword:
        pattern = f"%{keyword}%"
        query = query.where(
            (UserFeedback.title ** pattern)
            | (UserFeedback.content ** pattern)
            | (UserFeedback.user_name ** pattern)
            | (UserFeedback.target_name ** pattern)
        )
    if target_type:
        query = query.where(
            UserFeedback.target_type
            == _enum(target_type, field="target_type", allowed=TARGET_TYPES)
        )
    if priority:
        query = query.where(
            UserFeedback.priority
            == _enum(priority, field="priority", allowed=PRIORITIES)
        )

    rows = query.order_by(UserFeedback.create_time.desc())
    normalized_status = (
        _enum(status, field="status", allowed=REPLY_STATUSES) if status else ""
    )
    if normalized_status:
        serialized = [serialize_feedback(row, viewer=user) for row in rows]
        serialized = [item for item in serialized if item["status"] == normalized_status]
        total = len(serialized)
        start = (page - 1) * page_size
        items = serialized[start : start + page_size]
    else:
        total = rows.count()
        items = [
            serialize_feedback(row, viewer=user)
            for row in rows.paginate(page, page_size)
        ]

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "status_counts": {},
    }


def get_feedback(feedback_id: str, user: Any) -> dict[str, Any] | None:
    feedback = UserFeedbackService.get_or_none(id=feedback_id)
    if not feedback:
        return None
    if not _can_view(feedback, user):
        raise PermissionError("You cannot view this feedback")
    return serialize_feedback(feedback, viewer=user, include_messages=True)


def mark_feedback_read(feedback_id: str, user: Any) -> dict[str, Any] | None:
    feedback = UserFeedbackService.get_or_none(id=feedback_id)
    if not feedback:
        return None
    if not _can_view(feedback, user):
        raise PermissionError("You cannot view this feedback")
    _ensure_legacy_messages(feedback)
    incoming_role = "user" if _can_manage_feedback(user) else "admin"
    UserFeedbackMessage.update(read_at=datetime.now()).where(
        (UserFeedbackMessage.feedback_id == feedback_id)
        & (UserFeedbackMessage.sender_role == incoming_role)
        & UserFeedbackMessage.read_at.is_null(True)
    ).execute()
    return serialize_feedback(feedback, viewer=user, include_messages=True)


def reply_to_feedback(
    feedback_id: str,
    payload: dict[str, Any],
    user: Any,
) -> dict[str, Any] | None:
    feedback = UserFeedbackService.get_or_none(id=feedback_id)
    if not feedback:
        return None
    is_replier = _can_manage_feedback(user)
    is_owner = feedback.user_id == str(user.id)
    if not is_replier and not is_owner:
        raise PermissionError("You cannot reply to this feedback")
    if feedback.feedback_status == "closed":
        raise ValueError("Closed feedback cannot receive new replies")

    content = _text(payload.get("content"), field="content", max_length=10000, required=True)
    sender_role = "admin" if is_replier else "user"
    _ensure_legacy_messages(feedback)
    _insert_message(
        feedback_id=feedback.id,
        sender_id=str(user.id),
        sender_name=_user_name(user),
        sender_role=sender_role,
        content=content,
    )
    values: dict[str, Any] = {"feedback_status": "pending"}
    if is_replier:
        values.update(
            admin_reply=content,
            handler_id=str(user.id),
            handler_name=_user_name(user),
            handled_at=datetime.now(),
        )
    UserFeedbackService.update_by_id(feedback.id, values)
    return serialize_feedback(
        UserFeedbackService.get(id=feedback.id),
        viewer=user,
        include_messages=True,
    )


def close_feedback(feedback_id: str, user: Any) -> dict[str, Any] | None:
    feedback = UserFeedbackService.get_or_none(id=feedback_id)
    if not feedback:
        return None
    if feedback.user_id != str(user.id):
        raise PermissionError("Only the feedback initiator can close it")
    if feedback.feedback_status != "closed":
        UserFeedbackService.update_by_id(
            feedback.id,
            {"feedback_status": "closed", "handled_at": datetime.now()},
        )
    return serialize_feedback(
        UserFeedbackService.get(id=feedback.id),
        viewer=user,
        include_messages=True,
    )


def get_feedback_summary(user: Any) -> dict[str, int]:
    can_manage = _can_manage_feedback(user)
    feedbacks = UserFeedback.select().where(
        (UserFeedback.feedback_status != "closed")
        & UserFeedback.id.not_in(
            UserFeedbackMessage.select(UserFeedbackMessage.feedback_id)
        )
    )
    if not can_manage:
        feedbacks = feedbacks.where(UserFeedback.user_id == str(user.id))
    for feedback in feedbacks:
        _ensure_legacy_messages(feedback)

    incoming_role = "user" if can_manage else "admin"
    unread_query = (
        UserFeedbackMessage.select(UserFeedbackMessage.feedback_id)
        .join(UserFeedback, on=(UserFeedbackMessage.feedback_id == UserFeedback.id))
        .where(
            (UserFeedback.feedback_status != "closed")
            & (UserFeedbackMessage.sender_role == incoming_role)
            & UserFeedbackMessage.read_at.is_null(True)
        )
    )
    if not can_manage:
        unread_query = unread_query.where(UserFeedback.user_id == str(user.id))
    unread_feedback_count = unread_query.distinct().count()
    return {
        "pending_count": unread_feedback_count if can_manage else 0,
        "replied_count": 0 if can_manage else unread_feedback_count,
    }


def update_feedback(
    feedback_id: str,
    payload: dict[str, Any],
    user: Any,
) -> dict[str, Any] | None:
    """Compatibility wrapper for clients using the former single-reply endpoint."""

    if not _can_manage_feedback(user):
        raise PermissionError("Feedback reply permission is required")
    content = _text(payload.get("admin_reply"), field="admin_reply", max_length=10000)
    if not content:
        raise ValueError("A reply is required")
    return reply_to_feedback(feedback_id, {"content": content}, user)
