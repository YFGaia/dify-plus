"""Narrow compatibility proof for WebApp rows written with both actor identifiers."""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class _WebAppActor:
    app_id: str
    end_user_id: str
    account_id: str


_actor: ContextVar[_WebAppActor | None] = ContextVar("admitted_webapp_actor", default=None)


@contextmanager
def admitted_webapp_actor(app_id: str, end_user_id: str, account_id: str | None) -> Generator[None]:
    """Bind only verified WebApp and Console identities for this operation. Always restore the prior scope."""
    actor = _WebAppActor(app_id, end_user_id, account_id) if account_id else None
    token = _actor.set(actor)
    try:
        yield
    finally:
        _actor.reset(token)


def verified_console_account(app_id: str, end_user_id: str | None) -> str | None:
    """Return the Console identity only within its exact admitted app and end-user scope."""
    actor = _actor.get()
    if actor and actor.app_id == app_id and actor.end_user_id == end_user_id:
        return actor.account_id
    return None
