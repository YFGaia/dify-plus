"""Database records required for a newly created App."""

from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from constants.languages import get_valid_language
from models.enums import CustomizeTokenStrategy
from models.model import App, InstalledApp, Site
from models.model_extend import AppStatisticsExtend


def create_site_record(*, app: App, interface_language: str | None, session: Session) -> None:
    """Stage the new App's Site in its creation transaction.

    The caller owns the App and transaction. A missing or unsupported creator
    language falls back to English; the inserted Site uses the destination's access defaults.
    """
    site = Site(
        app_id=app.id,
        title=app.name,
        icon_type=app.icon_type,
        icon=app.icon,
        icon_background=app.icon_background,
        default_language=get_valid_language(interface_language),
        customize_token_strategy=CustomizeTokenStrategy.NOT_ALLOW,
        code=Site.generate_code(16, session=session),
        created_by=app.created_by,
        updated_by=app.updated_by,
    )
    session.add(site)
    session.flush()


def create_installed_app_record(*, app: App, session: Session) -> None:
    installed_app_id = session.scalar(
        select(InstalledApp.id).where(InstalledApp.tenant_id == app.tenant_id, InstalledApp.app_id == app.id).limit(1)
    )
    if installed_app_id:
        return

    session.add(
        InstalledApp(
            tenant_id=app.tenant_id,
            app_id=app.id,
            app_owner_tenant_id=app.tenant_id,
        )
    )
    session.flush()


def create_app_statistics_record(*, app_id: str, session: Session) -> None:
    """Stage zero usage for a new App without resetting existing counts on replay.

    The caller owns the App transaction and must roll it back on flush failure.
    """
    if session.scalar(select(AppStatisticsExtend.id).where(AppStatisticsExtend.app_id == app_id).limit(1)):
        return
    session.add(AppStatisticsExtend(id=str(uuid4()), app_id=app_id, number=0))
    session.flush()


__all__ = ["create_app_statistics_record", "create_installed_app_record", "create_site_record"]
