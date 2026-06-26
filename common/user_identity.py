import re
from typing import Any, Mapping


INTERNAL_EMAIL_DOMAIN = "idcard.local"


def normalize_id_card(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).upper()


def build_internal_email(id_card: str) -> str:
    local_part = re.sub(r"[^a-z0-9_.-]+", "", normalize_id_card(id_card).lower())
    return f"{local_part}@{INTERNAL_EMAIL_DOMAIN}"


def pick_user_identity(payload: Mapping[str, Any]) -> dict[str, str]:
    def get_value(*keys: str) -> str:
        for key in keys:
            value = payload.get(key)
            if value is not None:
                return str(value).strip()
        return ""

    return {
        "id_card": normalize_id_card(get_value("idCard", "id_card")),
        "name": get_value("name", "nickname"),
        "org_code": get_value("orgCode", "org_code"),
        "jh": get_value("jh"),
        "phone": get_value("phone"),
    }
