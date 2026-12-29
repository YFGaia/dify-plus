"""Public app-center card fields for installed applications."""

from pydantic import RootModel

from fields.base import ResponseModel


class InstalledSyncAppCard(ResponseModel):
    id: str
    name: str
    mode: str
    icon: str | None
    icon_type: str | None
    # The legacy card is a dictionary without a signed icon URL.
    icon_url: str | None = None
    icon_background: str | None


class InstalledSyncAppItem(ResponseModel):
    app: InstalledSyncAppCard
    app_id: str
    description: str | None
    copyright: str
    privacy_policy: str
    custom_disclaimer: str
    installed_id: str
    category: str
    position: int
    is_listed: bool


class InstalledSyncAppListResponse(ResponseModel):
    recommended_apps: list[InstalledSyncAppItem]
    categories: list[str]


class SyncAppResponse(RootModel[str]):
    """The recommendation ID, or the legacy empty string after removal or a failed sync."""
