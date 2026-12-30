"""Workspace administrators can repair access without gaining access to app content.

A preview binds the actor, live membership incarnations, role ceilings, revision,
channel preflight and proposed snapshot. Only the locked write can authorize a change.
"""

import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from services.resource_access_extend import TEMPLATE_ACTIONS, effective_actions

logger = logging.getLogger(__name__)


class PolicyMode(StrEnum):
    INHERIT = "inherit"
    ALL = "all"
    SELECTED = "selected"


class PolicyState(StrEnum):
    SHADOW = "shadow"
    ACTIVE = "active"
    FROZEN = "frozen"


class PolicyRestoreReason(StrEnum):
    ROLLBACK = "rollback"
    SECURITY = "security"
    CORRECTION = "correction"


class PolicyTemplate(StrEnum):
    INHERIT = "inherit"
    USER = "user"
    REVIEWER = "reviewer"
    DEVELOPER = "developer"
    PUBLISHER = "publisher"
    OPERATOR = "operator"
    DENY = "deny"


class PolicyAction(StrEnum):
    USE = "use"
    VIEW = "view"
    DEBUG = "debug"
    EDIT = "edit"
    PUBLISH = "publish"
    LOGS = "logs"
    EXPORT = "export"
    MANAGE = "manage"


class PolicyConflictError(Exception):
    """The preview or requested revision no longer matches live workspace state."""


class PolicyInvalidError(Exception):
    """The proposed transition is unsafe or unsupported."""


class PolicyUnavailableError(Exception):
    """The adapter cannot verify policy state. Never fall back to inherited access."""


@dataclass(frozen=True)
class Actor:
    tenant_id: str
    account_id: str


@dataclass(frozen=True)
class Member:
    membership_id: str
    name: str
    role: str


class Binding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    account_id: str
    membership_id: str
    template: PolicyTemplate


class Policy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    mode: PolicyMode
    state: PolicyState
    bindings: tuple[Binding, ...]


@dataclass(frozen=True)
class Revision:
    revision: int
    mode: PolicyMode
    state: PolicyState
    actor_id: str
    created_at: str


@dataclass(frozen=True)
class Current:
    name: str
    revision: int
    last_request_id: str | None
    policy: Policy
    members: Mapping[str, Member]
    blockers: tuple[str, ...]


@dataclass(frozen=True)
class Draft:
    mode: PolicyMode
    state: PolicyState
    bindings: tuple[tuple[str, PolicyTemplate], ...]


@dataclass(frozen=True)
class Restore:
    target_revision: int


@dataclass(frozen=True)
class Change:
    account_id: str
    before: list[str]
    after: list[str]
    blocked: list[str]


@dataclass(frozen=True)
class Preview:
    preview_hash: str
    blockers: tuple[str, ...]
    changes: list[Change]


@dataclass(frozen=True)
class Commit:
    base_revision: int
    request_id: str
    preview_hash: str
    proposal: Draft | Restore
    reason: PolicyRestoreReason | None = None


@dataclass(frozen=True)
class Access:
    app_id: str
    actions: list[str]
    controlled: bool


@dataclass(frozen=True)
class AuditChange:
    account_id: str
    before: PolicyTemplate | None
    after: PolicyTemplate | None


@dataclass(frozen=True)
class AuditItem(Revision):
    app_id: str
    name: str
    action: str
    previous_mode: PolicyMode | None
    previous_state: PolicyState | None
    changes: list[AuditChange]


def binding_changes(previous: Policy | None, current: Policy) -> list[AuditChange]:
    """Compare adjacent snapshots including membership replacements. A gap cannot establish any change."""
    if previous is None:
        return []
    before = {b.account_id: b for b in previous.bindings}
    after = {b.account_id: b for b in current.bindings}
    if len(before) != len(previous.bindings) or len(after) != len(current.bindings):
        raise PolicyUnavailableError
    return [
        AuditChange(key, before[key].template if key in before else None, after[key].template if key in after else None)
        for key in sorted(before.keys() | after.keys())
        if before.get(key) != after.get(key)
    ]


class PolicyTransaction(Protocol):
    """An app-scoped transaction, opened only for verified workspace administrators."""

    current: Current

    def history(self) -> list[Revision]: ...
    def historical(self, revision: int) -> Policy: ...
    def replay(self, request_id: str, request_hash: str) -> int | None: ...
    def save(self, change: Commit, request_hash: str, policy: Policy, affected: int) -> None: ...


class PolicyStore(Protocol):
    def apps(self, actor: Actor) -> list[tuple[str, str]]: ...

    def open(self, actor: Actor, app_id: str, *, write: bool) -> AbstractContextManager[PolicyTransaction]: ...

    def members(self, actor: Actor) -> list[tuple[str, str]]: ...

    def access(self, actor: Actor, app_ids: Sequence[str] | None, account_id: str) -> list[Access]:
        """None requests the complete catalog and requires administrator verification even for self."""
        ...

    def audit(
        self, actor: Actor, page: int, app_id: str | None, actor_id: str | None
    ) -> tuple[list[AuditItem], bool]: ...


def _digest(value: object) -> str:
    """Return a deterministic digest for JSON-compatible command data without persisting the payload."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def templates_by_member(policy: Policy, members: Mapping[str, Member]) -> dict[str, PolicyTemplate]:
    """Resolve only bindings belonging to the current incarnation of each active member."""
    return {
        b.account_id: b.template
        for b in policy.bindings
        if b.account_id in members and members[b.account_id].membership_id == b.membership_id
    }


def _resolve(transaction: PolicyTransaction, base_revision: int, proposal: Draft | Restore) -> Policy:
    """Require a current revision and valid live members. Replaying a snapshot cannot reinstate old joins."""
    current = transaction.current
    if base_revision != current.revision:
        raise PolicyConflictError
    if isinstance(proposal, Restore):
        if not 0 < proposal.target_revision < current.revision:
            raise PolicyInvalidError
        policy = transaction.historical(proposal.target_revision)
        if len(templates_by_member(policy, current.members)) != len(policy.bindings):
            raise PolicyConflictError
    else:
        selected = dict(proposal.bindings)
        if len(selected) != len(proposal.bindings) or (selected and proposal.mode == PolicyMode.INHERIT):
            raise PolicyInvalidError
        if not selected.keys() <= current.members.keys():
            raise PolicyConflictError
        policy = Policy(
            mode=proposal.mode,
            state=proposal.state,
            bindings=tuple(
                Binding(account_id=key, membership_id=current.members[key].membership_id, template=selected[key])
                for key in sorted(selected)
            ),
        )
    if current.policy.state != PolicyState.SHADOW and policy.state == PolicyState.SHADOW:
        raise PolicyInvalidError
    return policy


def scope_hash(actor: Actor, app_id: str, current: Current) -> str:
    """Bind the displayed roster to exact membership IDs, roles and resource before any preview."""
    memberships = [(key, m.membership_id, m.role, m.name) for key, m in sorted(current.members.items())]
    return _digest([asdict(actor), app_id, current.revision, memberships])


def _preview(actor: Actor, app_id: str, current: Current, policy: Policy, proposal: Draft | Restore) -> Preview:
    """Compare real access with the candidate (simulate enforcement for shadow) for all active members."""
    existing = templates_by_member(current.policy, current.members)
    proposed = templates_by_member(policy, current.members)
    changes = []
    for key, member in sorted(current.members.items()):
        before = effective_actions(
            role=member.role, mode=current.policy.mode, state=current.policy.state, template=existing.get(key)
        )
        after = effective_actions(
            role=member.role,
            mode=policy.mode,
            state=PolicyState.ACTIVE if policy.state == PolicyState.SHADOW else policy.state,
            template=proposed.get(key),
        )
        ceiling = effective_actions(role=member.role, mode="inherit", state="active", template=None)
        template = proposed.get(key)
        blocked = TEMPLATE_ACTIONS[template] - ceiling if template and template != PolicyTemplate.INHERIT else set()
        changes.append(Change(key, sorted(before), sorted(after), sorted(blocked)))
    target = proposal.target_revision if isinstance(proposal, Restore) else None
    digest = _digest(
        [
            scope_hash(actor, app_id, current),
            target,
            current.blockers,
            policy.model_dump(mode="json"),
            [asdict(change) for change in changes],
        ]
    )
    return Preview(digest, current.blockers, changes)


class ResourcePolicyManagement:
    """Keep all approvals in the same transaction as the resulting revision and audit record."""

    def __init__(self, store: PolicyStore):
        """Use the supplied storage adapter for every workspace-scoped operation."""
        self._store = store

    def apps(self, actor: Actor) -> list[tuple[str, str]]:
        """List manageable app IDs and names only, requiring verified current administrator membership."""
        return self._store.apps(actor)

    def members(self, actor: Actor) -> list[tuple[str, str]]:
        """Return active member labels to verified managers only, without profile data."""
        return self._store.members(actor)

    def review(self, actor: Actor, account_id: str) -> list[Access]:
        """Require manager access and active membership. Include denials without granting app access."""
        return self._store.access(actor, None, account_id)

    def audit(self, actor: Actor, page: int, app_id: str | None, actor_id: str | None) -> tuple[list[AuditItem], bool]:
        """Read a one-based page of local changes for managers only. Optional filters never change scope."""
        if page < 1:
            raise PolicyInvalidError
        return self._store.audit(actor, page, app_id, actor_id)

    def detail(self, actor: Actor, app_id: str) -> tuple[Current, list[Revision]]:
        """Return a manager's policy view and revision metadata without exposing content."""
        with self._store.open(actor, app_id, write=False) as transaction:
            return transaction.current, transaction.history()

    def preview(
        self, actor: Actor, app_id: str, base_revision: int, proposal: Draft | Restore, *, expected_scope: str
    ) -> Preview:
        """Read a candidate snapshot without a write. Reject stale revisions and invalid transitions."""
        with self._store.open(actor, app_id, write=False) as transaction:
            if expected_scope != scope_hash(actor, app_id, transaction.current):
                raise PolicyConflictError
            policy = _resolve(transaction, base_revision, proposal)
            return _preview(actor, app_id, transaction.current, policy, proposal)

    def commit(self, actor: Actor, app_id: str, change: Commit) -> int:
        """Revalidate under the app lock. Replay identical writes, or append exactly one revision atomically."""
        try:
            request_hash = _digest(asdict(change))
            with self._store.open(actor, app_id, write=True) as transaction:
                replay = transaction.replay(change.request_id, request_hash)
                if replay is not None:
                    return replay
                if isinstance(change.proposal, Restore) != isinstance(change.reason, PolicyRestoreReason):
                    raise PolicyInvalidError
                policy = _resolve(transaction, change.base_revision, change.proposal)
                preview = _preview(actor, app_id, transaction.current, policy, change.proposal)
                if change.preview_hash != preview.preview_hash:
                    raise PolicyConflictError
                if preview.blockers and policy.state == PolicyState.ACTIVE and policy.mode != PolicyMode.INHERIT:
                    raise PolicyInvalidError
                affected = (
                    sum(item.before != item.after for item in preview.changes)
                    if policy.state != PolicyState.SHADOW
                    else 0
                )
                transaction.save(change, request_hash, policy, affected)
                return change.base_revision + 1
        except Exception as exc:
            # Failure evidence must survive rollback without creating an orphan policy event.
            logger.warning(
                "resource_policy_write_failed workspace=%s app=%s actor=%s request=%s revision=%s error=%s",
                actor.tenant_id,
                app_id,
                actor.account_id,
                change.request_id,
                change.base_revision,
                type(exc).__name__,
            )
            raise

    def batch(self, actor: Actor, app_ids: Sequence[str]) -> list[Access]:
        """Return only the caller's visible apps. Missing and hidden IDs are indistinguishable."""
        return [
            item
            for item in self._store.access(actor, app_ids, actor.account_id)
            if {"view", "use"}.intersection(item.actions)
        ]

    def effective(self, actor: Actor, app_id: str, account_id: str) -> Access:
        """Inspect self or audit a manager's delegated lookup. Hide inaccessible apps from self queries."""
        entries = self._store.access(actor, [app_id], account_id)
        if account_id != actor.account_id:
            logger.info(
                "resource_policy_inspect workspace=%s app=%s actor=%s subject=%s",
                actor.tenant_id,
                app_id,
                actor.account_id,
                account_id,
            )
        if not entries or (account_id == actor.account_id and not {"view", "use"}.intersection(entries[0].actions)):
            raise LookupError
        return entries[0]


def _mapping(value: object) -> Mapping[str, object]:
    """Decode a stored JSON object or a draft mapping. Malformed data must block activation."""
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, Mapping):
        raise ValueError("Invalid configuration")
    return value


def _uses_files(value: object) -> bool:
    """Find typed file inputs/outputs and signed references, including nested workflow variables."""
    if isinstance(value, Mapping):
        return (
            bool({"file", "file-list", "upload_file_id", "related_id"}.intersection(value))
            or any(
                value.get(key) in ("file", "file-list", "array[file]", "array_file")
                for key in ("type", "value_type", "variable_type", "var_type")
            )
            or any(_uses_files(item) for item in value.values())
        )
    if isinstance(value, list):
        return any(_uses_files(item) for item in value)
    return isinstance(value, str) and ("/files/" in value or value == "sys.files")


def model_config_blockers(config: object) -> frozenset[str]:
    """Inspect legacy model settings or workflow features without disclosing prompts to managers."""
    try:
        settings = _mapping(config)
        blockers = set()
        upload = _mapping(settings.get("file_upload") or {})
        if (
            upload.get("enabled")
            or _mapping(upload.get("image") or {}).get("enabled")
            or _uses_files(settings)
            or _mapping(settings.get("speech_to_text") or {}).get("enabled")
            or _mapping(settings.get("text_to_speech") or {}).get("enabled")
        ):
            blockers.add("file")
        datasets = _mapping(_mapping(settings.get("dataset_configs") or {}).get("datasets") or {})
        if (
            _mapping(settings.get("agent_mode") or {}).get("tools")
            or settings.get("external_data_tools")
            or datasets.get("datasets")
        ):
            blockers.add("tool")
        return frozenset(blockers)
    except (ValueError, RecursionError):
        return frozenset({"tool"})


def graph_blockers(graph: object, features: object, *, conversation_variables: object = None) -> frozenset[str]:
    """Inspect draft or stored workflow channels. Unreadable or unknown graphs cannot be activated."""
    try:
        data = _mapping(graph)
        nodes = data.get("nodes")
        if not isinstance(nodes, list):
            raise ValueError("Missing workflow nodes")
        blockers = set(model_config_blockers(features))
        # Stored workflow variables are a JSON map by name. The editor sends lists.
        if isinstance(conversation_variables, str):
            conversation_variables = json.loads(conversation_variables)
        if conversation_variables is not None and not isinstance(conversation_variables, (Mapping, list)):
            raise ValueError("Invalid conversation variables")
        if _uses_files(data) or _uses_files(conversation_variables):
            blockers.add("file")
        for node in nodes:
            node_data = _mapping(_mapping(node).get("data"))
            kind = node_data.get("type")
            if not isinstance(kind, str):
                raise ValueError("Missing node type")
            if kind.startswith("trigger-") or kind.startswith("human-input"):
                blockers.add("trigger")
            elif kind in {"agent", "agent-v2", "agent-call"}:
                blockers.add("agent")
            elif kind not in {
                "start",
                "start-placeholder",
                "end",
                "answer",
                "llm",
                "question-classifier",
                "if-else",
                "code",
                "template-transform",
                "variable-assigner",
                "variable-aggregator",
                "parameter-extractor",
                "iteration",
                "list-operator",
                "iteration-start",
                "assigner",
                "loop",
                "loop-start",
                "loop-end",
            }:
                blockers.add("tool")
        return frozenset(blockers)
    except (ValueError, RecursionError):
        return frozenset({"tool"})
