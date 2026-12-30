import pytest

from services.resource_access_extend import effective_actions


@pytest.mark.parametrize(
    ("role", "mode", "state", "template", "expected"),
    [
        ("owner", "selected", "active", None, set()),
        ("owner", "all", "active", "deny", set()),
        ("admin", "selected", "active", "operator", {"view", "logs"}),
        ("admin", "selected", "active", "reviewer", {"view"}),
        ("editor", "selected", "active", "developer", {"use", "view", "debug", "edit"}),
        ("editor", "selected", "active", "publisher", {"view", "publish"}),
        ("editor", "selected", "active", "user", {"use"}),
        ("editor", "all", "active", None, {"use", "view", "debug", "edit", "publish", "logs", "export"}),
        ("normal", "all", "active", "developer", {"use"}),
        ("dataset_operator", "selected", "active", "publisher", set()),
        ("normal", "inherit", "active", None, {"use"}),
        ("normal", "selected", "shadow", "deny", {"use"}),
        ("owner", "inherit", "frozen", None, set()),
        ("admin", "all", "invalid", None, set()),
        ("unknown", "all", "active", None, set()),
        (None, "all", "active", "inherit", set()),
    ],
)
def test_projection_never_exceeds_role_or_direct_rule(role, mode, state, template, expected) -> None:
    assert effective_actions(role=role, mode=mode, state=state, template=template) == expected
