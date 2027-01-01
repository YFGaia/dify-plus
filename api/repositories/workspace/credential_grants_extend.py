"""A workspace may use a live, explicitly shared initialization credential, never delegate it."""

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, sessionmaker

from configs import dify_config
from core.db.session_factory import session_factory
from domain.plugins.provider_id import normalize_provider_id, normalize_tool_provider_id
from enums.credentials import CredentialType, PermissionEnum
from models.account import Account, Tenant, TenantStatus
from models.provider import ProviderCredential, ProviderModelCredential
from models.system_management_scope_extend import SystemManagementScopeExtend
from models.tools import BuiltinToolProvider
from models.workspace_credential_grant_extend import WorkspaceCredentialGrantExtend as Grant
from repositories.workspace.audit_extend import record_workspace_audit
from services.errors.base import NoPermissionError
from services.errors.workspace import WorkspaceNotFoundError
from services.system_feature_service import SystemFeatureService
from services.system_management_access_service_extend import SystemManagementAccessService
from services.workspace.contracts import ManagedWorkspaceAction
from services.workspace.credential_grants_extend import (
    CredentialChoice,
    CredentialGrantConflictError,
    GrantDirectory,
    SharedCredential,
    WorkspaceCredentialGrantKind,
)


@dataclass(frozen=True)
class _Source:
    reference: SharedCredential
    name: str

    @property
    def route(self) -> tuple[str, str, str | None, str | None]:
        ref = self.reference
        normalize = normalize_tool_provider_id if ref.kind == "tool" else normalize_provider_id
        return ref.kind, normalize(ref.provider), ref.model_type, ref.model


def supported_shared_provider(kind: str, provider: str) -> bool:
    """Only allow official model plugins and the statically routed search tools."""
    try:
        if kind == "tool":
            return normalize_tool_provider_id(provider) in {"langgenius/google/google", "langgenius/tavily/tavily"}
        return kind in {"provider", "model"} and normalize_provider_id(provider).startswith("langgenius/")
    except ValueError:
        return False


def _sources(session: Session, source: str, grants: Sequence[Grant] | None = None) -> dict[tuple[str, str], _Source]:
    """Never project encrypted config. A private, deleted or OAuth credential is immediately ineligible."""
    choices: dict[tuple[str, str], _Source] = {}
    for kind in WorkspaceCredentialGrantKind:
        ids = [g.credential_id for g in grants if g.kind == kind] if grants is not None else None
        if ids == []:
            continue
        if kind == WorkspaceCredentialGrantKind.TOOL:
            tool = BuiltinToolProvider
            tools = select(tool.id, tool.provider, tool.name).where(
                tool.tenant_id == source,
                tool.credential_type == CredentialType.API_KEY,
                tool.expires_at <= 0,
                tool.visibility == PermissionEnum.ALL_TEAM,
                tool.encrypted_credentials.is_not(None),
                tool.encrypted_credentials != "",
            )
            if ids is not None:
                tools = tools.where(tool.id.in_(ids))
            for cid, provider, name in session.execute(tools):
                choices[kind, cid] = _Source(SharedCredential(source, cid, kind, provider, None, None), name)
        elif kind == WorkspaceCredentialGrantKind.PROVIDER:
            vendor = ProviderCredential
            vendors = select(vendor.id, vendor.provider_name, vendor.credential_name).where(
                vendor.tenant_id == source, vendor.visibility == PermissionEnum.ALL_TEAM, vendor.encrypted_config != ""
            )
            if ids is not None:
                vendors = vendors.where(vendor.id.in_(ids))
            for cid, provider, name in session.execute(vendors):
                choices[kind, cid] = _Source(SharedCredential(source, cid, kind, provider, None, None), name)
        else:
            model = ProviderModelCredential
            models = select(
                model.id, model.provider_name, model.credential_name, model.model_type, model.model_name
            ).where(model.tenant_id == source, model.encrypted_config != "")
            if ids is not None:
                models = models.where(model.id.in_(ids))
            for cid, provider, name, model_type, model_name in session.execute(models):
                choices[kind, cid] = _Source(
                    SharedCredential(source, cid, kind, provider, model_type, model_name), name
                )
    return {
        key: item
        for key, item in choices.items()
        if supported_shared_provider(key[0], item.reference.provider)
        and item.reference.model_type in {None, "llm", "text-embedding", "rerank"}
    }


def list_shared_credentials(*, workspace_id: str) -> tuple[SharedCredential, ...]:
    """Recheck the installation binding, both statuses and team visibility on every resolution."""
    if not SystemFeatureService.supports_managed_workspaces() or dify_config.RBAC_ENABLED:
        return ()
    with session_factory.create_session() as session:
        source = (
            select(SystemManagementScopeExtend.tenant_id)
            .where(SystemManagementScopeExtend.id == "initialization")
            .scalar_subquery()
        )
        active = select(Tenant.id).where(Tenant.status == TenantStatus.NORMAL)
        grants = session.scalars(
            select(Grant).where(
                Grant.tenant_id == workspace_id,
                Grant.tenant_id.in_(active),
                Grant.source_tenant_id == source,
                Grant.source_tenant_id.in_(active),
            )
        ).all()
        if not grants:
            return ()
        return tuple(item.reference for item in _sources(session, grants[0].source_tenant_id, grants).values())


def resolve_shared_credential(
    *,
    workspace_id: str,
    kind: str,
    provider: str,
    model_type: str | None = None,
    model: str | None = None,
    credential_id: str | None = None,
) -> SharedCredential | None:
    """Resolve a unique route. Ambiguous or stale authorization fails closed."""
    matches = [
        ref
        for ref in list_shared_credentials(workspace_id=workspace_id)
        if (ref.kind, ref.provider, ref.model_type, ref.model) == (kind, provider, model_type, model)
        and (credential_id is None or ref.credential_id == credential_id)
    ]
    return matches[0] if len(matches) == 1 else None


def _audit(session: Session, grant: Grant, actor_id: str, action: ManagedWorkspaceAction) -> None:
    record_workspace_audit(
        session,
        workspace_id=grant.tenant_id,
        actor_id=actor_id,
        action=action,
        content={
            "grant_id": grant.id,
            "kind": grant.kind,
            "credential_id": grant.credential_id,
            "source_workspace_id": grant.source_tenant_id,
        },
    )


def _remove(session: Session, grant: Grant, actor_id: str) -> None:
    _audit(session, grant, actor_id, ManagedWorkspaceAction.REVOKE_CREDENTIAL)
    session.delete(grant)


def revoke_workspace_grants(session: Session, *, workspace_id: str, actor_id: str) -> int:
    """Part of an authorized exit transaction. The caller already holds the workspace lock."""
    grants = session.scalars(
        select(Grant)
        .where(or_(Grant.tenant_id == workspace_id, Grant.source_tenant_id == workspace_id))
        .with_for_update()
    ).all()
    for grant in grants:
        _remove(session, grant, actor_id)
    return len(grants)


def _lock(session: Session, actor_id: str, workspace_id: str) -> tuple[str, Tenant]:
    membership = SystemManagementAccessService.membership(
        session.get(Account, actor_id), session=session, for_update=True
    )
    if membership is None or membership.tenant_id == workspace_id:
        raise NoPermissionError()
    target = session.get(Tenant, workspace_id, with_for_update=True)
    if not target:
        raise WorkspaceNotFoundError()
    return membership.tenant_id, target


class WorkspaceCredentialGrantRepository:
    def __init__(self, database_client: sessionmaker[Session]) -> None:
        self._sessions = database_client

    def directory(self, workspace_id: str) -> GrantDirectory:
        with self._sessions() as session:
            binding = session.get(SystemManagementScopeExtend, "initialization")
            if not binding or workspace_id == binding.tenant_id:
                raise NoPermissionError()
            source = binding.tenant_id
            target = session.get(Tenant, workspace_id)
            if not target:
                raise WorkspaceNotFoundError()
            can_grant = target.status == TenantStatus.NORMAL and not dify_config.RBAC_ENABLED
            choices = _sources(session, source)
            grants = session.scalars(select(Grant).where(Grant.tenant_id == workspace_id)).all()
            assigned = {(g.kind, g.credential_id): g.id for g in grants}
            occupied = {choices[key].route for key in assigned if key in choices}
            rows = [
                CredentialChoice(
                    WorkspaceCredentialGrantKind(kind),
                    cid,
                    item.reference.provider,
                    item.name,
                    item.reference.model,
                    assigned.get((kind, cid)),
                    (kind, cid) in assigned or item.route not in occupied,
                )
                for (kind, cid), item in choices.items()
            ]
            rows.extend(
                CredentialChoice(WorkspaceCredentialGrantKind(g.kind), g.credential_id, "", "", None, g.id, False)
                for g in grants
                if (g.kind, g.credential_id) not in choices
            )
            return GrantDirectory(
                workspace_id,
                source,
                can_grant,
                tuple(sorted(rows, key=lambda r: (r.kind, r.provider, r.name, r.credential_id))),
            )

    def grant(
        self, *, actor_id: str, workspace_id: str, kind: WorkspaceCredentialGrantKind, credential_id: str
    ) -> None:
        """Serialize assignments by target. Competing credentials for one route need explicit revocation."""
        with self._sessions.begin() as session:
            source, target = _lock(session, actor_id, workspace_id)
            if dify_config.RBAC_ENABLED:
                raise NoPermissionError()
            if target.status != TenantStatus.NORMAL:
                raise CredentialGrantConflictError()
            grant = Grant(tenant_id=target.id, source_tenant_id=source, kind=kind, credential_id=credential_id)
            assigned = session.scalars(select(Grant).where(Grant.tenant_id == target.id, Grant.kind == kind)).all()
            choices = _sources(session, source, [*assigned, grant])
            selected = choices.get((kind, credential_id))
            if not selected or any(
                choices.get((kind, g.credential_id)) and choices[kind, g.credential_id].route == selected.route
                for g in assigned
            ):
                raise CredentialGrantConflictError()
            session.add(grant)
            _audit(session, grant, actor_id, ManagedWorkspaceAction.GRANT_CREDENTIAL)

    def revoke(self, *, actor_id: str, workspace_id: str, grant_id: str) -> None:
        with self._sessions.begin() as session:
            _lock(session, actor_id, workspace_id)
            grant = session.scalar(
                select(Grant).where(Grant.id == grant_id, Grant.tenant_id == workspace_id).with_for_update()
            )
            if not grant:
                raise CredentialGrantConflictError()
            _remove(session, grant, actor_id)
