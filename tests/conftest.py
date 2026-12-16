"""Pytest fixtures for isolated database and CSV testing."""

from pathlib import Path

import pytest


@pytest.fixture()
def temp_db_path(tmp_path: Path) -> Path:
    """Provide an isolated temporary SQLite database path per test."""
    return tmp_path / "test_order_routing.db"
