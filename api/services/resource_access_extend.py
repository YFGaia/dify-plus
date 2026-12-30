"""Application templates can only narrow existing workspace and channel permissions."""

from enums.account import TenantAccountRole

_ALL_ACTIONS = frozenset({"use", "view", "debug", "edit", "publish", "logs", "export", "manage"})
TEMPLATE_ACTIONS: dict[str, frozenset[str]] = {
    "inherit": _ALL_ACTIONS,
    "user": frozenset({"use"}),
    "reviewer": frozenset({"view"}),
    "developer": frozenset({"use", "view", "debug", "edit"}),
    "publisher": frozenset({"view", "publish"}),
    "operator": frozenset({"view", "logs"}),
    "deny": frozenset(),
}
ROLE_ACTIONS: dict[str, frozenset[str]] = {
    TenantAccountRole.OWNER: _ALL_ACTIONS,
    TenantAccountRole.ADMIN: _ALL_ACTIONS,
    TenantAccountRole.EDITOR: _ALL_ACTIONS - {"manage"},
    TenantAccountRole.NORMAL: frozenset({"use"}),
    TenantAccountRole.DATASET_OPERATOR: frozenset({"use"}),
}


def effective_actions(*, role: str | None, mode: str, state: str, template: str | None) -> frozenset[str]:
    """Project a current membership and optional direct rule onto workspace capabilities.

    Missing membership, invalid policy and frozen state deny all. A missing rule
    inherits only in all-member mode. Preview callers supply the prospective state.
    """
    if role is None or mode not in {"inherit", "all", "selected"} or state not in {"shadow", "active"}:
        return frozenset()
    ceiling = ROLE_ACTIONS.get(role, frozenset())
    if state == "shadow" or mode == "inherit":
        return ceiling
    if template is None:
        return ceiling if mode == "all" else frozenset()
    return ceiling & TEMPLATE_ACTIONS.get(template, frozenset())
