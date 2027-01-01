from collections.abc import Callable, Generator
from contextlib import contextmanager
from functools import wraps
from typing import Concatenate

from flask import request
from flask_restx import Resource
from werkzeug.exceptions import NotFound, Unauthorized

from constants import HEADER_NAME_APP_CODE
from controllers.common.errors import WorkspaceBudgetExceededError
from controllers.web.error import (
    WebAppAccessServiceUnavailableError,
    WebAppAuthAccessDeniedError,
    WebAppAuthRequiredError,
    WebAppNotFoundError,
)
from controllers.web.error_extend import AccountNoMoneyErrorExtend, WebAuthRequiredErrorExtend
from extensions.ext_application_services import application_services
from extensions.otel.instrumentation import bind_authenticated_context
from libs.token import extract_webapp_cookie_token, extract_webapp_passport
from models.model import App, EndUser
from services.entities.passport_entities import WebPassportIdentity
from services.web_passport_service import (
    WebPassportAccessDeniedError,
    WebPassportAuthenticationRequiredError,
    WebPassportNotFoundError,
    WebPassportUnauthorizedError,
    WebPassportUserNotFoundError,
)
from services.webapp_access_query_service import WebAppAccessAppNotFoundError, WebAppAccessUnavailableError
from services.webapp_actor_extend import admitted_webapp_actor, verified_console_account
from services.webapp_console_identity_extend import get_console_account_extend


def set_web_identity(end_user: EndUser, *, app_id: str | None = None) -> None:
    """Bind an admitted WebApp user, using the resolved app when available."""
    bind_authenticated_context(
        tenant_id=end_user.tenant_id, user_id=end_user.id, user_type="enduser", app_id=app_id or end_user.app_id
    )


def validate_jwt_token[**P, R](
    view: Callable[Concatenate[App, EndUser, P], R] | None = None,
) -> Callable[P, R] | Callable[[Callable[Concatenate[App, EndUser, P], R]], Callable[P, R]]:
    def decorator(view: Callable[Concatenate[App, EndUser, P], R]) -> Callable[P, R]:
        @wraps(view)
        def decorated(*args: P.args, **kwargs: P.kwargs) -> R:
            app_model, end_user = decode_jwt_token()
            set_web_identity(end_user, app_id=app_model.id)
            # resolve_identity already checked a linked Account's companion login,
            # active status and agreement with the Console cookie when both exist.
            account_id = get_console_account_extend(request) or end_user.account_id
            with admitted_webapp_actor(app_model.id, end_user.id, account_id):
                return view(app_model, end_user, *args, **kwargs)

        return decorated

    if view:
        return decorator(view)
    return decorator


@contextmanager
def web_app_access_errors() -> Generator[None]:
    """Translate app lookup failures at the WebApp authentication boundary."""
    try:
        yield
    except WebPassportAccessDeniedError as exc:
        raise WebAppAuthAccessDeniedError(str(exc) or None) from None
    except (WebAppAccessAppNotFoundError, WebPassportNotFoundError):
        raise WebAppNotFoundError() from None
    except WebPassportUserNotFoundError:
        raise NotFound() from None
    except WebPassportAuthenticationRequiredError:
        raise WebAppAuthRequiredError() from None
    except WebPassportUnauthorizedError as exc:
        raise Unauthorized(str(exc)) from None
    except WebAppAccessUnavailableError:
        raise WebAppAccessServiceUnavailableError() from None


def decode_jwt_token(app_code: str | None = None, user_id: str | None = None) -> tuple[App, EndUser]:
    """Preserve the identity contract used by existing Web handlers."""
    return decode_web_passport(app_code, user_id).value


def decode_web_passport(
    app_code: str | None = None, user_id: str | None = None
) -> WebPassportIdentity[tuple[App, EndUser]]:
    """Keep the verified grant separate from the persisted end user."""
    header_code = request.headers.get(HEADER_NAME_APP_CODE)
    if app_code and header_code and app_code != header_code:
        raise WebAppAuthAccessDeniedError("App token does not match the requested app.")
    code = app_code or header_code
    with web_app_access_errors():
        return application_services().web_passport.resolve_identity(
            app_code=code,
            console_account_id=get_console_account_extend(request),
            passport=extract_webapp_passport(code, request) if code else None,
            login_token=extract_webapp_cookie_token(request),
            user_id=user_id,
        )


WEB_GENERATION_ERRORS = (AccountNoMoneyErrorExtend, WorkspaceBudgetExceededError, WebAuthRequiredErrorExtend)


def require_generation_payer(app: App, end_user: EndUser) -> str | None:
    """Check the app owner's budget and the admitted account's limit, including guest requests on public apps."""
    services = application_services()
    payer = verified_console_account(app.id, end_user.id)
    if payer is None and services.webapp_access.requires_console_login(app.id):
        raise WebAuthRequiredErrorExtend()
    if services.workspaces.budget.limit_reached(app.tenant_id):
        raise WorkspaceBudgetExceededError()
    if payer and services.app_api_keys.account_limit_reached(payer):
        raise AccountNoMoneyErrorExtend()
    return payer


class WebApiResource(Resource):
    method_decorators = [validate_jwt_token]
