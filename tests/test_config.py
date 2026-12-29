import os
from pathlib import Path

import pytest

from src.config import Settings


@pytest.fixture(autouse=True)
def isolate_settings(monkeypatch):
    for name in list(os.environ):
        if name.lower() in Settings.model_fields:
            monkeypatch.delenv(name)


def test_example_loads_without_credentials():
    settings = Settings(_env_file=Path(__file__).resolve().parents[1] / ".env.example")
    assert not settings.langsmith_tracing
    assert settings.google_api_key is None
    assert settings.database_url is None
    assert settings.app_timezone == "Asia/Kolkata"
    assert Settings(_env_file=None).app_timezone == "Asia/Kolkata"


@pytest.mark.parametrize(
    "check, field",
    [
        ("require_gemini", "GOOGLE_API_KEY"),
        ("require_langsmith", "LANGSMITH_API_KEY"),
        ("require_postgres", "DATABASE_URL"),
        ("require_mongodb", "MONGODB_URI"),
    ],
)
def test_missing_credentials(check, field):
    settings = Settings(_env_file=None)
    with pytest.raises(ValueError, match=field):
        getattr(settings, check)()


def test_environment_overrides_file(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("GEMINI_MODEL=local\nGOOGLE_API_KEY=test-only\n")
    monkeypatch.setenv("GEMINI_MODEL", "override")
    settings = Settings(_env_file=env).require_gemini()
    assert settings.gemini_model == "override"
    assert "test-only" not in repr(settings)


def test_valid_service_settings():
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://user:test-only@localhost/db",
        mongodb_uri="mongodb://localhost:27017",
        mongodb_database="test",
        langsmith_api_key="test-only",
        langsmith_tracing=True,
    )
    settings.require_postgres()
    settings.require_mongodb()
    settings.require_langsmith()
    assert "test-only" not in repr(settings)


@pytest.mark.parametrize(
    "field, check",
    [("database_url", "require_postgres"), ("mongodb_uri", "require_mongodb")],
)
def test_invalid_uri_is_redacted(field, check):
    settings = Settings(_env_file=None, mongodb_database="test", **{field: "test-only"})
    with pytest.raises(ValueError, match=field.upper()) as error:
        getattr(settings, check)()
    assert "test-only" not in str(error.value)
