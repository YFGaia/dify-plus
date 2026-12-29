"""Run legacy profile checks against the shared SQLite schema, including file ownership."""

from tests.unit_tests.repositories.account.test_repository import (
    test_update_profile_persists_multiple_fields,
    test_update_profile_rolls_back_on_error,
)

__all__ = ["test_update_profile_persists_multiple_fields", "test_update_profile_rolls_back_on_error"]
