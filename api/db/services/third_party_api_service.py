from api.db.db_models import ThirdPartyApiApplication, ThirdPartyApiAuditLog
from api.db.services.common_service import CommonService


class ThirdPartyApiApplicationService(CommonService):
    model = ThirdPartyApiApplication


class ThirdPartyApiAuditLogService(CommonService):
    model = ThirdPartyApiAuditLog
