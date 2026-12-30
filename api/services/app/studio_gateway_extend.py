"""Local restrictions supplement existing Studio admission. Unknown actions never grant access."""

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from core.db.session_factory import session_factory
from enums.creator import CreatorUserRole
from models.enums import WorkflowRunTriggeredFrom
from models.model import App
from models.workflow import WorkflowRun
from repositories.app.studio_access_extend import lock_studio_write
from repositories.resource_access_extend import app_access_allowed, app_is_restricted, app_restricted_actions
from services.errors.base import NoPermissionError
from services.resource_policy_management_extend import PolicyUnavailableError, model_config_blockers

# These are the only capabilities exposed on a restricted Studio card. Credential,
# deployment and third-party sharing channels do not inherit an edit permission.
_ACTIONS = {
    "app.acl.preview": "view",
    "app.acl.view_layout": "view",
    "app.acl.test_and_run": "debug",
    "app.acl.edit": "edit",
    "app.acl.release_and_version": "publish",
    "app.acl.monitor": "logs",
    "app.acl.log_and_annotation": "logs",
    "app.acl.import_export_dsl": "export",
    "app.acl.access_config": "manage",
}


def studio_actions(*, tenant_id: str, account_id: str, app_ids: Sequence[str]) -> dict[str, frozenset[str]]:
    """Read a scoped batch after authentication. Missing policy data never masks read failures."""
    if not app_ids:
        return {}
    try:
        with session_factory.create_session() as session:
            return app_restricted_actions(session, tenant_id=tenant_id, account_id=account_id, app_ids=app_ids)
    except SQLAlchemyError as error:
        raise PolicyUnavailableError from error


@dataclass(frozen=True, slots=True)
class StudioStream:
    """Capture the authenticated subject, never a reusable grant or an open session."""

    tenant_id: str
    app_id: str
    account_id: str | None
    action: str
    run_id: str | None = None

    def allowed(self) -> bool:
        """Before each delivery require live access. Draft inspectors only expose the actor's debug runs."""
        try:
            with session_factory.create_session() as session:
                if not app_access_allowed(
                    session,
                    tenant_id=self.tenant_id,
                    app_id=self.app_id,
                    account_id=self.account_id,
                    action=self.action,
                    require_current=True,
                ):
                    return False
                if self.run_id is None or not app_is_restricted(session, tenant_id=self.tenant_id, app_id=self.app_id):
                    return True
                return (
                    self.action == "debug"
                    and session.scalar(
                        select(WorkflowRun.id).where(
                            WorkflowRun.id == self.run_id,
                            WorkflowRun.app_id == self.app_id,
                            WorkflowRun.tenant_id == self.tenant_id,
                            WorkflowRun.triggered_from == WorkflowRunTriggeredFrom.DEBUGGING,
                            WorkflowRun.created_by_role == CreatorUserRole.ACCOUNT,
                            WorkflowRun.created_by == self.account_id,
                        )
                    )
                    is not None
                )
        except SQLAlchemyError:
            return False


def project_keys(keys: list[str], actions: frozenset[str]) -> list[str]:
    """Intersect the upstream snapshot with a restricted actor's actions, preserving key order."""
    result = ["plus.restricted"]
    if "use" in actions:
        result.append("plus.use")
    upstream = _ACTIONS.keys() if "app.full_access" in keys else keys
    result.extend(key for key in upstream if _ACTIONS.get(key) in actions)
    return result


def accepts_machine(session: Session, *, tenant_id: str, app_id: str) -> bool:
    """After original machine admission, require the app to remain unrestricted."""
    return not app_is_restricted(session, tenant_id=tenant_id, app_id=app_id)


def check_model_publication(session: Session, *, app: App, account_id: str, config: object) -> None:
    """Legacy model changes edit and publish at once. Require both capabilities under the same lock."""
    if lock_studio_write(
        session, app=app, account_id=account_id, action="publish", require_edit=True
    ) and model_config_blockers(config):
        raise NoPermissionError("This configuration is unavailable for restricted apps.")
