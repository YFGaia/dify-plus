"""SQLAlchemy adapter for app-scoped, serialized policy changes and durable revision history."""

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from itertools import batched

from pydantic import ValidationError
from sqlalchemy import Text, cast, delete, exists, or_, select, tuple_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from enums.account import TenantAccountRole
from enums.creator import CreatorUserRole
from models.account import Account, AccountStatus, Tenant, TenantAccountJoin, TenantStatus
from models.agent import Agent
from models.dataset import AppDatasetJoin
from models.enums import WorkflowTriggerStatus
from models.human_input import HumanInputForm, HumanInputFormStatus
from models.human_input_v2 import HumanInputForm as HumanInputFormV2
from models.human_input_v2 import HumanInputFormStatus as HumanInputFormStatusV2
from models.knowledge_fs import AppKnowledgeFSSpaceJoin, KnowledgeFSAppSpaceJoinStatus
from models.model import (
    ApiToken,
    App,
    AppMCPServer,
    AppMode,
    AppModelConfig,
    Conversation,
    EndUser,
    InstalledApp,
    Message,
    MessageFile,
    RecommendedApp,
    TrialApp,
    UploadFile,
)
from models.model_extend import AppExtend
from models.resource_access_extend import ResourceBindingExtend as Rule
from models.resource_access_extend import ResourcePolicyEventExtend as Event
from models.resource_access_extend import ResourcePolicyExtend as Row
from models.resource_access_token import ResourceAccessTokenRelation
from models.tools import ToolFile, WorkflowToolProvider
from models.trigger import (
    AppTrigger,
    WorkflowPluginTrigger,
    WorkflowSchedulePlan,
    WorkflowTriggerLog,
    WorkflowWebhookTrigger,
)
from models.workflow import Workflow, WorkflowDraftVariable, WorkflowDraftVariableFile, WorkflowRun
from repositories.resource_access_extend import iter_app_access
from services.resource_policy_management_extend import (
    Access,
    Actor,
    AuditItem,
    Binding,
    Commit,
    Current,
    Member,
    Policy,
    PolicyConflictError,
    PolicyMode,
    PolicyState,
    PolicyTemplate,
    PolicyTransaction,
    PolicyUnavailableError,
    Restore,
    Revision,
    binding_changes,
    graph_blockers,
    model_config_blockers,
)

_SUPPORTED = (AppMode.CHAT, AppMode.AGENT_CHAT, AppMode.ADVANCED_CHAT, AppMode.WORKFLOW, AppMode.COMPLETION)


def _verify(session: Session, actor: Actor, *, admin: bool, write: bool = False) -> None:
    """Require active membership in the selected tenant. A write locks the identity until commit."""
    query = (
        select(TenantAccountJoin.role)
        .join(Account, Account.id == TenantAccountJoin.account_id)
        .join(Tenant, Tenant.id == TenantAccountJoin.tenant_id)
        .where(
            TenantAccountJoin.account_id == actor.account_id,
            TenantAccountJoin.tenant_id == actor.tenant_id,
            TenantAccountJoin.current.is_(True),
            Tenant.status == TenantStatus.NORMAL,
            Account.status == AccountStatus.ACTIVE,
        )
    )
    role = session.scalar(query.with_for_update() if write else query)
    if role is None or (admin and not TenantAccountRole.is_privileged_role(role)):
        raise PermissionError


def _preflight(session: Session, actor: Actor, app_id: str) -> tuple[str, ...]:
    """Check app channels inside the transaction. Never expose tokens, graphs or user content to managers."""
    channels = {
        "anonymous": exists().where(AppExtend.app_id == app_id, AppExtend.webapp_auth_enabled.is_(False)),
        "api_key": exists().where(ApiToken.app_id == app_id),
        "resource_token": exists().where(ResourceAccessTokenRelation.app_id == app_id),
        "cross_workspace": exists().where(InstalledApp.app_id == app_id, InstalledApp.tenant_id != actor.tenant_id),
        "file": or_(
            exists().where(
                EndUser.tenant_id == actor.tenant_id,
                EndUser.app_id == app_id,
                UploadFile.created_by_role == CreatorUserRole.END_USER,
                UploadFile.created_by == EndUser.id,
                UploadFile.tenant_id == actor.tenant_id,
            ),
            exists().where(
                EndUser.tenant_id == actor.tenant_id,
                EndUser.app_id == app_id,
                ToolFile.user_id == EndUser.id,
                ToolFile.tenant_id == actor.tenant_id,
            ),
            exists().where(WorkflowDraftVariableFile.app_id == app_id),
            exists().where(
                WorkflowDraftVariable.app_id == app_id,
                or_(
                    WorkflowDraftVariable.value.contains("dify_model_identity"),
                    WorkflowDraftVariable.value.contains("/files/"),
                ),
            ),
            exists().where(
                WorkflowRun.tenant_id == actor.tenant_id,
                WorkflowRun.app_id == app_id,
                or_(
                    WorkflowRun.inputs.contains("dify_model_identity"),
                    WorkflowRun.outputs.contains("dify_model_identity"),
                    WorkflowRun.inputs.contains("/files/"),
                    WorkflowRun.outputs.contains("/files/"),
                ),
            ),
            exists().where(
                Message.app_id == app_id,
                or_(Message.answer.contains("/files/"), cast(Message._inputs, Text).contains("dify_model_identity")),
            ),
            exists().where(Message.app_id == app_id, MessageFile.message_id == Message.id),
            exists().where(Conversation.app_id == app_id, ToolFile.conversation_id == Conversation.id),
        ),
        "trigger": or_(
            exists().where(
                WorkflowTriggerLog.app_id == app_id,
                WorkflowTriggerLog.status.in_(
                    (
                        WorkflowTriggerStatus.PENDING,
                        WorkflowTriggerStatus.QUEUED,
                        WorkflowTriggerStatus.RUNNING,
                        WorkflowTriggerStatus.PAUSED,
                        WorkflowTriggerStatus.RETRYING,
                    )
                ),
            ),
            exists().where(HumanInputForm.app_id == app_id, HumanInputForm.status == HumanInputFormStatus.WAITING),
            exists().where(
                HumanInputFormV2.app_id == app_id, HumanInputFormV2.status == HumanInputFormStatusV2.WAITING
            ),
            *(
                exists().where(table.app_id == app_id)
                for table in (
                    AppTrigger,
                    WorkflowWebhookTrigger,
                    WorkflowPluginTrigger,
                    WorkflowSchedulePlan,
                )
            ),
        ),
        "tool": or_(
            exists().where(AppDatasetJoin.app_id == app_id),
            exists().where(
                AppKnowledgeFSSpaceJoin.tenant_id == actor.tenant_id,
                AppKnowledgeFSSpaceJoin.app_id == app_id,
                AppKnowledgeFSSpaceJoin.status == KnowledgeFSAppSpaceJoinStatus.ACTIVE,
            ),
        ),
        "mcp": exists().where(AppMCPServer.app_id == app_id),
        "workflow_tool": exists().where(WorkflowToolProvider.app_id == app_id),
        "agent": exists().where(or_(Agent.app_id == app_id, Agent.backing_app_id == app_id)),
        "template": or_(exists().where(RecommendedApp.app_id == app_id), exists().where(TrialApp.app_id == app_id)),
    }
    row = session.execute(select(*(value.label(key) for key, value in channels.items()))).mappings().one()
    blockers = {key for key in channels if row[key]}
    # Include historical graphs: file links and paused runs can outlive the published version.
    workflows = select(Workflow.graph, Workflow._features, Workflow._conversation_variables).where(
        Workflow.app_id == app_id, Workflow.tenant_id == actor.tenant_id
    )
    for graph, features, variables in session.execute(workflows):
        blockers.update(
            graph_blockers(graph, features if features is not None else {}, conversation_variables=variables)
        )
    configs = select(AppModelConfig).where(AppModelConfig.app_id == app_id)
    for config in session.scalars(configs):
        try:
            blockers.update(
                model_config_blockers(
                    {
                        "file_upload": config.file_upload_dict,
                        "agent_mode": config.agent_mode_dict,
                        "dataset_configs": config.dataset_configs_dict,
                        "external_data_tools": config.external_data_tools_list,
                        "user_input_form": config.user_input_form_list,
                        "speech_to_text": config.speech_to_text_dict,
                        "text_to_speech": config.text_to_speech_dict,
                        "pre_prompt": config.pre_prompt,
                    }
                )
            )
        except (TypeError, ValueError, RecursionError):
            blockers.add("tool")
    return tuple(sorted(blockers))


def _snapshot(event: Event) -> Policy:
    """Validate persisted data before reuse. Malformed records never become inherited access."""
    try:
        return Policy.model_validate(event.after_snapshot["policy"])
    except (ValidationError, KeyError, TypeError) as exc:
        raise PolicyUnavailableError from exc


class _Transaction:
    """The caller owns this session. Neither reads nor writes commit outside its context."""

    def __init__(self, session: Session, actor: Actor, app_id: str, *, write: bool):
        """Scope and lock the parent before reading any mutable state, including on first assignment."""
        self.session = session
        self.actor = actor
        self.app_id = app_id
        self.write = write
        app = select(App.name).where(
            App.id == app_id,
            App.tenant_id == actor.tenant_id,
            App.mode.in_(_SUPPORTED),
            App.is_universal.is_(False),
        )
        name = session.scalar(app.with_for_update() if write else app)
        _verify(session, actor, admin=True, write=write)
        if name is None:
            raise LookupError
        self.events = select(Event).where(Event.tenant_id == actor.tenant_id, Event.app_id == app_id)
        self.bindings = (Rule.tenant_id == actor.tenant_id, Rule.app_id == app_id)
        self.row = session.get(Row, (actor.tenant_id, app_id), with_for_update=write)
        last = session.scalar(self.events.order_by(Event.revision.desc()).limit(1))
        rules = session.scalars(select(Rule).where(*self.bindings).order_by(Rule.account_id)).all()
        if self.row is None:
            if last or rules:
                raise PolicyUnavailableError
            policy = Policy(mode=PolicyMode.INHERIT, state=PolicyState.SHADOW, bindings=())
        else:
            policy = Policy(
                mode=PolicyMode(self.row.mode),
                state=PolicyState(self.row.state),
                bindings=tuple(
                    Binding(account_id=r.account_id, membership_id=r.membership_id, template=PolicyTemplate(r.template))
                    for r in rules
                ),
            )
            if last is None or last.revision != self.row.revision or _snapshot(last) != policy:
                raise PolicyUnavailableError
        members = (
            select(TenantAccountJoin.account_id, TenantAccountJoin.id, Account.name, TenantAccountJoin.role)
            .join(Account, Account.id == TenantAccountJoin.account_id)
            .where(TenantAccountJoin.tenant_id == actor.tenant_id, Account.status == AccountStatus.ACTIVE)
            .order_by(TenantAccountJoin.account_id)
        )
        active = {
            key: Member(join_id, label, role)
            for key, join_id, label, role in session.execute(members.with_for_update() if write else members)
        }
        self.current = Current(
            name,
            self.row.revision if self.row else 0,
            last.request_id if last else None,
            policy,
            active,
            _preflight(session, actor, app_id),
        )

    def history(self) -> list[Revision]:
        """Read ordered metadata for this app only. Exclude all free text and old member lists."""
        result = []
        for event in self.session.scalars(self.events.order_by(Event.revision.desc())):
            policy = _snapshot(event)
            result.append(
                Revision(event.revision, policy.mode, policy.state, event.actor_id, event.created_at.isoformat() + "Z")
            )
        return result

    def historical(self, revision: int) -> Policy:
        """Return an existing revision from this exact resource or refuse replay."""
        event = self.session.scalars(self.events.where(Event.revision == revision)).one_or_none()
        if event is None:
            raise PolicyConflictError
        return _snapshot(event)

    def replay(self, request_id: str, request_hash: str) -> int | None:
        """Accept identical retries by the same actor only. Reusing an ID for different content conflicts."""
        event = self.session.scalar(
            self.events.where(Event.actor_id == self.actor.account_id, Event.request_id == request_id)
        )
        if event is not None and event.request_hash != request_hash:
            raise PolicyConflictError
        return event.revision if event else None

    def save(self, change: Commit, request_hash: str, policy: Policy, affected: int) -> None:
        """Stage one policy, replace the complete binding set and append the success event in this transaction."""
        if not self.write or change.base_revision != self.current.revision:
            raise PolicyConflictError
        tenant_id = self.actor.tenant_id
        actor_id = self.actor.account_id
        revision = self.current.revision + 1
        if self.row is None:
            self.session.add(
                Row(
                    tenant_id=tenant_id,
                    app_id=self.app_id,
                    mode=policy.mode,
                    state=policy.state,
                    revision=revision,
                    updated_by=actor_id,
                )
            )
        else:
            self.row.revision, self.row.updated_by = revision, actor_id
            self.row.mode, self.row.state = policy.mode, policy.state
        self.session.execute(delete(Rule).where(*self.bindings))
        self.session.add_all(
            Rule(
                tenant_id=tenant_id,
                app_id=self.app_id,
                account_id=b.account_id,
                membership_id=b.membership_id,
                template=b.template,
            )
            for b in policy.bindings
        )
        target = change.proposal.target_revision if isinstance(change.proposal, Restore) else None
        self.session.add(
            Event(
                tenant_id=tenant_id,
                app_id=self.app_id,
                actor_id=actor_id,
                request_id=change.request_id,
                request_hash=request_hash,
                revision=revision,
                action="restore" if target else "save",
                after_snapshot={
                    "base_revision": change.base_revision,
                    "target_revision": target,
                    "reason": change.reason,
                    "affected_members": affected,
                    "policy": policy.model_dump(mode="json"),
                },
            )
        )


class ResourcePolicyManagementRepository:
    """The session is local to a single operation and all adapter failures deny access."""

    def __init__(self, sessions: sessionmaker[Session]):
        """Store the configured factory without creating an additional engine."""
        self._sessions = sessions

    @contextmanager
    def _session(self) -> Generator[Session]:
        """Commit on clean exit, otherwise roll back and mask storage failures at the port boundary."""
        try:
            with self._sessions.begin() as session:
                yield session
        except (SQLAlchemyError, ValueError) as exc:
            raise PolicyUnavailableError from exc

    @contextmanager
    def open(self, actor: Actor, app_id: str, *, write: bool) -> Generator[PolicyTransaction]:
        """Authorize a management transaction and keep its lock until every staged change commits."""
        with self._session() as session:
            yield _Transaction(session, actor, app_id, write=write)

    def apps(self, actor: Actor) -> list[tuple[str, str]]:
        """Allow administrators to find and repair even a frozen resource without reading its content."""
        with self._session() as session:
            _verify(session, actor, admin=True)
            query = (
                select(App.id, App.name)
                .where(
                    App.tenant_id == actor.tenant_id,
                    App.mode.in_(_SUPPORTED),
                    App.is_universal.is_(False),
                )
                .order_by(App.name, App.id)
            )
            return [(app_id, name) for app_id, name in session.execute(query)]

    def members(self, actor: Actor) -> list[tuple[str, str]]:
        """Verify the current manager before reading active member labels from this workspace only."""
        with self._session() as session:
            _verify(session, actor, admin=True)
            members = (
                select(Account.id, Account.name)
                .join(TenantAccountJoin, TenantAccountJoin.account_id == Account.id)
                .where(TenantAccountJoin.tenant_id == actor.tenant_id, Account.status == AccountStatus.ACTIVE)
                .order_by(Account.name, Account.id)
            )
            return [(key, name) for key, name in session.execute(members)]

    def audit(self, actor: Actor, page: int, app_id: str | None, actor_id: str | None) -> tuple[list[AuditItem], bool]:
        """Read a manager's page and its exact predecessors. Filters never apply to the comparison baseline."""
        size = 20
        with self._session() as session:
            _verify(session, actor, admin=True)
            query = (
                select(Event, App.name)
                .outerjoin(App, (App.id == Event.app_id) & (App.tenant_id == Event.tenant_id))
                .where(
                    Event.tenant_id == actor.tenant_id,
                    or_(App.id.is_(None), App.mode.in_(_SUPPORTED) & App.is_universal.is_(False)),
                )
                .order_by(
                    Event.created_at.desc(), Event.app_id, Event.revision.desc(), Event.actor_id, Event.request_id
                )
            )
            if app_id is not None:
                query = query.where(Event.app_id == app_id)
            if actor_id is not None:
                query = query.where(Event.actor_id == actor_id)
            rows = session.execute(query.offset((page - 1) * size).limit(size + 1)).all()
            keys = [(event.app_id, event.revision - 1) for event, _ in rows[:size] if event.revision > 1]
            previous: dict[tuple[str, int], Policy] = {}
            if keys:
                for prior in session.scalars(
                    select(Event).where(
                        Event.tenant_id == actor.tenant_id, tuple_(Event.app_id, Event.revision).in_(keys)
                    )
                ):
                    key = (prior.app_id, prior.revision)
                    if key in previous:
                        raise PolicyUnavailableError
                    previous[key] = _snapshot(prior)
            items = []
            for event, name in rows[:size]:
                current = _snapshot(event)
                before = (
                    Policy(mode=PolicyMode.INHERIT, state=PolicyState.SHADOW, bindings=())
                    if event.revision == 1
                    else previous.get((event.app_id, event.revision - 1))
                )
                items.append(
                    AuditItem(
                        revision=event.revision,
                        mode=current.mode,
                        state=current.state,
                        actor_id=event.actor_id,
                        created_at=event.created_at.isoformat() + "Z",
                        app_id=event.app_id,
                        name=name if name is not None else f"…{event.app_id[-6:]}",
                        action=event.action,
                        previous_mode=before.mode if before else None,
                        previous_state=before.state if before else None,
                        changes=binding_changes(before, current),
                    )
                )
            return items, len(rows) > size

    def access(self, actor: Actor, app_ids: Sequence[str] | None, account_id: str) -> list[Access]:
        """Resolve local actions. Full review and delegated queries require an administrator and an active target."""
        with self._session() as session:
            inspect = app_ids is None or actor.account_id != account_id
            _verify(session, actor, admin=inspect)
            if inspect and not session.scalar(
                select(TenantAccountJoin.id)
                .join(Account, Account.id == TenantAccountJoin.account_id)
                .where(
                    TenantAccountJoin.tenant_id == actor.tenant_id,
                    TenantAccountJoin.account_id == account_id,
                    Account.status == AccountStatus.ACTIVE,
                )
            ):
                raise LookupError
            visible = select(App.id, App.enable_site, App.workflow_id, App.app_model_config_id).where(
                App.tenant_id == actor.tenant_id, App.mode.in_(_SUPPORTED), App.is_universal.is_(False)
            )
            visible = visible.where(App.id.in_(app_ids)) if app_ids is not None else visible.order_by(App.name, App.id)
            items = []
            for rows in batched(session.execute(visible).all(), 100, strict=False):
                projected = iter_app_access(
                    session, tenant_id=actor.tenant_id, account_id=account_id, app_ids=[row[0] for row in rows]
                )
                access = {key: Access(key, sorted(actions), controlled) for key, actions, controlled in projected}
                items.extend(
                    access[key]
                    for key, site, workflow, config in rows
                    if key in access and (inspect or "view" in access[key].actions or (site and (workflow or config)))
                )
            return items
