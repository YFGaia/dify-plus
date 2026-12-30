"""Recheck trusted interactive identities before dispatch, queue consumption and delivery."""

from dataclasses import dataclass

from sqlalchemy.orm import Session

from core.app.entities.app_invoke_entities import InvokeFrom
from models.account import Account
from models.model import App, EndUser
from repositories.resource_access_extend import app_access_allowed


@dataclass(frozen=True, slots=True)
class ExecutionAccess:
    """Capture IDs while the request session is live. Never use the payer as the caller."""

    tenant_id: str
    app_id: str
    source: InvokeFrom
    actor: str | None
    web_end_user_id: str | None = None

    @classmethod
    def resolve(
        cls,
        app: App,
        user: Account | EndUser,
        source: InvokeFrom,
        web_account_id: str | None,
    ) -> "ExecutionAccess":
        actor = None
        if isinstance(user, Account) and source in {InvokeFrom.EXPLORE, InvokeFrom.DEBUGGER}:
            actor = user.id
        elif (
            isinstance(user, EndUser)
            and source == InvokeFrom.WEB_APP
            and (user.tenant_id, user.app_id) == (app.tenant_id, app.id)
            and user.account_id == web_account_id
        ):
            actor = web_account_id
        return cls(app.tenant_id, app.id, source, actor, user.id if source == InvokeFrom.WEB_APP else None)

    def allowed(self, session: Session) -> bool:
        """Only a matching browser account can use a restricted WebApp."""
        return app_access_allowed(
            session,
            tenant_id=self.tenant_id,
            app_id=self.app_id,
            account_id=None if self.source == InvokeFrom.WEB_APP and not self.web_end_user_id else self.actor,
            action="debug" if self.source == InvokeFrom.DEBUGGER else "use",
            require_current=True,
            web_end_user_id=self.web_end_user_id,
        )


def execution_allowed(
    session: Session,
    app: App,
    user: Account | EndUser,
    source: InvokeFrom,
    *,
    web_account_id: str | None = None,
) -> bool:
    """Check the current membership and policy without caching a grant across execution phases."""
    return ExecutionAccess.resolve(app, user, source, web_account_id).allowed(session)
