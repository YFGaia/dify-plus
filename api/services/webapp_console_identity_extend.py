"""Console identity for built-in WebApps, isolated from WebApp bearer tokens."""

from flask import Request
from werkzeug.exceptions import Unauthorized

from extensions.ext_login import load_account
from libs.passport import PassportService
from libs.token import extract_console_cookie_token
from models.account import AccountStatus


def get_console_account_extend(request: Request) -> str | None:
    """Admit a signed Console cookie via the workspace session loader without modifying any EndUser.

    Invalid or expired credentials provide no identity. Infrastructure failures propagate
    so a failed identity lookup cannot silently turn a paid request into a guest request.
    """
    # A request can pass through both the Passport guard and the endpoint. Reuse
    # only the verified scalar on that request, never a cookie or an ORM account.
    cached = request.environ.get("dify.webapp.console_account_id")
    if isinstance(cached, str):
        return cached
    token = extract_console_cookie_token(request)
    if not token:
        return None
    try:
        claims = PassportService().verify(token)
        if claims.get("sub") != "Console API Passport" or claims.get("token_source") is not None:
            return None
        account_id = claims.get("user_id")
        if not isinstance(account_id, str) or not account_id or not claims.get("exp"):
            return None
        account = load_account(account_id)
    except Unauthorized:
        return None
    if (
        account is None
        or account.id != account_id
        or account.status not in {AccountStatus.ACTIVE, AccountStatus.UNINITIALIZED}
    ):
        return None
    request.environ["dify.webapp.console_account_id"] = account.id
    return account.id
