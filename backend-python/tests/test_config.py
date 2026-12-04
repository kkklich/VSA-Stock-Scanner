"""Deployment and automation configuration boundaries, independent of local .env files."""

from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.config import Settings


@pytest.mark.parametrize("prefix", ["postgres://", "postgresql://", "postgresql+asyncpg://"])
def test_alembic_url_keeps_credentials_host_and_query(prefix):
    suffix = "tester:fake-password@localhost:5432/stockpilot?sslmode=require"
    config = Settings(_env_file=None, database_url=prefix + suffix)
    assert config.database_url_sync == "postgresql+psycopg2://" + suffix
    assert config.db_enabled is True


@pytest.mark.parametrize("url", ["", "sqlite:///local.db", "mysql://localhost/app"])
def test_alembic_rejects_unsupported_database_urls(url):
    config = Settings(_env_file=None, database_url=url)
    with pytest.raises(ValueError, match="Unsupported DATABASE_URL"):
        _ = config.database_url_sync


def test_empty_database_url_disables_persistence():
    assert Settings(_env_file=None, database_url="").db_enabled is False


def test_relative_log_directory_is_independent_of_working_directory(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.chdir(root / "tests")
    config = Settings(_env_file=None, action_log_dir="test-logs")
    assert config.action_log_path == root / "test-logs"


def test_absolute_log_directory_is_preserved():
    directory = Path(__file__).resolve().parent
    assert Settings(_env_file=None, action_log_dir=str(directory)).action_log_path == directory


def test_blank_optional_automation_scopes_are_unset():
    config = Settings(_env_file=None, xtb_automation_user_id="", xtb_automation_portfolio_id="")
    assert config.xtb_automation_user_id is None
    assert config.xtb_automation_portfolio_id is None


def test_automation_scope_parses_environment_strings():
    wallet = UUID("12345678-1234-5678-1234-567812345678")
    config = Settings(
        _env_file=None, xtb_automation_user_id="42", xtb_automation_portfolio_id=str(wallet),
    )
    assert config.xtb_automation_user_id == 42
    assert config.xtb_automation_portfolio_id == wallet


@pytest.mark.parametrize("owner", [0, -1, "not-an-id"])
def test_automation_scope_rejects_invalid_owner(owner):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, xtb_automation_user_id=owner)


def test_automation_secrets_are_redacted_from_representations():
    config = Settings(
        _env_file=None, xtb_automation_token="fake-token",
        xtb_statement_password="fake-pdf-password",
    )
    assert "fake-token" not in repr(config)
    assert "fake-pdf-password" not in repr(config)
    assert config.xtb_automation_token.get_secret_value() == "fake-token"
