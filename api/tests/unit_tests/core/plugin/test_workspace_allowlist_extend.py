"""Check native installation and upgrade routes with real workspace policies and a stub daemon."""

from collections.abc import Callable, Iterator
from inspect import unwrap
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.orm import Session
from werkzeug.exceptions import Forbidden

from controllers.console.workspace.plugin import ParserPluginIdentifiers, PluginInstallFromPkgApi
from core.plugin.plugin_service import PluginService
from enums import DeploymentEdition
from models.account import Tenant, TenantPluginAutoUpgradeMode, TenantPluginAutoUpgradeStrategySetting, TenantStatus
from services.errors.plugin import PluginInstallationForbiddenError
from tasks import process_tenant_plugin_autoupgrade_check_task as upgrade
from tests.helpers.unit.model_factories import make_tenant
from tests.unit_tests.tasks.test_process_tenant_plugin_autoupgrade_check_task import _make_manifest, _make_plugin

ALLOWED = "acme/chat:2.0.0@abcdef"
BLOCKED = "acme/chat-plus:2.0.0@abcdef"


@pytest.fixture
def workspace(sqlite_session: Session, config_overrides: Callable[..., None]) -> Tenant:
    config_overrides(DEPLOYMENT_EDITION=DeploymentEdition.COMMUNITY, MARKETPLACE_ENABLED=True)
    team = make_tenant()
    team.custom_config_dict = {"dify_plus_plugin_allowlist": ["acme/chat"]}
    sqlite_session.add_all([team, make_tenant(tenant_id="other")])
    sqlite_session.commit()
    return team


@pytest.fixture
def daemon() -> Iterator[MagicMock]:
    with (
        patch("core.plugin.plugin_service.PluginInstaller") as installer,
        patch.object(PluginService, "invalidate_plugin_model_providers_cache"),
        patch("core.plugin.plugin_service.marketplace.record_install_plugin_event"),
    ):
        manager = installer.return_value
        manager.decode_plugin_from_identifier.side_effect = lambda _tenant, identifier: SimpleNamespace(
            unique_identifier=identifier, verification=None
        )
        manager.install_from_identifiers.return_value = "task"
        yield manager


@pytest.mark.parametrize(
    ("execute", "args"),
    [
        (PluginService.install_from_local_pkg, ([ALLOWED, BLOCKED],)),
        (PluginService.install_from_github, (BLOCKED, "acme/chat", "v2", "chat.difypkg")),
        (PluginService.install_from_marketplace_pkg, ([ALLOWED, BLOCKED],)),
        (PluginService.upgrade_plugin_with_marketplace, (ALLOWED, BLOCKED)),
        (PluginService.upgrade_plugin_with_github, (ALLOWED, BLOCKED, "acme/chat", "v2", "chat.difypkg")),
    ],
)
def test_denied_batch_or_upgrade_never_reaches_the_daemon(
    workspace: Tenant, daemon: MagicMock, execute: Callable[..., object], args: tuple[object, ...]
) -> None:
    with pytest.raises(PluginInstallationForbiddenError):
        execute(workspace.id, *args)
    assert not daemon.method_calls


def test_console_maps_denial_to_forbidden(workspace: Tenant, daemon: MagicMock) -> None:
    payload = ParserPluginIdentifiers(plugin_unique_identifiers=[BLOCKED])
    with pytest.raises(Forbidden):
        unwrap(PluginInstallFromPkgApi.post)(PluginInstallFromPkgApi(), payload, workspace.id)
    assert not daemon.method_calls


def test_workspace_and_version_scoping_and_explicit_empty_policy(
    workspace: Tenant, sqlite_session: Session, daemon: MagicMock
) -> None:
    assert PluginService.install_from_local_pkg(workspace.id, [ALLOWED, "acme/chat:1.0.0@1234"]) == "task"
    assert PluginService.install_from_marketplace_pkg("other", [BLOCKED]) == "task"
    workspace.custom_config_dict = {"dify_plus_plugin_allowlist": []}
    sqlite_session.commit()
    with pytest.raises(PluginInstallationForbiddenError):
        PluginService.install_from_local_pkg(workspace.id, [ALLOWED])
    workspace.custom_config_dict = {"dify_plus_plugin_allowlist": None}
    sqlite_session.commit()
    assert PluginService.install_from_local_pkg(workspace.id, [BLOCKED]) == "task"
    workspace.status = TenantStatus.ARCHIVE
    sqlite_session.commit()
    with pytest.raises(PluginInstallationForbiddenError):
        PluginService.install_from_local_pkg(workspace.id, [ALLOWED])
    assert daemon.install_from_identifiers.call_count == 3


def test_marketplace_rechecks_resolved_package_before_starting_task(workspace: Tenant, daemon: MagicMock) -> None:
    daemon.fetch_plugin_manifest.side_effect = LookupError()
    daemon.upload_pkg.return_value.unique_identifier = BLOCKED
    daemon.upload_pkg.return_value.verification = None
    with (
        patch.object(PluginService, "_download_plugin_pkg", return_value=b"fixture"),
        pytest.raises(PluginInstallationForbiddenError),
    ):
        PluginService.install_from_marketplace_pkg(workspace.id, [ALLOWED])
    daemon.install_from_identifiers.assert_not_called()


def test_cached_package_cannot_substitute_another_plugin(workspace: Tenant, daemon: MagicMock) -> None:
    daemon.decode_plugin_from_identifier.side_effect = None
    daemon.decode_plugin_from_identifier.return_value = SimpleNamespace(unique_identifier=BLOCKED, verification=None)
    with pytest.raises(PluginInstallationForbiddenError):
        PluginService.install_from_local_pkg(workspace.id, [ALLOWED])
    with pytest.raises(PluginInstallationForbiddenError):
        PluginService.upgrade_plugin_with_marketplace(workspace.id, ALLOWED, "acme/chat:3.0.0")
    daemon.install_from_identifiers.assert_not_called()
    daemon.upgrade_plugin.assert_not_called()


def test_auto_upgrade_skips_blocked_plugins_and_continues(workspace: Tenant, daemon: MagicMock) -> None:
    ids = ["acme/chat-plus", "acme/chat"]
    daemon.list_plugins.return_value = [_make_plugin(plugin_id, "1.0.0") for plugin_id in ids]
    manifests = [_make_manifest(plugin_id, "2.0.0") for plugin_id in ids]
    with (
        patch.object(upgrade, "PluginInstaller", return_value=daemon),
        patch.object(upgrade, "marketplace_batch_fetch_plugin_manifests", return_value=manifests),
    ):
        upgrade._process_tenant_plugin_autoupgrade_check(
            workspace.id, TenantPluginAutoUpgradeStrategySetting.LATEST, 0, TenantPluginAutoUpgradeMode.ALL, [], []
        )
    daemon.upgrade_plugin.assert_called_once()
    assert daemon.upgrade_plugin.call_args.args[2] == manifests[1].latest_package_identifier


def test_uninstall_and_debug_are_independent(workspace: Tenant, daemon: MagicMock) -> None:
    daemon.list_plugins.return_value = []
    daemon.uninstall.return_value = True
    assert PluginService.uninstall(workspace.id, "unlisted")
    daemon.uninstall.assert_called_once_with(workspace.id, "unlisted")
    with patch("core.plugin.plugin_service.PluginDebuggingClient") as debug:
        PluginService.get_debugging_key(workspace.id)
        debug.return_value.get_debugging_key.assert_called_once_with(workspace.id)


def test_external_deployment_keeps_original_plugin_policy(
    workspace: Tenant, config_overrides: Callable[..., None]
) -> None:
    config_overrides(DEPLOYMENT_EDITION=DeploymentEdition.ENTERPRISE)
    PluginService.require_workspace_installation(workspace.id, [BLOCKED])
