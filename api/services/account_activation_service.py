"""Application service for checking and accepting account invitations."""

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID
from weakref import WeakSet

from services.account_errors import (
    AccountEmailDomainSuspendedError,
    FrozenAccountError,
    InvalidInvitationError,
    InvitationAccountMismatchError,
    InvitationWorkspaceFullError,
)
from services.entities.account_activation_entities import (
    AccountInvitation,
    AccountSetup,
    ActivationCheckData,
    ActivationCheckResult,
    ActivationCommand,
    ActivationPersistenceResult,
    InvitationConsumptionReadback,
    InvitationConsumptionRecovery,
    InvitationConsumptionRecoveryStore,
    InvitationConsumptionResult,
    InvitationLookup,
    InvitationObservationResult,
    InvitationRecoveryBinding,
    InvitationToken,
    InvitedAccountObservation,
    VersionedInvitationObservation,
    VersionedInvitationTokenStore,
)
from services.errors.base import PersistenceCommitOutcomeUnknownError
from services.errors.workspace import WorkspaceInvitationQuotaError

_DEFAULT_ROLE = "normal"
_NON_OWNER_ROLES = frozenset({"admin", "editor", "normal", "dataset_operator"})
_PENDING_ACCOUNT_STATUS = "pending"

logger = logging.getLogger(__name__)


class ActivationCommitOutcomeUnknownError(PersistenceCommitOutcomeUnknownError):
    """The activation transaction may have committed before the database connection failed."""


class InvitationTokenStore(Protocol):
    def claim(self, invitation: InvitationLookup, *, require_unused_membership: bool) -> str | None: ...

    def release(self, invitation: InvitationLookup, claim_id: str) -> None: ...

    def complete_activation(self, invitation: InvitationLookup, claim_id: str) -> None: ...

    def complete_membership(self, invitation: InvitationLookup, claim_id: str) -> None: ...

    def is_membership_consumed(self, invitation: InvitationLookup) -> bool: ...

    def find(self, invitation: InvitationLookup) -> InvitationToken | None: ...

    def revoke_subject(self, workspace_id: str, account_id: str) -> None: ...


class AccountActivationRepository[AccountT, SessionT](Protocol):
    def resolve(self, invitation: InvitationToken) -> AccountInvitation | None: ...

    def observe_invited_account(self, invitation: AccountInvitation) -> InvitedAccountObservation | None: ...

    def activate(
        self,
        invitation: AccountInvitation,
        *,
        role: str,
        setup: AccountSetup | None,
        create_membership: bool = True,
    ) -> ActivationPersistenceResult | None:
        """Persist and commit activation.

        Raise ``ActivationCommitOutcomeUnknownError`` only when the commit may
        have reached the database. Other exceptions guarantee no commit.
        """
        ...

    def persist_initialization(
        self,
        prepared: "_PreparedBoundInitialization | _PreparedInvitedInitialization",
        *,
        account: AccountT,
        session: SessionT,
    ) -> None: ...

    def persist_activation(
        self,
        invitation: AccountInvitation,
        *,
        role: str,
        setup: AccountSetup | None,
        session: SessionT,
    ) -> ActivationPersistenceResult | None: ...


class WorkspaceInvitePolicy(Protocol):
    def ensure_allowed(self, workspace_id: str) -> None: ...


class WorkspaceInvitationAdmission(Protocol):
    def acquire(self, workspace_id: str) -> AbstractContextManager[object]: ...

    def check_invitation_quota(self, workspace_id: str) -> None: ...


class AccountActivationEligibility(Protocol):
    def get_freeze_type(self, email: str) -> str | None: ...

    def has_account_capacity(self) -> bool: ...


class WorkspaceMembershipCache(Protocol):
    def invalidate(self, workspace_id: str) -> None: ...


class WorkspaceMemberAccessSync(Protocol):
    def sync(self, workspace_id: str, account_id: str) -> None: ...


class WorkspaceMemberCapacity(Protocol):
    def acquire(self, workspace_id: str) -> AbstractContextManager[object]: ...

    def can_join(self, workspace_id: str, account_id: str) -> bool: ...


class InvitationWorkspaceProvisioning(Protocol):
    def provision_first_workspace_after_invitation(self, account_id: str, *, joined_workspace_id: str) -> None:
        """After acceptance commits, attempt first owned creation without switching workspaces."""
        ...


class InvalidAccountInitializationError(ValueError):
    """The exact account preparation or caller-owned persistence state is invalid."""


@dataclass(frozen=True, slots=True)
class _PreparedAccountActivation:
    """One-attempt internal preparation, never a serialized authorization proof."""

    invitation: AccountInvitation
    role: str
    setup: AccountSetup | None
    _owner: object = field(repr=False, compare=False)
    _consumed: bool = field(default=False, init=False, repr=False, compare=False)


@dataclass(frozen=True, slots=True, weakref_slot=True, eq=False, repr=False)
class _PreparedBoundInitialization:
    """Transient eligibility observation, never binding or authentication proof."""

    account_id: str
    account_email: str
    account_status: str
    initialized_at: datetime | None
    setup: AccountSetup | None
    _owner: object = field(repr=False)
    _consumed: bool = field(default=False, init=False, repr=False)


_issued_bound_initializations: WeakSet[_PreparedBoundInitialization] = WeakSet()


@dataclass(frozen=True, slots=True, weakref_slot=True, eq=False, repr=False)
class _PreparedInvitedInitialization:
    """One-use account observation; never provider admission or token authority."""

    observation: InvitedAccountObservation
    account_id: str
    account_email: str
    account_status: str
    initialized_at: datetime | None
    setup: AccountSetup | None
    _owner: object = field(repr=False)
    _consumed: bool = field(default=False, init=False, repr=False)


_issued_invited_initializations: WeakSet[_PreparedInvitedInitialization] = WeakSet()


class AccountActivationService[AccountT, SessionT]:
    def __init__(
        self,
        *,
        tokens: InvitationTokenStore,
        accounts: AccountActivationRepository[AccountT, SessionT],
        workspace_policy: WorkspaceInvitePolicy,
        eligibility: AccountActivationEligibility,
        invitation_admission: WorkspaceInvitationAdmission,
        membership_cache: WorkspaceMembershipCache,
        member_access_sync: WorkspaceMemberAccessSync,
        capacity: WorkspaceMemberCapacity,
        first_workspace_provisioning: InvitationWorkspaceProvisioning | None = None,
    ) -> None:
        self._tokens = tokens
        self._accounts = accounts
        self._workspace_policy = workspace_policy
        self._eligibility = eligibility
        self._invitation_admission = invitation_admission
        self._membership_cache = membership_cache
        self._member_access_sync = member_access_sync
        self._capacity = capacity
        self._first_workspace_provisioning = first_workspace_provisioning

    def observe_versioned_invitation(self, token: str) -> InvitationObservationResult:
        """Observe Redis issuance facts without account or business side effects."""
        if not isinstance(self._tokens, VersionedInvitationTokenStore):
            return InvitationObservationResult("unavailable")
        return self._tokens.observe_versioned_invitation(token)

    def consume_versioned_invitation(
        self, observation: VersionedInvitationObservation, *, operation_id: str, receipt_ttl_seconds: int
    ) -> InvitationConsumptionResult:
        """Delegate exact Redis consumption; this does not finalize SQL or login."""
        if not isinstance(self._tokens, VersionedInvitationTokenStore):
            return InvitationConsumptionResult("unavailable")
        return self._tokens.consume_versioned_invitation(
            observation, operation_id=operation_id, receipt_ttl_seconds=receipt_ttl_seconds
        )

    def read_invitation_consumption(
        self, observation: VersionedInvitationObservation, *, operation_id: str
    ) -> InvitationConsumptionReadback:
        """Read back this operation only, within the issuing store/process."""
        if not isinstance(self._tokens, VersionedInvitationTokenStore):
            return InvitationConsumptionReadback("unavailable")
        return self._tokens.read_invitation_consumption(observation, operation_id=operation_id)

    def recover_invitation_consumption(
        self,
        recovery: InvitationConsumptionRecovery,
        *,
        token: str,
        trusted_attempt: InvitationRecoveryBinding,
    ) -> InvitationConsumptionReadback:
        """Read only after the caller matched verified subject and durable scope.

        This compares trusted candidate IDs, not provider claims. Confirmation
        grants no admission, finalization or session and does not consume again.
        """
        if (
            type(recovery) is not InvitationConsumptionRecovery
            or type(trusted_attempt) is not InvitationRecoveryBinding
            or any(
                getattr(recovery, name) != getattr(trusted_attempt, name)
                for name in ("namespace_id", "identity_id", "account_id", "workspace_id")
            )
            or not isinstance(self._tokens, InvitationConsumptionRecoveryStore)
        ):
            return InvitationConsumptionReadback("unavailable")
        return self._tokens.recover_invitation_consumption(recovery, token=token, trusted_attempt=trusted_attempt)

    def check(
        self, invitation: InvitationLookup, *, authenticated_account_id: str | None = None
    ) -> ActivationCheckResult:
        resolved = self._resolve(invitation)
        if resolved is None:
            return ActivationCheckResult(is_valid=False)

        self._workspace_policy.ensure_allowed(resolved.workspace_id)
        return ActivationCheckResult(
            is_valid=True,
            data=ActivationCheckData(
                workspace_name=resolved.workspace_name,
                workspace_id=resolved.workspace_id,
                email=resolved.account_email,
                account_status=resolved.account_status,
                requires_setup=self._requires_setup(resolved),
                is_current_account=(
                    authenticated_account_id is not None and authenticated_account_id == resolved.account_id
                ),
            ),
        )

    def activate(self, command: ActivationCommand, *, authenticated_account_id: str | None) -> None:
        """Accept an invitation, creating the membership when the workspace still has room.

        On success the membership exists and is the account's current workspace, then the link
        is retired. A failed membership write leaves the link valid for a retry.
        For a matching signed-in invitee, configured deployments may then provision
        a first personal workspace. A provisioning failure cannot undo acceptance.

        Raises:
            InvalidInvitationError: The invitation is missing, stale, or lacks setup data.
            InvitationAccountMismatchError: The session belongs to another account.
            AccountEmailDomainSuspendedError: The email domain is suspended.
            FrozenAccountError: The email is frozen after a recent deletion.
            InvitationWorkspaceFullError: The workspace reached its member limit; the link stays valid.

        The link is resolved again under the workspace lock, so a link revoked or replaced by a
        resend after the first read never grants membership.
        """
        prepared = self.prepare_activation(command, authenticated_account_id=authenticated_account_id)
        invitation = prepared.invitation
        setup = prepared.setup
        role = prepared.role
        lookup = self._normalized_lookup(command.invitation)
        claim_id = self._tokens.claim(lookup, require_unused_membership=False)
        if claim_id is None:
            raise InvalidInvitationError

        persistence_committed = False
        result: ActivationPersistenceResult | None = None
        try:
            with self._capacity.acquire(invitation.workspace_id):
                current = self._resolve(lookup)
                if current is None or not self._same_invitation(invitation, current):
                    raise InvalidInvitationError

                # A membership restored during sign-in must not be granted again after a later removal.
                membership_consumed = self._tokens.is_membership_consumed(lookup)
                create_membership = not membership_consumed and not current.membership_exists
                if create_membership:
                    if not self._capacity.can_join(current.workspace_id, current.account_id):
                        raise InvitationWorkspaceFullError
                    self._invitation_admission.check_invitation_quota(current.workspace_id)
                if current.account_status == _PENDING_ACCOUNT_STATUS and setup is not None:
                    if not self._eligibility.has_account_capacity():
                        raise WorkspaceInvitationQuotaError(seats=True)

                result = self._accounts.activate(
                    current,
                    role=role,
                    setup=setup,
                    create_membership=create_membership,
                )
                if result is None:
                    raise InvalidInvitationError
                persistence_committed = True
                self._finalize_committed_acceptance(
                    lookup,
                    claim_id,
                    complete=lambda: self._tokens.complete_activation(lookup, claim_id),
                    workspace_id=invitation.workspace_id,
                    account_id=invitation.account_id,
                )
        except ActivationCommitOutcomeUnknownError:
            raise
        except BaseException:
            if not persistence_committed:
                self._release_claim(lookup, claim_id)
            raise
        assert result is not None
        if self._first_workspace_provisioning is not None and authenticated_account_id is not None:
            try:
                self._first_workspace_provisioning.provision_first_workspace_after_invitation(
                    authenticated_account_id, joined_workspace_id=invitation.workspace_id
                )
            except Exception:
                # Membership and token consumption have already succeeded.
                logger.exception(
                    "Could not provision a first workspace for account %s after joining workspace %s",
                    authenticated_account_id,
                    invitation.workspace_id,
                )

    def ensure_membership(self, *, account_id: str, email: str, token: str) -> bool:
        lookup = InvitationLookup(workspace_id=None, email=email, token=token)
        invitation = self._resolve(lookup)
        if invitation is None or invitation.account_id != account_id:
            return False
        claim_id = self._tokens.claim(lookup, require_unused_membership=True)
        if claim_id is None:
            return False

        persistence_committed = False
        result: ActivationPersistenceResult | None = None
        try:
            with self._capacity.acquire(invitation.workspace_id):
                current = self._resolve(lookup)
                if (
                    current is None
                    or not self._same_invitation(invitation, current)
                    or current.account_id != account_id
                ):
                    self._release_claim(lookup, claim_id)
                    return False
                if not current.membership_exists:
                    self._invitation_admission.check_invitation_quota(current.workspace_id)

                result = self._accounts.activate(
                    current,
                    role=self._membership_role(current.role),
                    setup=None,
                    create_membership=not current.membership_exists,
                )
                if result is None:
                    self._release_claim(lookup, claim_id)
                    return False
                persistence_committed = True
                self._finalize_committed_acceptance(
                    lookup,
                    claim_id,
                    complete=lambda: self._tokens.complete_membership(lookup, claim_id),
                    workspace_id=invitation.workspace_id,
                    account_id=invitation.account_id,
                )
        except ActivationCommitOutcomeUnknownError:
            raise
        except BaseException:
            if not persistence_committed:
                self._release_claim(lookup, claim_id)
            raise
        assert result is not None
        return True

    def _finalize_committed_acceptance(
        self,
        invitation: InvitationLookup,
        claim_id: str,
        *,
        complete: Callable[[], None],
        workspace_id: str,
        account_id: str,
    ) -> None:
        errors: list[Exception] = []
        try:
            self._membership_cache.invalidate(workspace_id)
        except Exception as error:
            logger.exception(
                "Failed to invalidate membership cache after invitation acceptance: workspace_id=%s",
                workspace_id,
            )
            errors.append(error)
        try:
            self._member_access_sync.sync(workspace_id, account_id)
        except Exception as error:
            logger.exception(
                "Failed to synchronize member access after invitation acceptance: workspace_id=%s, account_id=%s",
                workspace_id,
                account_id,
            )
            errors.append(error)
        if errors:
            self._release_claim(invitation, claim_id)
            raise errors[0]
        try:
            complete()
        except Exception:
            logger.exception(
                "Failed to finalize committed invitation acceptance: workspace_id=%s, account_id=%s",
                workspace_id,
                account_id,
            )
            self._release_claim(invitation, claim_id)
            raise

    def _release_claim(self, invitation: InvitationLookup, claim_id: str) -> None:
        try:
            self._tokens.release(invitation, claim_id)
        except Exception:
            logger.exception("Failed to release invitation acceptance claim")

    def prepare_activation(
        self, command: ActivationCommand, *, authenticated_account_id: str | None
    ) -> _PreparedAccountActivation:
        """Reuse invitation resolution and eligibility without consuming the token.

        This is the legacy activation policy, including its separate check()
        workspace-policy owner. Provider callers must first establish trusted
        identity, invitation/source authorization, local status, workspace policy,
        and active configuration/lease fences. Commands and matching emails alone
        do not prove that authorization. Keep the result in the same bounded
        attempt; reads and the freeze owner run before the caller's write transaction.
        """
        invitation = self._resolve(command.invitation)
        if invitation is None:
            raise InvalidInvitationError

        if authenticated_account_id is not None and authenticated_account_id != invitation.account_id:
            raise InvitationAccountMismatchError

        self._ensure_account_eligible(invitation.account_email)

        setup = self._resolve_setup(invitation, command)
        role = self._membership_role(invitation.role)

        return _PreparedAccountActivation(invitation=invitation, role=role, setup=setup, _owner=self)

    def prepare_bound_initialization(
        self,
        *,
        account_id: str,
        account_email: str,
        account_status: str,
        initialized_at: datetime | None,
        setup: AccountSetup | None,
    ) -> _PreparedBoundInitialization:
        """Check existing-account eligibility before the caller's write UoW.

        The caller must establish actual exact identity/invitation authorization,
        current configuration, verified claims, source and lease fences. These
        observations and the returned receipt do not establish any of them.
        Existing accounts consume no new seat. Already initialized pending or
        uninitialized accounts activate without overwriting their setup fields.
        """
        self._validate_initialization(
            account_id=account_id,
            account_email=account_email,
            account_status=account_status,
            initialized_at=initialized_at,
            setup=setup,
            allow_initialized_active=False,
        )

        self._ensure_account_eligible(account_email)
        prepared = _PreparedBoundInitialization(account_id, account_email, account_status, initialized_at, setup, self)
        _issued_bound_initializations.add(prepared)
        return prepared

    @staticmethod
    def _validate_initialization(
        *,
        account_id: str,
        account_email: str,
        account_status: str,
        initialized_at: datetime | None,
        setup: AccountSetup | None,
        allow_initialized_active: bool,
    ) -> None:
        """Shared original initialization validation; bound callers remain strict."""
        from constants.languages import supported_language
        from libs.account_validation import email as validate_email
        from libs.account_validation import timezone as validate_timezone

        def bounded_text(value: object) -> bool:
            try:
                return (
                    type(value) is str
                    and bool(value.strip())
                    and len(value.encode("utf-8")) <= 255
                    and not any(ord(char) < 32 or ord(char) == 127 for char in value)
                )
            except UnicodeError:
                return False

        try:
            if (
                type(account_id) is not str
                or str(UUID(account_id)) != account_id
                or not bounded_text(account_email)
                or account_status not in {"pending", "uninitialized", "active"}
                or not isinstance(account_status, str)
                or (
                    initialized_at is not None
                    and (type(initialized_at) is not datetime or initialized_at.tzinfo is not None)
                )
            ):
                raise ValueError
            validate_email(account_email)
            if initialized_at is None:
                if type(setup) is not AccountSetup or not all(
                    bounded_text(getattr(setup, attr, None)) for attr in ("name", "interface_language", "timezone")
                ):
                    raise ValueError
                supported_language(setup.interface_language)
                validate_timezone(setup.timezone)
            elif setup is not None or (account_status == "active" and not allow_initialized_active):
                raise ValueError
        except (TypeError, ValueError, AttributeError):
            raise InvalidAccountInitializationError from None

    def persist_bound_initialization(
        self, prepared: _PreparedBoundInitialization, *, account: AccountT, session: SessionT
    ) -> None:
        """Apply one preparation to a fresh, locked ORM account in a clean root UoW.

        Caller owns database freshness/row locking, binding/configuration/lease
        rechecks, commit and rollback. This helper issues no SQL, implicit flush,
        token consumption, role/member/quota change or session/finalization proof.
        Every persistence attempt consumes the receipt, including a rejected one.
        """
        if (
            type(prepared) is not _PreparedBoundInitialization
            or prepared not in _issued_bound_initializations
            or prepared._owner is not self
            or prepared._consumed
        ):
            raise InvalidAccountInitializationError
        _issued_bound_initializations.discard(prepared)
        object.__setattr__(prepared, "_consumed", True)
        self._accounts.persist_initialization(prepared, account=account, session=session)

    def _ensure_account_eligible(self, email: str) -> None:
        """Keep the original billing freeze classification in one owner."""
        freeze_type = self._eligibility.get_freeze_type(email)
        if freeze_type == "email_domain_suspended":
            raise AccountEmailDomainSuspendedError
        if freeze_type:
            raise FrozenAccountError

    def prepare_invited_initialization(
        self,
        invitation: InvitationLookup,
        *,
        setup: AccountSetup | None,
        authenticated_account_id: str | None,
    ) -> _PreparedInvitedInitialization:
        """Resolve a real invitation and prepare only its exact account fields.

        All reads close before workspace policy and the one original freeze
        check. The caller owns authenticated provider admission, fresh locking,
        token/workspace/configuration/lease rechecks and the final barrier. This
        receipt neither consumes an invitation nor authorizes session issuance.
        The token-length limit does not bound the store's decoded JSON payload.
        """
        try:
            if type(invitation) is not InvitationLookup or (
                type(invitation.token) is not str or not 0 < len(invitation.token) <= 512
            ):
                raise ValueError
            invitation.token.encode("utf-8")
            if invitation.workspace_id is not None:
                self._validate_invitation_id(invitation.workspace_id)
            if invitation.email is not None:
                self._validate_invitation_email(invitation.email)
            if authenticated_account_id is not None:
                self._validate_invitation_id(authenticated_account_id)
            resolved = self._resolve_invitation(invitation, validate_token=True)
            if resolved is None:
                raise ValueError
            observation = self._accounts.observe_invited_account(resolved)
            if observation is None:
                raise ValueError
            self._validate_initialization(
                account_id=resolved.account_id,
                account_email=resolved.account_email,
                account_status=resolved.account_status,
                initialized_at=observation.initialized_at,
                setup=setup,
                allow_initialized_active=True,
            )
        except (TypeError, ValueError, AttributeError):
            raise InvalidInvitationError from None

        if authenticated_account_id is not None and authenticated_account_id != resolved.account_id:
            raise InvitationAccountMismatchError
        self._workspace_policy.ensure_allowed(resolved.workspace_id)
        self._ensure_account_eligible(resolved.account_email)
        prepared = _PreparedInvitedInitialization(
            observation,
            resolved.account_id,
            resolved.account_email,
            resolved.account_status,
            observation.initialized_at,
            setup,
            self,
        )
        _issued_invited_initializations.add(prepared)
        return prepared

    def persist_invited_initialization(
        self, prepared: _PreparedInvitedInitialization, *, account: AccountT, session: SessionT
    ) -> None:
        """Consume a same-owner receipt and assign only in a clean caller root.

        Caller must supply a fresh locked exact Account and roll back the whole
        root on any later failure. No SQL, token/member/current/quota mutation,
        flush, commit, rollback, cache, task or external I/O occurs here.
        Initialized ACTIVE is an assignment-free no-op after the same checks.
        """
        if (
            type(prepared) is not _PreparedInvitedInitialization
            or prepared not in _issued_invited_initializations
            or prepared._owner is not self
            or prepared._consumed
        ):
            raise InvalidAccountInitializationError
        _issued_invited_initializations.discard(prepared)
        object.__setattr__(prepared, "_consumed", True)
        self._accounts.persist_initialization(prepared, account=account, session=session)

    @staticmethod
    def _validate_invitation_id(value: str) -> None:
        if type(value) is not str or str(UUID(value)) != value:
            raise ValueError

    @staticmethod
    def _validate_invitation_email(value: str) -> None:
        from libs.account_validation import email as validate_email

        if (
            type(value) is not str
            or not value.strip()
            or len(value.encode("utf-8")) > 255
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
        ):
            raise ValueError
        validate_email(value)

    def _find_invitation_token(self, invitation: InvitationLookup, *, validate_token: bool) -> InvitationToken | None:
        token = self._tokens.find(invitation)
        if validate_token and token is not None:
            if type(token) is not InvitationToken:
                raise ValueError
            self._validate_invitation_id(token.account_id)
            self._validate_invitation_id(token.workspace_id)
            self._validate_invitation_email(token.email)
            if (invitation.workspace_id is not None and token.workspace_id != invitation.workspace_id) or (
                invitation.email is not None and token.email != invitation.email
            ):
                return None
        return token

    def persist_activation(
        self, prepared: _PreparedAccountActivation, *, session: SessionT
    ) -> ActivationPersistenceResult:
        """Apply one prepared invitation inside the caller-owned transaction.

        No token consumption, commit/rollback, cache or access-sync effects occur.
        A failed attempt requires fresh preparation even after caller rollback.
        Necessary invitation/permission finalization remains the durable owner’s
        responsibility; the persistence result is not a session-issuance barrier.
        """
        if not isinstance(prepared, _PreparedAccountActivation) or prepared._owner is not self or prepared._consumed:
            raise InvalidInvitationError
        object.__setattr__(prepared, "_consumed", True)
        result = self._accounts.persist_activation(
            prepared.invitation, role=prepared.role, setup=prepared.setup, session=session
        )
        if result is None:
            raise InvalidInvitationError
        return result

    def _resolve(self, invitation: InvitationLookup) -> AccountInvitation | None:
        return self._resolve_invitation(invitation)

    def _resolve_invitation(
        self, invitation: InvitationLookup, *, validate_token: bool = False
    ) -> AccountInvitation | None:
        token = self._find_invitation_token(invitation, validate_token=validate_token)
        resolved = self._accounts.resolve(token) if token is not None else None
        if resolved is not None:
            return resolved

        if invitation.email is None or invitation.email == invitation.email.lower():
            return None

        token = self._find_invitation_token(
            InvitationLookup(
                workspace_id=invitation.workspace_id,
                email=invitation.email.lower(),
                token=invitation.token,
            ),
            validate_token=validate_token,
        )
        if token is None:
            return None
        return self._accounts.resolve(token)

    @staticmethod
    def _normalized_lookup(invitation: InvitationLookup) -> InvitationLookup:
        return InvitationLookup(
            workspace_id=invitation.workspace_id,
            email=invitation.email.lower() if invitation.email else None,
            token=invitation.token,
        )

    @staticmethod
    def _same_invitation(expected: AccountInvitation, current: AccountInvitation) -> bool:
        return current.account_id == expected.account_id and current.workspace_id == expected.workspace_id

    @staticmethod
    def _membership_role(role: str | None) -> str:
        if role is not None and role in _NON_OWNER_ROLES:
            return role
        return _DEFAULT_ROLE

    @staticmethod
    def _requires_setup(invitation: AccountInvitation) -> bool:
        if invitation.requires_setup is not None:
            return invitation.requires_setup
        return invitation.account_status == _PENDING_ACCOUNT_STATUS

    @classmethod
    def _resolve_setup(cls, invitation: AccountInvitation, command: ActivationCommand) -> AccountSetup | None:
        if not cls._requires_setup(invitation):
            return None
        if not command.name or not command.interface_language or not command.timezone:
            raise InvalidInvitationError
        return AccountSetup(
            name=command.name,
            interface_language=command.interface_language,
            timezone=command.timezone,
        )
