from api.db.db_models import UserFeedback, UserFeedbackMessage
from api.db.services.common_service import CommonService


class UserFeedbackService(CommonService):
    model = UserFeedback


class UserFeedbackMessageService(CommonService):
    model = UserFeedbackMessage
