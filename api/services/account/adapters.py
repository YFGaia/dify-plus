"""Infrastructure adapters shared by account application services."""

import json
import logging
import secrets
import uuid
from collections.abc import Generator, Sequence
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from math import isfinite
from time import monotonic, time
from typing import Any, assert_never, override
from uuid import UUID
from weakref import WeakKeyDictionary

from pydantic import TypeAdapter, ValidationError
from redis import RedisError
from redis.crc import key_slot
from sqlalchemy.orm import Session, sessionmaker
from werkzeug.exceptions import Unauthorized

from configs import dify_config
from enums import DeploymentEdition
from enums.account import TenantAccountRole
from extensions.ext_redis import RedisClientWrapper
from extensions.redis_names import serialize_redis_name
from libs.account_validation import timezone as validate_timezone
from libs.datetime_utils import naive_utc_now
from libs.helper import RateLimiter, TokenManager
from libs.workspace_permission import check_workspace_member_invite_permission
from models.account import Account, AccountStatus
from repositories.account.repository import SQLAlchemyAccountRepository
from repositories.workspace.workspace_repository import read_local_workspace_permission
from services.account.login_adapters import DeploymentConsoleAuthPolicyGateway
from services.account_activation_service import (
    AccountActivationEligibility,
    InvitationTokenStore,
    WorkspaceInvitePolicy,
    WorkspaceMemberAccessSync,
    WorkspaceMembershipCache,
)
from services.account_change_email_ports import (
    AccountEmailPolicyGateway,
    ChangeEmailCodeGenerator,
    ChangeEmailNotificationGateway,
    ChangeEmailSecurityGateway,
    ChangeEmailSendLimiter,
    ChangeEmailTokenGateway,
)
from services.account_deletion_feedback_service import AccountDeletionFeedbackGateway
from services.account_education_service import AccountEducationGateway
from services.account_errors import (
    AccountApplicationError,
    AccountDeletionRateLimitError,
    EducationActivationFailedError,
    EducationRequestInProgressError,
    EducationVerificationFailedError,
)
from services.account_ports import (
    AccountDeletionScheduler,
    AccountDeletionSyncGateway,
    AccountDeletionVerificationGateway,
    AccountDeletionVerificationNotifier,
)
from services.account_security_gateway import RedisAccountEmailSecurityGateway
from services.billing_client import billing
from services.billing_service import BillingService
from services.enterprise.account_deletion_sync import sync_account_deletion_memberships
from services.enterprise.enterprise_service import try_join_default_workspace
from services.entities.account_activation_entities import (
    InvitationAuthority,
    InvitationConsumptionReadback,
    InvitationConsumptionRecovery,
    InvitationConsumptionResult,
    InvitationLookup,
    InvitationObservationResult,
    InvitationRecoveryBinding,
    InvitationToken,
    PendingWorkspaceInvitation,
    VersionedInvitationObservation,
    VersionedInvitationPayload,
)
from services.entities.account_entities import (
    AccountChangeEmailNewEmailToken,
    AccountChangeEmailNewEmailVerifiedToken,
    AccountChangeEmailOldEmailToken,
    AccountChangeEmailOldEmailVerifiedToken,
    AccountChangeEmailPhase,
    AccountChangeEmailTokenData,
    AccountDeletionChallenge,
    AccountEducationActivation,
    AccountEducationAutocomplete,
    AccountEducationEligible,
    AccountEducationNotEligible,
    AccountEducationStatus,
    AccountEducationVerification,
)
from services.entities.auth_entities import (
    ChangeEmailNewEmailToken,
    ChangeEmailNewEmailVerifiedToken,
    ChangeEmailOldEmailToken,
    ChangeEmailOldEmailVerifiedToken,
    ChangeEmailTokenData,
)
from services.errors.billing import UnknownErrorReason
from services.invitation_issuance_service_extend import _reviewed_connection, _reviewed_pool
from services.system_feature_service import SystemFeatureService
from services.telemetry_service import CommunityTelemetryService
from tasks.delete_account_task import delete_account_task
from tasks.mail_account_deletion_task import send_account_deletion_verification_code
from tasks.mail_change_mail_task import send_change_mail_completed_notification_task, send_change_mail_task

logger = logging.getLogger(__name__)

_invitation_token_adapter = TypeAdapter(InvitationToken)
_change_email_token_adapter: TypeAdapter[ChangeEmailTokenData] = TypeAdapter(ChangeEmailTokenData)

_CHANGE_EMAIL_RATE_LIMIT_ATTEMPTS = 1
_CHANGE_EMAIL_RATE_LIMIT_SECONDS = 60
_ACCOUNT_DELETION_RATE_LIMIT_ATTEMPTS = 1
_ACCOUNT_DELETION_RATE_LIMIT_SECONDS = 60
_ACCOUNT_LAST_ACTIVE_REFRESH_INTERVAL = timedelta(minutes=10)

_RELEASE_INVITATION_ACCEPTANCE_LUA = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
return redis.call('DEL', KEYS[1])
"""

_REVOKE_INVITATION_SUBJECT_LUA = """
local ttl = redis.call('PTTL', KEYS[1])
if ttl <= 0 then ttl = tonumber(ARGV[1]) end
redis.call('SET', KEYS[1], 'revoked', 'PX', ttl)
return ttl
"""

# Every invitation script touches exactly one key. The acceptance-claim, source,
# membership-marker and subject-state keys share no hash tag (the source key
# formats predate hash tags and cannot be renamed while invitations are
# pending), so a multi-key script is rejected by Redis Cluster as cross-slot.
_REVOKE_ACCEPTED_INVITATION_SUBJECT_LUA = """
local state = redis.call('GET', KEYS[1])
if state and state ~= ARGV[1] and state ~= 'revoked' then return 0 end
local ttl = redis.call('PTTL', KEYS[1])
if ttl <= 0 then ttl = tonumber(ARGV[2]) end
redis.call('SET', KEYS[1], 'revoked', 'PX', ttl)
return 1
"""


class AccountIdentityGateway:
    """Materialize framework identities while the repositories own their Sessions."""

    def __init__(
        self,
        *,
        accounts: SQLAlchemyAccountRepository,
        redis: RedisClientWrapper,
    ) -> None:
        self._accounts = accounts
        self._redis = redis

    def get_account_by_id(self, account_id: str) -> Account | None:
        return self._accounts.get_model(account_id)

    def get_account_for_workspace(self, account_id: str, workspace_id: str) -> Account | None:
        return self._accounts.get_workspace_identity(account_id, workspace_id)

    def get_account_by_email(self, email: str, *, case_fallback: bool = False) -> Account | None:
        return self._accounts.find_identity(email, case_fallback=case_fallback)

    def load_user(self, account_id: str) -> Account | None:
        """Load a session identity that has an active workspace; ``None`` when it has none."""
        now = naive_utc_now()
        return self._admit(self._accounts.load_identity(account_id, now=now), now)

    def load_account(self, account_id: str) -> Account | None:
        """Load a session identity for account-scoped resources without resolving a workspace.

        Workspace memberships are neither read nor changed. Banned accounts are refused and
        activity is recorded as for ``load_user``.

        Raises:
            Unauthorized: The account is banned.
        """
        return self._admit(self._accounts.get_model(account_id), naive_utc_now())

    def _admit(self, account: Account | None, now: datetime) -> Account | None:
        if account is None:
            return None
        account_id = account.id
        if account.status == AccountStatus.BANNED:
            raise Unauthorized("Account is banned.")
        before = now - _ACCOUNT_LAST_ACTIVE_REFRESH_INTERVAL
        if account.last_active_at < before:
            try:
                should_refresh = self._redis.set(
                    f"account_last_active_refresh:{account_id}",
                    1,
                    ex=int(_ACCOUNT_LAST_ACTIVE_REFRESH_INTERVAL.total_seconds()),
                    nx=True,
                )
            except RedisError:
                should_refresh = True
            if should_refresh:
                self._accounts.touch_activity(account_id, now=now, before=before, touch_updated_at=True)
                account.last_active_at = now
        return account


class DeploymentAccountLifecyclePolicy(DeploymentConsoleAuthPolicyGateway):
    def __init__(self) -> None:
        super().__init__(billing_enabled=dify_config.DEPLOYMENT_EDITION == DeploymentEdition.CLOUD)

    def validate_timezone(self, timezone: str) -> str:
        return validate_timezone(timezone)

    def try_join_default_workspace(self, account_id: str) -> None:
        if dify_config.DEPLOYMENT_EDITION == DeploymentEdition.ENTERPRISE:
            try_join_default_workspace(account_id)


class InstallationTelemetryGateway:
    def __init__(self, *, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def report(self) -> None:
        try:
            with self._session_factory() as session:
                CommunityTelemetryService.report_install(session=session)
        except Exception:
            logger.debug("Failed to report install telemetry", exc_info=True)


# EVAL receives already serialized physical byte keys. No legacy scalar key is used.
_INVITATION_OBSERVE = """
local kind = redis.call('TYPE', KEYS[1]).ok
if kind == 'none' then return {'absent_or_expired'} end
if kind ~= 'string' then return {'invalid'} end
local ttl = redis.call('PTTL', KEYS[1])
if ttl == -1 then return {'invalid'} end
if ttl <= 0 then return {'absent_or_expired'} end
if redis.call('STRLEN', KEYS[1]) > 8192 then return {'invalid'} end
return {'observed', redis.call('GET', KEYS[1]), ttl}
"""
_INVITATION_CONSUME = """
local receipt_type = redis.call('TYPE', KEYS[2]).ok
local token_type = redis.call('TYPE', KEYS[1]).ok
if receipt_type ~= 'none' then
    if receipt_type == 'string' and redis.call('PTTL', KEYS[2]) > 0
        and redis.call('GET', KEYS[2]) == ARGV[2] and token_type == 'none' then
        return 'replayed'
    end
    return 'receipt_conflict'
end
if token_type ~= 'string' then return 'unknown' end
if redis.call('PTTL', KEYS[1]) <= 0 then return 'unknown' end
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 'mismatch' end
redis.call('SET', KEYS[2], ARGV[2], 'EX', ARGV[3], 'NX')
redis.call('DEL', KEYS[1])
return 'consumed'
"""
_INVITATION_READBACK = """
local receipt_type = redis.call('TYPE', KEYS[2]).ok
local token_type = redis.call('TYPE', KEYS[1]).ok
if receipt_type ~= 'none' then
    if receipt_type == 'string' and redis.call('PTTL', KEYS[2]) > 0
        and redis.call('GET', KEYS[2]) == ARGV[2] and token_type == 'none' then
        return 'confirmed'
    end
    return 'unknown'
end
if token_type == 'string' and redis.call('PTTL', KEYS[1]) > 0
    and redis.call('GET', KEYS[1]) == ARGV[1] then return 'not_confirmed' end
return 'unknown'
"""


class _InvitationStorageUncertain(Exception):  # noqa: N818 - retained recovery outcome
    """Fixed private-storage failure; never contains Redis exception details."""


_INVITATION_RECOVERY_MAX_SECONDS = 30.0


def _invitation_recovery_remaining(deadline: float) -> float:
    if type(deadline) not in (int, float) or not isfinite(deadline):
        raise _InvitationStorageUncertain("invitation_storage_uncertain")
    remaining = deadline - monotonic()
    if not 0 < remaining <= _INVITATION_RECOVERY_MAX_SECONDS:
        raise _InvitationStorageUncertain("invitation_storage_uncertain")
    return remaining


def _invitation_uuid(value: object, *, token: bool = False) -> bool:
    if type(value) is not str or len(value) != 36:
        return False
    try:
        parsed = UUID(value)
        return str(parsed) == value and (not token or parsed.version == 4)
    except ValueError:
        return False


def _invitation_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _invitation_constant(value: str) -> None:
    raise ValueError


def _invitation_depth(value: Any, depth: int = 1) -> None:
    if depth > 4:
        raise ValueError
    if type(value) is dict:
        for child in value.values():
            _invitation_depth(child, depth + 1)
    elif type(value) is list:
        for child in value:
            _invitation_depth(child, depth + 1)


def _parse_versioned_invitation(raw: bytes, token: str) -> tuple[str, VersionedInvitationPayload | None]:
    """Strict v1 parser, deliberately independent of the permissive legacy DTOs."""
    from libs.account_validation import email as validate_email

    try:
        if type(raw) is not bytes or len(raw) > 8192:
            raise ValueError
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_invitation_pairs, parse_constant=_invitation_constant)
        _invitation_depth(data)
        legacy = {"account_id", "email", "workspace_id", "role", "requires_setup"}
        if type(data) is not dict or set(data) not in (legacy, legacy | {"invitation_authority"}):
            raise ValueError
        if not _invitation_uuid(data["account_id"]) or not _invitation_uuid(data["workspace_id"]):
            raise ValueError
        for name in ("email", "role"):
            value = data[name]
            if type(value) is not str or not value.strip() or len(value.encode("utf-8")) > 255:
                raise ValueError
        validate_email(data["email"])
        if type(data["requires_setup"]) is not bool:
            raise ValueError
        if "invitation_authority" not in data:
            return "capability_stale", None
        authority = data["invitation_authority"]
        if type(authority) is not dict or type(authority.get("schema_version")) is not int:
            raise ValueError
        if authority["schema_version"] != 1:
            return "unsupported_version", None
        if set(authority) != {
            "schema_version",
            "issuance_id",
            "lifecycle_id",
            "lifecycle_epoch",
            "token_digest",
            "join_id_at_issue",
        }:
            raise ValueError
        if not all(_invitation_uuid(authority[name]) for name in ("issuance_id", "lifecycle_id")):
            raise ValueError
        if authority["join_id_at_issue"] is not None and not _invitation_uuid(authority["join_id_at_issue"]):
            raise ValueError
        if type(authority["lifecycle_epoch"]) is not int or not 1 <= authority["lifecycle_epoch"] <= 2**53 - 1:
            raise ValueError
        if (
            type(authority["token_digest"]) is not str
            or authority["token_digest"] != sha256(token.encode()).hexdigest()
        ):
            raise ValueError
        return "observed", VersionedInvitationPayload(
            account_id=data["account_id"],
            email=data["email"],
            workspace_id=data["workspace_id"],
            role=data["role"],
            requires_setup=data["requires_setup"],
            invitation_authority=InvitationAuthority(**authority),
        )
    except (ValueError, TypeError, RecursionError):
        return "invalid", None


class RedisInvitationTokenStore(InvitationTokenStore):
    def __init__(self, *, redis: RedisClientWrapper) -> None:
        self._redis = redis
        self._observations: WeakKeyDictionary[VersionedInvitationObservation, tuple[Any, ...]] = WeakKeyDictionary()

    def can_consume_versioned_invitation(self, token: str) -> bool:
        """Under the workspace lock, reject revoked, superseded, accepted or already claimed links."""
        from libs.sensitive_redis import sensitive_redis_call

        lookup = InvitationLookup(workspace_id=None, email=None, token=token)
        with sensitive_redis_call():
            return (
                self.find(lookup) is not None
                and not self.is_membership_consumed(lookup)
                and self._redis.get(self._acceptance_claim_key(token)) is None
            )

    def _strong_eval(self, script: str, keys: tuple[bytes, ...], *args: bytes | int) -> Any:
        signal = None
        try:
            from libs.sensitive_redis import sensitive_redis_call

            with sensitive_redis_call():
                result = self._redis.eval(script, len(keys), *keys, *args)
            return result
        except KeyboardInterrupt:
            signal = "interrupt"
        except SystemExit:
            signal = "exit"
        except BaseException:
            signal = "error"
        # Leave both context and handler before raising, clearing raw exception chains.
        del script, keys, args
        result = None
        if signal == "interrupt":
            raise KeyboardInterrupt("sensitive Redis call interrupted") from None
        if signal == "exit":
            raise SystemExit(1) from None
        raise _InvitationStorageUncertain("invitation_storage_uncertain") from None

    @staticmethod
    def _observation_binding(observation: VersionedInvitationObservation) -> tuple[Any, ...]:
        payload = observation.payload
        authority = payload.invitation_authority
        values = (
            payload.account_id,
            payload.email,
            payload.workspace_id,
            payload.role,
            payload.requires_setup,
            authority.schema_version,
            authority.issuance_id,
            authority.lifecycle_id,
            authority.lifecycle_epoch,
            authority.token_digest,
            authority.join_id_at_issue,
            observation.ttl_ms,
            observation.payload_digest,
            observation.key_digest,
            observation._raw,
            observation._physical_key,
            observation._prefix,
        )
        return tuple((type(value), value) for value in values)

    def observe_versioned_invitation(self, token: str) -> InvitationObservationResult:
        if not _invitation_uuid(token, token=True):
            return InvitationObservationResult("invalid")
        try:
            prefix = self._redis._get_prefix()
            if type(prefix) is not str:
                return InvitationObservationResult("unavailable")
            key = serialize_redis_name(self._invitation_token_key(token), prefix).encode("utf-8")
            response = self._strong_eval(_INVITATION_OBSERVE, (key,))
        except Exception:
            return InvitationObservationResult("unavailable")
        if type(response) is not list or not response:
            return InvitationObservationResult("unknown")
        if response in ([b"absent_or_expired"], [b"invalid"]):
            return InvitationObservationResult("invalid" if response[0] == b"invalid" else "absent_or_expired")
        if len(response) != 3 or response[0] != b"observed":
            return InvitationObservationResult("unknown")
        raw, ttl = response[1:]
        if type(ttl) is not int or ttl <= 0:
            return InvitationObservationResult("invalid")
        status, payload = _parse_versioned_invitation(raw, token)
        if payload is None:
            return InvitationObservationResult(status)
        observation = VersionedInvitationObservation(
            payload, ttl, sha256(raw).hexdigest(), sha256(key).hexdigest(), raw, key, prefix
        )
        self._observations[observation] = self._observation_binding(observation)
        return InvitationObservationResult("observed", observation)

    def _consumption_arguments(
        self, observation: VersionedInvitationObservation, operation_id: str
    ) -> tuple[tuple[bytes, bytes], bytes]:
        if (
            type(observation) is not VersionedInvitationObservation
            or self._observations.get(observation) != self._observation_binding(observation)
            or not _invitation_uuid(operation_id)
            or self._redis._get_prefix() != observation._prefix
            or sha256(observation._raw).hexdigest() != observation.payload_digest
            or sha256(observation._physical_key).hexdigest() != observation.key_digest
        ):
            raise _InvitationStorageUncertain("invitation_storage_uncertain")
        key = observation._physical_key
        base = serialize_redis_name(
            f"member_invite:receipt:{observation.key_digest}:{operation_id}:", observation._prefix
        ).encode("utf-8")
        slot = key_slot(key)
        receipt_key = next(
            (candidate for i in range(65536) if key_slot(candidate := base + i.to_bytes(2, "big")) == slot), None
        )
        if receipt_key is None or key == receipt_key or key_slot(receipt_key) != key_slot(key):
            raise _InvitationStorageUncertain("invitation_storage_uncertain")
        payload = observation.payload
        authority = payload.invitation_authority
        receipt = {
            "schema_version": 1,
            "status": "consumed",
            "operation_id": operation_id,
            "issuance_id": authority.issuance_id,
            "lifecycle_id": authority.lifecycle_id,
            "lifecycle_epoch": authority.lifecycle_epoch,
            "account_id": payload.account_id,
            "workspace_id": payload.workspace_id,
            "join_id_at_issue": authority.join_id_at_issue,
            "token_digest": authority.token_digest,
            "payload_digest": observation.payload_digest,
            "key_digest": observation.key_digest,
        }
        return (key, receipt_key), json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode("utf-8")

    def consume_versioned_invitation(
        self, observation: VersionedInvitationObservation, *, operation_id: str, receipt_ttl_seconds: int
    ) -> InvitationConsumptionResult:
        if type(receipt_ttl_seconds) is not int or not 1 <= receipt_ttl_seconds <= 604800:
            return InvitationConsumptionResult("unavailable")
        try:
            keys, receipt = self._consumption_arguments(observation, operation_id)
        except Exception:
            return InvitationConsumptionResult("unavailable")
        try:
            result = self._strong_eval(_INVITATION_CONSUME, keys, observation._raw, receipt, receipt_ttl_seconds)
        except Exception:
            return InvitationConsumptionResult("unknown")
        statuses = {
            b"consumed": "consumed",
            b"replayed": "replayed",
            b"mismatch": "mismatch",
            b"receipt_conflict": "receipt_conflict",
        }
        return InvitationConsumptionResult(statuses.get(result, "unknown") if type(result) is bytes else "unknown")

    def read_invitation_consumption(
        self, observation: VersionedInvitationObservation, *, operation_id: str
    ) -> InvitationConsumptionReadback:
        try:
            keys, receipt = self._consumption_arguments(observation, operation_id)
        except Exception:
            return InvitationConsumptionReadback("unavailable")
        try:
            result = self._strong_eval(_INVITATION_READBACK, keys, observation._raw, receipt)
        except Exception:
            return InvitationConsumptionReadback("unknown")
        statuses = {b"confirmed": "confirmed", b"not_confirmed": "not_confirmed"}
        return InvitationConsumptionReadback(statuses.get(result, "unknown") if type(result) is bytes else "unknown")

    def _recovery_arguments(
        self,
        recovery: InvitationConsumptionRecovery,
        token: str,
        trusted_attempt: InvitationRecoveryBinding,
    ) -> tuple[tuple[bytes, bytes], bytes, bytes]:
        # These facts are supplied by the trusted durable-operation caller, not
        # reconstructed from request claims. No observation is minted/registered.
        if (
            type(recovery) is not InvitationConsumptionRecovery
            or type(trusted_attempt) is not InvitationRecoveryBinding
        ):
            raise _InvitationStorageUncertain("invitation_storage_uncertain")
        _invitation_recovery_remaining(recovery.deadline_monotonic)
        for name in ("namespace_id", "identity_id", "account_id", "workspace_id"):
            value = getattr(recovery, name)
            if not _invitation_uuid(value) or value != getattr(trusted_attempt, name):
                raise _InvitationStorageUncertain("invitation_storage_uncertain")
        if (
            not _invitation_uuid(token, token=True)
            or not _invitation_uuid(recovery.operation_id, token=True)
            or type(recovery.payload_json) is not str
            or type(recovery.payload_digest) is not str
            or type(recovery.expected_receipt) is not bytes
        ):
            raise _InvitationStorageUncertain("invitation_storage_uncertain")
        raw = recovery.payload_json.encode("utf-8")
        if sha256(raw).hexdigest() != recovery.payload_digest:
            raise _InvitationStorageUncertain("invitation_storage_uncertain")
        status, payload = _parse_versioned_invitation(raw, token)
        if (
            status != "observed"
            or payload is None
            or payload.account_id != recovery.account_id
            or payload.workspace_id != recovery.workspace_id
        ):
            raise _InvitationStorageUncertain("invitation_storage_uncertain")
        prefix = self._redis._get_prefix()
        if type(prefix) is not str:
            raise _InvitationStorageUncertain("invitation_storage_uncertain")
        key = serialize_redis_name(self._invitation_token_key(token), prefix).encode("utf-8")
        key_digest = sha256(key).hexdigest()
        authority = payload.invitation_authority
        receipt = {
            "schema_version": 1,
            "status": "consumed",
            "operation_id": recovery.operation_id,
            "issuance_id": authority.issuance_id,
            "lifecycle_id": authority.lifecycle_id,
            "lifecycle_epoch": authority.lifecycle_epoch,
            "account_id": payload.account_id,
            "workspace_id": payload.workspace_id,
            "join_id_at_issue": authority.join_id_at_issue,
            "token_digest": authority.token_digest,
            "payload_digest": recovery.payload_digest,
            "key_digest": key_digest,
        }
        expected = json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode("utf-8")
        # Byte equality also rejects duplicate/extra keys and noncanonical receipt
        # encodings. Prefix drift changes key_digest and is rejected before I/O.
        if expected != recovery.expected_receipt:
            raise _InvitationStorageUncertain("invitation_storage_uncertain")
        base = serialize_redis_name(f"member_invite:receipt:{key_digest}:{recovery.operation_id}:", prefix).encode(
            "utf-8"
        )
        slot = key_slot(key)
        receipt_key = next(
            (candidate for i in range(65536) if key_slot(candidate := base + i.to_bytes(2, "big")) == slot), None
        )
        if receipt_key is None or key == receipt_key or key_slot(receipt_key) != slot:
            raise _InvitationStorageUncertain("invitation_storage_uncertain")
        _invitation_recovery_remaining(recovery.deadline_monotonic)
        return (key, receipt_key), raw, expected

    def _read_recovery_once(
        self, keys: tuple[bytes, bytes], raw: bytes, receipt: bytes, deadline: float
    ) -> InvitationConsumptionReadback:
        connection = None
        signal = None
        completed = False
        clean = False
        try:
            from libs.sensitive_redis import sensitive_redis_call

            with sensitive_redis_call():
                _invitation_recovery_remaining(deadline)
                pool, cluster = _reviewed_pool(self._redis._require_client(), keys[0])
                try:
                    connection = pool.get_connection()
                    _reviewed_connection(connection, pool, cluster)
                    remaining = _invitation_recovery_remaining(deadline)
                    old_timeout = connection._sock.gettimeout()
                    timeout = min(old_timeout, remaining) if old_timeout is not None and old_timeout > 0 else remaining
                    connection._sock.settimeout(timeout)
                    packed = connection.pack_command("EVAL", _INVITATION_READBACK, 2, *keys, raw, receipt)
                    _invitation_recovery_remaining(deadline)
                    connection.send_packed_command(packed, check_health=False)
                    remaining = _invitation_recovery_remaining(deadline)
                    connection._sock.settimeout(min(timeout, remaining))
                    result = connection.read_response(disable_decoding=True, disconnect_on_error=True)
                    _invitation_recovery_remaining(deadline)
                    completed = True
                except KeyboardInterrupt:
                    signal = "interrupt"
                    raise
                except SystemExit:
                    signal = "exit"
                    raise
                finally:
                    if connection is not None:
                        try:
                            connection.disconnect()
                            if connection._sock is not None:
                                raise _InvitationStorageUncertain("invitation_storage_uncertain")
                        except BaseException:
                            connection.mark_for_reconnect()
                            raise
                        finally:
                            pool.release(connection)
                    clean = True
            if signal is None:
                return InvitationConsumptionReadback(
                    "confirmed"
                    if completed and clean and type(result) is bytes and result == b"confirmed"
                    else "unknown"
                )
        except KeyboardInterrupt:
            signal = signal or "interrupt"
        except SystemExit:
            signal = signal or "exit"
        except Exception:
            clean = False  # Never expose transport or invitation contents in error logs.
        del keys, raw, receipt, connection
        if signal == "interrupt":
            raise KeyboardInterrupt("invitation recovery interrupted") from None
        if signal == "exit":
            raise SystemExit(1) from None
        return InvitationConsumptionReadback("unknown")

    def recover_invitation_consumption(
        self,
        recovery: InvitationConsumptionRecovery,
        *,
        token: str,
        trusted_attempt: InvitationRecoveryBinding,
    ) -> InvitationConsumptionReadback:
        """Read-only fresh-process recovery; never admits or consumes membership."""
        signal = None
        try:
            keys, raw, receipt = self._recovery_arguments(recovery, token, trusted_attempt)
        except KeyboardInterrupt:
            signal = "interrupt"
        except SystemExit:
            signal = "exit"
        except Exception:
            return InvitationConsumptionReadback("unavailable")
        else:
            return self._read_recovery_once(keys, raw, receipt, recovery.deadline_monotonic)
        del recovery, token, trusted_attempt
        if signal == "interrupt":
            raise KeyboardInterrupt("invitation recovery interrupted") from None
        raise SystemExit(1) from None

    def create(self, invitation: InvitationToken, *, pending_delivery: bool = False) -> str:
        """Issue a link and index it under its workspace; no link stays live without its index entry.

        Raises:
            RedisError: The link or its index entry could not be written; nothing stays live.
        """
        token = str(uuid.uuid4())
        expiry_seconds = dify_config.INVITE_EXPIRY_HOURS * 60 * 60
        token_key = self._invitation_token_key(token)
        self._redis.setex(token_key, expiry_seconds, _invitation_token_adapter.dump_json(invitation))
        self.index(invitation, token=token, pending_delivery=pending_delivery)
        return token

    def index(self, invitation: InvitationToken, *, token: str, pending_delivery: bool) -> None:
        """Index an already published token or discard it on failure, retaining earlier links."""
        expiry_seconds = dify_config.INVITE_EXPIRY_HOURS * 60 * 60
        token_key = self._invitation_token_key(token)
        try:
            now = time()
            key = self._pending_workspace_key(invitation.workspace_id)
            self._redis.zremrangebyscore(key, "-inf", now)
            self._redis.zadd(key, {token: now + expiry_seconds})
            self._redis.expire(key, expiry_seconds)
            if not pending_delivery:
                self._redis.setex(
                    self._subject_state_key(invitation.workspace_id, invitation.account_id), expiry_seconds, token
                )
        except RedisError:
            try:
                self._redis.delete(token_key)
            except RedisError:
                logger.warning("Could not remove an unindexed invitation link", exc_info=True)
            raise

    def list_pending(self, workspace_id: str) -> tuple[PendingWorkspaceInvitation, ...]:
        """Return live invitations for this workspace with the latest outstanding link per email."""
        entries = self._redis.zrangebyscore_withscores(self._pending_workspace_key(workspace_id), f"({time()}", "+inf")
        pending: dict[str, PendingWorkspaceInvitation] = {}
        for token_bytes, expiry in reversed(entries):
            lookup = InvitationLookup(workspace_id=None, email=None, token=token_bytes.decode())
            invitation = self.find(lookup)
            if (
                invitation is not None
                and invitation.workspace_id == workspace_id
                and invitation.role is not None
                and invitation.role != TenantAccountRole.OWNER
                and TenantAccountRole.is_valid_role(invitation.role)
                and invitation.email.lower() not in pending
                and not self.is_membership_consumed(lookup)
            ):
                pending[invitation.email.lower()] = PendingWorkspaceInvitation(
                    account_id=invitation.account_id,
                    email=invitation.email,
                    role=TenantAccountRole(invitation.role),
                    expires_at=datetime.fromtimestamp(expiry, UTC),
                )
        return tuple(pending.values())

    def revoke_pending(self, workspace_id: str, email: str, *, account_id: str | None, keep_token: str | None) -> None:
        """Invalidate every invitation link for this email or account in the workspace except ``keep_token``.

        Indexed links are deleted. Links issued before every link was indexed cannot be found by
        email, so the account is also marked: from now on only indexed links are accepted for it.
        """
        if account_id is not None:
            if keep_token is not None:
                self._redis.setex(
                    self._subject_state_key(workspace_id, account_id),
                    dify_config.INVITE_EXPIRY_HOURS * 3600,
                    keep_token,
                )
            else:
                self.revoke_subject(workspace_id, account_id)
            self._redis.setex(
                self._unindexed_revoked_key(workspace_id, account_id), dify_config.INVITE_EXPIRY_HOURS * 60 * 60, "1"
            )
        key = self._pending_workspace_key(workspace_id)
        normalized_email = email.lower()
        tokens = [token_bytes.decode() for token_bytes, _ in self._redis.zrangebyscore_withscores(key, "-inf", "+inf")]
        for token in tokens:
            invitation = self._read_token(token)
            if token != keep_token and (
                invitation is None
                or (
                    invitation.workspace_id == workspace_id
                    and (invitation.email.lower() == normalized_email or invitation.account_id == account_id)
                )
            ):
                self._discard(key, token)

    def discard(self, workspace_id: str, token: str) -> None:
        """Delete one issued link and its index entry."""
        self._discard(self._pending_workspace_key(workspace_id), token)

    def _discard(self, key: str, token: str) -> None:
        self._redis.delete(self._invitation_token_key(token))
        self._redis.zrem(key, token)

    def _read_token(self, token: str) -> InvitationToken | None:
        data = self._redis.get(self._invitation_token_key(token))
        return _invitation_token_adapter.validate_json(data) if data is not None else None

    @staticmethod
    def _pending_workspace_key(workspace_id: str) -> str:
        return f"member_invite:pending:{workspace_id}"

    def acquire_workspace_admission(self, workspace_id: str) -> AbstractContextManager[object]:
        return self._redis.lock(f"workspace_member_invite:{workspace_id}", timeout=60)

    @override
    def find(self, invitation: InvitationLookup) -> InvitationToken | None:
        token = self._find_source(invitation)
        if token is None:
            return None
        if not self._is_subject_token_valid(token.workspace_id, token.account_id, invitation.token):
            return None
        if self._is_unindexed_revoked(token) and not self._is_indexed(token.workspace_id, invitation.token):
            return None
        return token

    @override
    def revoke_subject(self, workspace_id: str, account_id: str) -> None:
        self._redis.register_script(_REVOKE_INVITATION_SUBJECT_LUA)(
            keys=[self._subject_state_key(workspace_id, account_id)],
            args=[self._maximum_ttl_ms()],
        )

    def is_subject_revoked(self, workspace_id: str, account_id: str) -> bool:
        state = self._redis.get(self._subject_state_key(workspace_id, account_id))
        if isinstance(state, bytes):
            state = state.decode("utf-8")
        return state == "revoked"

    def _is_subject_token_valid(self, workspace_id: str, account_id: str, token: str) -> bool:
        state = self._redis.get(self._subject_state_key(workspace_id, account_id))
        if state is None:
            # Invitations issued before subject-scoped state was introduced
            # remain usable until the first successful acceptance or removal.
            return True
        if isinstance(state, bytes):
            state = state.decode("utf-8")
        return state == token

    @override
    def claim(self, invitation: InvitationLookup, *, require_unused_membership: bool) -> str | None:
        if require_unused_membership and self.is_membership_consumed(invitation):
            return None
        ttl = self._redis.pttl(self._source_key(invitation))
        if ttl <= 0:
            return None
        claim_id = f"claim:{uuid.uuid4()}"
        claimed = self._redis.set(
            self._acceptance_claim_key(invitation.token),
            claim_id,
            nx=True,
            px=ttl,
        )
        if not claimed:
            return None
        if require_unused_membership:
            try:
                membership_consumed = self.is_membership_consumed(invitation)
            except BaseException:
                self.release(invitation, claim_id)
                raise
            if membership_consumed:
                self.release(invitation, claim_id)
                return None
        return claim_id

    @override
    def release(self, invitation: InvitationLookup, claim_id: str) -> None:
        self._redis.register_script(_RELEASE_INVITATION_ACCEPTANCE_LUA)(
            keys=[self._acceptance_claim_key(invitation.token)],
            args=[claim_id],
        )

    @override
    def complete_activation(self, invitation: InvitationLookup, claim_id: str) -> None:
        self._complete(invitation, claim_id, membership=False)

    @override
    def complete_membership(self, invitation: InvitationLookup, claim_id: str) -> None:
        self._complete(invitation, claim_id, membership=True)

    def _is_unindexed_revoked(self, token: InvitationToken) -> bool:
        return self._redis.get(self._unindexed_revoked_key(token.workspace_id, token.account_id)) == b"1"

    def _is_indexed(self, workspace_id: str, token: str) -> bool:
        entries = self._redis.zrangebyscore_withscores(self._pending_workspace_key(workspace_id), "-inf", "+inf")
        return any(entry.decode() == token for entry, _ in entries)

    @staticmethod
    def _unindexed_revoked_key(workspace_id: str, account_id: str) -> str:
        return f"member_invite:unindexed_revoked:{workspace_id}:{account_id}"

    @override
    def is_membership_consumed(self, invitation: InvitationLookup) -> bool:
        return self._redis.get(self._membership_used_key(invitation.token)) in {b"1", "1"}

    def _complete(self, invitation: InvitationLookup, claim_id: str, *, membership: bool) -> None:
        """Record a committed acceptance using single-key Redis operations only.

        The keys involved live in different Redis Cluster hash slots, so the
        steps are not atomic as a group. The acceptance claim is the ownership
        fence instead: it is created for the source token's remaining lifetime
        and only its owner deletes it, so while this call runs no other
        acceptance of the same token can interleave. Each step is individually
        atomic and they are ordered so that an interruption fails closed:

        - Membership: the ``membership_used`` marker is written first, then the
          claim is released. The source and the subject state are left intact so
          the same token still passes ``find`` and can complete activation once;
          the marker stops that activation, and later sign-ins, from granting
          membership again. If the marker write fails, nothing has changed.
        - Activation: the subject state is revoked first (a compare-and-set that
          never overwrites a newer invitation's token), which alone makes the
          token unusable. Deleting the source and releasing the claim are
          cleanup; their failures are logged and not raised because the
          invitation is already consumed, and the keys expire with the source.

        A process crash between steps leaves the claim in place until the
        source expires, which keeps the token unusable rather than reusable.
        Ownership is read before, not atomically with, the decisive write; the
        claim can only disappear in between by expiring together with the source.

        Raises:
            RuntimeError: The source is gone or the claim is not owned. Nothing
                was written.
            RedisError: The decisive write failed. Nothing was written.
        """
        source = self._find_source(invitation)
        if source is None:
            raise RuntimeError("Invitation source is no longer available")
        stored_claim = self._redis.get(self._acceptance_claim_key(invitation.token))
        if isinstance(stored_claim, bytes):
            stored_claim = stored_claim.decode("utf-8")
        if stored_claim != claim_id:
            raise RuntimeError("Invitation acceptance claim is no longer owned")

        source_ttl = self._redis.pttl(self._source_key(invitation))
        fallback_ttl = source_ttl if source_ttl > 0 else self._maximum_ttl_ms()
        if membership:
            self._redis.set(self._membership_used_key(invitation.token), "1", px=fallback_ttl)
        else:
            self._redis.register_script(_REVOKE_ACCEPTED_INVITATION_SUBJECT_LUA)(
                keys=[self._subject_state_key(source.workspace_id, source.account_id)],
                args=[invitation.token, fallback_ttl],
            )
            try:
                self._redis.delete(self._source_key(invitation))
            except RedisError:
                logger.warning("Failed to delete a consumed invitation source", exc_info=True)
        try:
            self.release(invitation, claim_id)
        except RedisError:
            logger.warning("Failed to release a completed invitation acceptance claim", exc_info=True)

    def _find_source(self, invitation: InvitationLookup) -> InvitationToken | None:
        data = self._redis.get(self._source_key(invitation))
        if data is None:
            return None
        if invitation.workspace_id is not None and invitation.email is not None:
            account_id = data.decode("utf-8") if isinstance(data, bytes) else str(data)
            return InvitationToken(
                account_id=account_id,
                email=invitation.email,
                workspace_id=invitation.workspace_id,
            )
        return _invitation_token_adapter.validate_json(data)

    @staticmethod
    def _maximum_ttl_ms() -> int:
        return int(dify_config.INVITE_EXPIRY_HOURS * 60 * 60 * 1000)

    def _source_key(self, invitation: InvitationLookup) -> str:
        if invitation.workspace_id is not None and invitation.email is not None:
            return self._workspace_invitation_key(invitation)
        return self._invitation_token_key(invitation.token)

    @staticmethod
    def _invitation_token_key(token: str) -> str:
        return f"member_invite:token:{token}"

    @classmethod
    def _membership_used_key(cls, token: str) -> str:
        return f"{cls._invitation_token_key(token)}:membership_used"

    @classmethod
    def _acceptance_claim_key(cls, token: str) -> str:
        return f"{cls._invitation_token_key(token)}:acceptance_claim"

    @staticmethod
    def _workspace_invitation_key(invitation: InvitationLookup) -> str:
        assert invitation.workspace_id is not None
        assert invitation.email is not None
        email_hash = sha256(invitation.email.encode()).hexdigest()
        return f"member_invite_token:{invitation.workspace_id}, {email_hash}:{invitation.token}"

    @staticmethod
    def _subject_state_key(workspace_id: str, account_id: str) -> str:
        return f"member_invite:subject:{workspace_id}:{account_id}:state"


class DeploymentWorkspaceInvitePolicy(WorkspaceInvitePolicy):
    def __init__(self, database_client: sessionmaker[Session]) -> None:
        """Use the shared session factory to recheck local policy at invitation acceptance."""
        self._database_client = database_client

    @override
    def ensure_allowed(self, workspace_id: str) -> None:
        """Deny acceptance when the workspace now disallows invitations, including links issued earlier."""
        if SystemFeatureService.supports_managed_workspaces():
            permission = read_local_workspace_permission(self._database_client, workspace_id)
            check_workspace_member_invite_permission(workspace_id, local_allowed=permission.allow_member_invite)
        else:
            check_workspace_member_invite_permission(workspace_id)


class BillingAccountActivationEligibility(AccountActivationEligibility):
    def __init__(self, *, enabled: bool) -> None:
        self._enabled = enabled

    @override
    def get_freeze_type(self, email: str) -> str | None:
        if not self._enabled:
            return None
        return BillingService.get_email_freeze_type(email)

    @override
    def has_account_capacity(self) -> bool:
        return SystemFeatureService.get_license().seats.is_available()


class BillingWorkspaceMembershipCache(WorkspaceMembershipCache):
    def __init__(self, *, enabled: bool) -> None:
        self._enabled = enabled

    @override
    def invalidate(self, workspace_id: str) -> None:
        if self._enabled:
            BillingService.clean_billing_info_cache(workspace_id)


class RBACWorkspaceMemberAccessSync(WorkspaceMemberAccessSync):
    def __init__(self, *, enabled: bool) -> None:
        self._enabled = enabled

    @override
    def sync(self, workspace_id: str, account_id: str) -> None:
        if not self._enabled:
            return

        from tasks.initialize_created_app_rbac_access_task import sync_joined_workspace_member_rbac_access_task

        sync_joined_workspace_member_rbac_access_task.delay(
            workspace_id,
            account_id,
            operator_account_id=None,
        )


def _education_error(error: billing.BillingEducationUpstreamError) -> AccountApplicationError | None:
    """The account error for a billing failure, or None to leave it to the generic billing errors."""
    match error.reason:
        case "EDUCATION_VERIFY_FAILED":
            return EducationVerificationFailedError()
        case "EDUCATION_CREATE_FAILED":
            return EducationActivationFailedError()
        case "REQUEST_IN_PROGRESS":
            return EducationRequestInProgressError()
        case (
            ""
            | "CODEC"
            | "VALIDATOR"
            | "UNKNOWN"
            | "INVALID_SECRET_KEY"
            | "MISSING_TENANT_ID"
            | "INVALID_TENANT_ID"
            | "MISSING_ACCOUNT_ID"
            | "INVALID_ACCOUNT_ID"
            | "MISSING_PREFILLED_EMAIL"
            | "EDUCATION_STATUS_FAILED"
        ):
            return None
        case UnknownErrorReason() | None:
            return None
        case unreachable:
            assert_never(unreachable)


@contextmanager
def _education_errors() -> Generator[None]:
    try:
        yield
    except billing.BillingEducationUpstreamError as error:
        mapped = _education_error(error)
        if mapped is None:
            raise
        raise mapped from error


class BillingAccountEducationGateway(AccountEducationGateway):
    @override
    def verify(self, *, account_id: str) -> AccountEducationVerification:
        with _education_errors():
            result = BillingService.EducationIdentity.verify(account_id=account_id)
        match result.status:
            case "eligible":
                return AccountEducationEligible(token=result.token)
            case "not_eligible":
                return AccountEducationNotEligible()
            case _:
                assert_never(result.status)

    @override
    def activate(
        self,
        *,
        account_id: str,
        tenant_id: str,
        token: str,
        institution: str,
        role: str,
    ) -> AccountEducationActivation:
        with _education_errors():
            result = BillingService.EducationIdentity.activate(
                account_id=account_id,
                tenant_id=tenant_id,
                token=token,
                institution=institution,
                role=role,
            )
        return AccountEducationActivation(message=result.message)

    @override
    def status(self, account_id: str) -> AccountEducationStatus:
        with _education_errors():
            result = BillingService.EducationIdentity.status(account_id)
        return AccountEducationStatus(
            result=result.result,
            is_student=result.is_student,
            expire_at=result.expire_at,
            allow_refresh=result.allow_refresh,
            can_redeem_discount=result.can_redeem_discount,
        )

    @override
    def autocomplete(self, *, keywords: str, page: int, limit: int) -> AccountEducationAutocomplete:
        with _education_errors():
            result = BillingService.EducationIdentity.autocomplete(keywords, page, limit)
        return AccountEducationAutocomplete(
            data=tuple(result.data or ()),
            curr_page=result.curr_page,
            has_next=result.has_next,
        )


class BillingAccountDeletionFeedbackGateway(AccountDeletionFeedbackGateway):
    @override
    def submit(self, *, email: str, feedback: str) -> None:
        BillingService.update_account_deletion_feedback(email, feedback)


class TokenManagerChangeEmailTokenGateway(ChangeEmailTokenGateway):
    @override
    def get(self, token: str) -> AccountChangeEmailTokenData | None:
        payload = TokenManager.get_token_data(token, "change_email")
        if payload is None:
            return None
        try:
            token_data = _change_email_token_adapter.validate_python(payload)
        except ValidationError:
            return None
        token_kwargs = {
            "account_id": token_data.account_id,
            "email": token_data.email,
            "old_email": token_data.old_email,
            "code": token_data.code,
        }
        if isinstance(token_data, ChangeEmailOldEmailToken):
            return AccountChangeEmailOldEmailToken(**token_kwargs)
        if isinstance(token_data, ChangeEmailOldEmailVerifiedToken):
            return AccountChangeEmailOldEmailVerifiedToken(**token_kwargs)
        if isinstance(token_data, ChangeEmailNewEmailToken):
            return AccountChangeEmailNewEmailToken(**token_kwargs)
        if isinstance(token_data, ChangeEmailNewEmailVerifiedToken):
            return AccountChangeEmailNewEmailVerifiedToken(**token_kwargs)
        return None

    @override
    def issue(self, token_data: AccountChangeEmailTokenData) -> str:
        return TokenManager.generate_token(
            account_id=token_data.account_id,
            email=token_data.email,
            token_type="change_email",
            additional_data={
                "old_email": token_data.old_email,
                "code": token_data.code,
                "email_change_phase": token_data.phase.value,
            },
        )

    @override
    def revoke(self, token: str) -> None:
        TokenManager.revoke_token(token, "change_email")


class SecureChangeEmailCodeGenerator(ChangeEmailCodeGenerator):
    @override
    def generate(self) -> str:
        return "".join(str(secrets.randbelow(exclusive_upper_bound=10)) for _ in range(6))


class CeleryChangeEmailNotificationGateway(ChangeEmailNotificationGateway):
    @override
    def send_code(self, *, email: str, code: str, language: str, phase: AccountChangeEmailPhase) -> None:
        send_change_mail_task.delay(language=language, to=email, code=code, phase=phase)

    @override
    def send_completed(self, *, email: str, language: str) -> None:
        send_change_mail_completed_notification_task.delay(language=language, to=email)


class RateLimiterChangeEmailSendLimiter(ChangeEmailSendLimiter):
    def __init__(
        self,
        *,
        redis: RedisClientWrapper | None = None,
        rate_limiter: RateLimiter | None = None,
    ) -> None:
        if rate_limiter is None:
            if redis is None:
                raise ValueError("redis is required when rate_limiter is not provided")
            rate_limiter = RateLimiter(
                prefix="change_email_rate_limit",
                max_attempts=_CHANGE_EMAIL_RATE_LIMIT_ATTEMPTS,
                time_window=_CHANGE_EMAIL_RATE_LIMIT_SECONDS,
                redis_client=redis,
            )
        self._rate_limiter = rate_limiter

    @override
    def is_limited(self, email: str) -> bool:
        return self._rate_limiter.is_rate_limited(email)

    @override
    def record(self, email: str) -> None:
        self._rate_limiter.increment_rate_limit(email)

    @property
    @override
    def retry_after_minutes(self) -> int:
        return int(self._rate_limiter.time_window / 60)


class RedisChangeEmailSecurityGateway(RedisAccountEmailSecurityGateway, ChangeEmailSecurityGateway):
    def __init__(
        self,
        *,
        redis: RedisClientWrapper,
        email_send_ip_limit_per_minute: int,
        verification_failure_limit: int,
        verification_lockout_duration: int,
    ) -> None:
        super().__init__(
            redis=redis,
            email_send_ip_limit_per_minute=email_send_ip_limit_per_minute,
            verification_failure_limit=verification_failure_limit,
            verification_lockout_duration=verification_lockout_duration,
            verification_key_prefix="change_email_error_rate_limit",
        )


class BillingAccountEmailPolicyGateway(AccountEmailPolicyGateway):
    def __init__(self, *, billing_enabled: bool) -> None:
        self._billing_enabled = billing_enabled

    @override
    def is_frozen(self, email: str) -> str | None:
        if not self._billing_enabled or not BillingService.is_email_in_freeze(email):
            return None
        return BillingService.get_email_freeze_type(email) or "freeze"


class TokenManagerAccountDeletionVerificationGateway(AccountDeletionVerificationGateway):
    @override
    def create(self, *, account_id: str, email: str) -> AccountDeletionChallenge:
        code = "".join(str(secrets.randbelow(exclusive_upper_bound=10)) for _ in range(6))
        token = TokenManager.generate_token(
            account_id=account_id,
            email=email,
            token_type="account_deletion",
            additional_data={"code": code},
        )
        return AccountDeletionChallenge(token=token, code=code)

    @override
    def verify(self, *, account_id: str, token: str, code: str) -> bool:
        token_data = TokenManager.get_token_data(token, "account_deletion")
        if token_data is None:
            return False
        return token_data.get("account_id") == account_id and token_data.get("code") == code


class CeleryAccountDeletionVerificationNotifier(AccountDeletionVerificationNotifier):
    def __init__(
        self,
        *,
        redis: RedisClientWrapper | None = None,
        rate_limiter: RateLimiter | None = None,
    ) -> None:
        if rate_limiter is None:
            if redis is None:
                raise ValueError("redis is required when rate_limiter is not provided")
            rate_limiter = RateLimiter(
                prefix="email_code_account_deletion_rate_limit",
                max_attempts=_ACCOUNT_DELETION_RATE_LIMIT_ATTEMPTS,
                time_window=_ACCOUNT_DELETION_RATE_LIMIT_SECONDS,
                redis_client=redis,
            )
        self._rate_limiter = rate_limiter

    @override
    def send(self, *, email: str, code: str, language: str) -> None:
        """Queue the verification email with its locale after checking the recipient's rate limit."""
        if self._rate_limiter.is_rate_limited(email):
            raise AccountDeletionRateLimitError(int(self._rate_limiter.time_window / 60))

        send_account_deletion_verification_code.delay(to=email, code=code, language=language)
        self._rate_limiter.increment_rate_limit(email)


class EnterpriseAccountDeletionSyncGateway(AccountDeletionSyncGateway):
    @override
    def sync(self, *, account_id: str, workspace_ids: Sequence[str]) -> bool:
        return sync_account_deletion_memberships(
            account_id=account_id,
            workspace_ids=workspace_ids,
            source="account_deleted",
        )


class CeleryAccountDeletionScheduler(AccountDeletionScheduler):
    @override
    def schedule(self, account_id: str) -> None:
        delete_account_task.delay(account_id)
