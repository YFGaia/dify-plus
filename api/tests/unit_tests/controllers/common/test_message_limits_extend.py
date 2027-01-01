"""Secondary message generation must enforce the target's budget before model work."""

from inspect import unwrap
from uuid import uuid4

import pytest
from flask import Flask
from sqlalchemy.orm import Session

from controllers.common.errors import WorkspaceBudgetExceededError
from controllers.console.error_extend import AccountNoMoneyErrorExtend as ConsoleLimitError
from controllers.console.explore import message as explore
from controllers.web import message as web
from controllers.web.error_extend import AccountNoMoneyErrorExtend as WebLimitError
from extensions.ext_application_services import ApplicationServices
from machinery.context import RequestContext
from models.account_money_extend import AccountMoneyExtend
from models.model import AppMode
from models.model_extend import AppExtend
from services.installed_app_access_service import InstalledAppRef
from services.webapp_actor_extend import admitted_webapp_actor
from tests.helpers.unit.model_factories import make_app, make_end_user, make_tenant


@pytest.mark.parametrize("source", ["explore", "web"])
@pytest.mark.parametrize("mode", [AppMode.CHAT, AppMode.COMPLETION])
@pytest.mark.parametrize("personal", [False, True])
def test_secondary_message_limits(
    source: str,
    mode: AppMode,
    personal: bool,
    app: Flask,
    sqlite_session: Session,
    application_service_graph: ApplicationServices,
) -> None:
    app.extensions["application_services"] = application_service_graph
    owner = make_tenant(tenant_id="publisher")
    target = make_app(app_id="app", tenant_id=owner.id, mode=mode)
    context = RequestContext("request", None, "viewer", "consumer")
    if personal:
        sqlite_session.add(AccountMoneyExtend(account_id=context.account_id, total_quota=1, used_quota=1))
    else:
        owner.custom_config = '{"dify_plus_monthly_limit_usd":"0"}'
    sqlite_session.add_all(
        [owner, make_tenant(tenant_id="consumer"), AppExtend(app_id=target.id, webapp_auth_enabled=False)]
    )
    sqlite_session.commit()
    message_id = uuid4()
    user = make_end_user(app_id=target.id, tenant_id=target.tenant_id)

    def generate() -> None:
        if source == "explore":
            ref = InstalledAppRef("installed", target.id, context.active_workspace_id, target.tenant_id, mode)
            if mode == AppMode.COMPLETION:
                query = explore.MoreLikeThisQuery(response_mode="blocking")
                unwrap(explore.MessageMoreLikeThisApi.get)(
                    explore.MessageMoreLikeThisApi(), query, context, ref, message_id
                )
            else:
                unwrap(explore.MessageSuggestedQuestionApi.get)(
                    explore.MessageSuggestedQuestionApi(), context, ref, message_id
                )
        elif mode == AppMode.COMPLETION:
            payload = web.MessageMoreLikeThisQuery(response_mode="blocking")
            unwrap(web.MessageMoreLikeThisApi.get)(web.MessageMoreLikeThisApi(), payload, target, user, message_id)
        else:
            web.MessageSuggestedQuestionApi().get(target, user, message_id)

    personal_error = ConsoleLimitError if source == "explore" else WebLimitError
    with (
        app.test_request_context("/"),
        admitted_webapp_actor(target.id, user.id, context.account_id if personal and source == "web" else None),
        pytest.raises(personal_error if personal else WorkspaceBudgetExceededError),
    ):
        generate()
