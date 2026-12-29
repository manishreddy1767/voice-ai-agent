import os
from pathlib import Path
from uuid import uuid4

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


@pytest.mark.parametrize(
    "mode, pg_port, mongo_port, auth_source",
    [("native", 5432, 27017, "voice_ai_agent"), ("docker", 5433, 27018, "admin")],
)
def test_local_database_modes(mode, pg_port, mongo_port, auth_source):
    from sqlalchemy.engine import make_url

    settings = Settings(
        _env_file=None,
        db_mode=mode,
        postgres_password="native@/test",
        mongodb_password="native@/test",
        docker_postgres_password="docker@/test",
        mongo_initdb_root_password="docker@/test",
    )
    pg = make_url(settings.require_postgres().database_url.get_secret_value())
    mongo = make_url(settings.require_mongodb().mongodb_uri.get_secret_value())
    assert (pg.port, mongo.port) == (pg_port, mongo_port)
    assert pg.database == mongo.database == "voice_ai_agent"
    assert pg.password == mongo.password == f"{mode}@/test"
    assert mongo.query["authSource"] == auth_source
    assert "test" not in repr(settings)


def test_native_does_not_use_docker_credentials():
    settings = Settings(
        _env_file=None, docker_postgres_password="test", mongo_initdb_root_password="test"
    )
    assert settings.db_mode == "native"
    assert settings.database_url is settings.mongodb_uri is None


def test_atlas_password_template():
    uri = "mongodb+srv://fixture:<db_password>@cluster.mongodb.net/?retryWrites=true"
    settings = Settings(_env_file=None, mongodb_uri=uri, mongodb_password="mock@:/%")
    actual = settings.require_mongodb().mongodb_uri.get_secret_value()
    assert actual == uri.replace("<db_password>", "mock%40%3A%2F%25")
    assert "mock" not in repr(settings)


def test_explicit_atlas_password_takes_priority():
    uri = f"mongodb+srv://fixture:{uuid4().hex}@cluster.invalid/"
    settings = Settings(_env_file=None, mongodb_uri=uri, mongodb_password="unused")
    assert settings.mongodb_uri.get_secret_value() == uri
