import logging
from collections.abc import Callable, Sequence, Set

from flask_login import current_user
from sqlalchemy import String, and_, cast, func, select
from sqlalchemy.sql import Select
from werkzeug.exceptions import NotFound

from extensions.ext_database import db
from models.model import (
    App,
    Conversation,
    InstalledApp,
    RecommendedApp,
)
from models.model_extend import AppStatisticsExtend  # Extend: App Center
from repositories.installed_app_repository import published_installed_app_filter
from repositories.resource_access_extend import app_access_filter, app_is_restricted
from services.account_service_extend import TenantExtendService

logger = logging.getLogger(__name__)


class RecommendedAppService:
    @classmethod
    def installed_app_list(
        cls,
        tenant_id: str,
        *,
        account_id: str | None = None,
        visible_app_ids: Callable[[Sequence[str]], Set[str]] | None = None,
    ) -> dict:
        """List published workspace installations, even before their first use.

        Usage statistics are optional ranking data. Older/imported apps can lack
        that row, and historical duplicates must not duplicate app-center cards.
        Keep the installation within the complete workspace/app owner chain.
        """
        usage = (
            select(AppStatisticsExtend.app_id, func.max(AppStatisticsExtend.number).label("number"))
            .group_by(AppStatisticsExtend.app_id)
            .subquery()
        )
        apps = db.session.execute(
            select(App, InstalledApp)
            .join(
                InstalledApp,
                and_(
                    InstalledApp.app_id == App.id,
                    InstalledApp.tenant_id == tenant_id,
                    InstalledApp.app_owner_tenant_id == App.tenant_id,
                ),
            )
            .outerjoin(usage, App.id == usage.c.app_id)
            .where(
                App.tenant_id == tenant_id,
                published_installed_app_filter(),
                app_access_filter(tenant_id=tenant_id, account_id=account_id, action="use"),
            )
            .order_by(func.coalesce(usage.c.number, 0).desc(), App.id.asc(), InstalledApp.id.asc())
        ).all()
        if visible_app_ids is not None:
            allowed = visible_app_ids([app.id for app, _ in apps])
            apps = [row for row in apps if row[0].id in allowed]
        categories = set()
        recommended_apps_result = []

        for app, installed_app in apps:
            names = [tag.name for tag in app.tags_with_session(session=db.session)] or ["未分类"]
            description = app.description
            config = app.app_model_config_with_session(session=db.session)
            if (
                len(description) == 0
                and config is not None
                and config.pre_prompt is not None
                and len(config.pre_prompt) > 0
            ):
                description = config.pre_prompt
            for category in names:
                if category != "未分类":
                    categories.add(category)
                recommended_apps_result.append(
                    {
                        "id": installed_app.id,
                        "app": {
                            "id": installed_app.id,
                            "name": app.name,
                            "mode": app.mode,
                            "icon": app.icon,
                            "icon_type": app.icon_type,
                            "icon_background": app.icon_background,
                        },
                        "app_id": installed_app.app_id,
                        "installed_id": installed_app.id,
                        "description": description,
                        "copyright": "",
                        "privacy_policy": "",
                        "custom_disclaimer": "",
                        "category": category,
                        "position": 0,
                        "is_listed": True,
                    }
                )
        return {
            "recommended_apps": recommended_apps_result,
            "categories": [*sorted(categories, reverse=True), "未分类"],
        }

    @classmethod
    def delete_sync_recommended_app(cls, app: str):
        # 分类数据随 recommended_apps.categories 一并删除（DD3：fork 分类表已退役）
        db.session.query(RecommendedApp).filter(RecommendedApp.app_id == app).delete()
        db.session.commit()

    @classmethod
    def sync_recommended_app(cls, app: str) -> str:
        """
        Sync an app into the explore recommended list (fork "sync to app center" feature).

        Categories are written to the upstream-native ``recommended_apps.categories``
        JSON column; the former fork
        tables ``recommended_category_extend`` / ``recommended_apps_category_join_extend``
        are retired and must not be written anymore. Categories are derived from the
        app's workspace tags at sync time.

        :param app: App ID (non-app tag targets fall through the except and return "")
        :return: RecommendedApp ID, or "" when unauthorized or on failure
        """
        # The role of the current user in the ta table must be admin or owner
        tenant_extend_service = TenantExtendService
        super_admin_id = tenant_extend_service.get_super_admin_id().id
        if super_admin_id != current_user.id:
            return ""
        try:
            # Lock the admitted app so concurrent syncs cannot both create a recommendation.
            app_info = db.session.scalar(
                select(App).where(App.id == app, App.tenant_id == current_user.current_tenant_id).with_for_update()
            )
            if app_info is None or app_is_restricted(db.session(), tenant_id=app_info.tenant_id, app_id=app_info.id):
                return ""
            app_info.is_public = True
            recommended_app = db.session.query(RecommendedApp).filter(RecommendedApp.app_id == app).first()
            if recommended_app is None:
                language_prefix = current_user.interface_language or "zh-Hans"
                recommended_app = RecommendedApp(
                    app_id=app,
                    position=0,
                    copyright="",
                    is_listed=True,
                    category="tag",
                    install_count=0,
                    privacy_policy="",
                    language=language_prefix,
                    custom_disclaimer="",
                    description=app_info.description,
                )
                db.session.add(recommended_app)
            # derive categories from the app's current tags and overwrite the JSON column
            tags = app_info.tags_with_session(session=db.session())
            recommended_app.categories = sorted({tag.name.strip() for tag in tags if tag.name and tag.name.strip()})
            db.session.commit()
            return recommended_app.id
        except Exception:
            # 保持历史行为：同步失败（含非 App 的 tag target）静默返回空串，不打断 tag 解绑等主流程
            logger.exception("sync_recommended_app failed, app_id=%s", app)
            db.session.rollback()
            return ""

    # Extend: start messages context handling
    @classmethod
    def message_context_app(cls, *, tenant_id: str, conversation_id: str) -> App:
        """Resolve the trusted app owner without accessing any context markers."""
        app = (
            db.session.query(App)
            .join(Conversation, Conversation.app_id == App.id)
            .filter(
                App.tenant_id == tenant_id,
                Conversation.id == conversation_id,
                Conversation.is_deleted.is_(False),
            )
            .first()
        )
        if app is None:
            raise NotFound("Conversation not found")
        return app

    @staticmethod
    def _context_conversations(*, tenant_id: str, app_id: str, conversation_id: str) -> Select[tuple[str]]:
        """Keep the owner chain and match legacy text marker IDs to upstream UUIDs."""
        return (
            select(cast(Conversation.id, String(36)))
            .join(App, App.id == Conversation.app_id)
            .where(
                App.tenant_id == tenant_id,
                App.id == app_id,
                Conversation.id == conversation_id,
                Conversation.is_deleted.is_(False),
            )
        )

    @classmethod
    def message_context(cls, *, tenant_id: str, app_id: str, conversation_id: str) -> list[str]:
        from models.model_extend import MessageContextExtend

        conversations = cls._context_conversations(tenant_id=tenant_id, app_id=app_id, conversation_id=conversation_id)
        message_context = (
            db.session.query(MessageContextExtend)
            .filter(MessageContextExtend.conversation_id.in_(conversations))
            .order_by(MessageContextExtend.created_at.desc())
            .all()
        )
        return [context.message_id for context in message_context]

    @classmethod
    def delete_message_context(cls, *, tenant_id: str, app_id: str, conversation_id: str, message_id: str) -> str:
        from models.model_extend import MessageContextExtend

        conversations = cls._context_conversations(tenant_id=tenant_id, app_id=app_id, conversation_id=conversation_id)
        db.session.query(MessageContextExtend).filter(
            MessageContextExtend.conversation_id.in_(conversations),
            MessageContextExtend.message_id == message_id,
        ).delete(synchronize_session=False)
        db.session.commit()
        return "ok"

    # Extend: stop messages context handling
