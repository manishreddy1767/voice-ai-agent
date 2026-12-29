"""Load settings locally. Call require_* before creating each service client."""

from pathlib import Path
from typing import Literal, Self
from urllib.parse import quote, urlsplit

from pydantic import Field, MongoDsn, PostgresDsn, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[1] / ".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,
    )

    google_api_key: SecretStr | None = None
    gemini_model: str = ""
    gemini_timeout_seconds: float = Field(default=30, gt=0, le=300)
    gemini_max_retries: int = Field(default=2, ge=0, le=3)
    langsmith_api_key: SecretStr | None = None
    langsmith_tracing: bool = False
    langsmith_project: str = "voice-ai-agent"
    langsmith_endpoint: Literal[
        "https://api.smith.langchain.com", "https://eu.api.smith.langchain.com",
        "https://apac.api.smith.langchain.com", "https://aws.api.smith.langchain.com",
    ] = "https://api.smith.langchain.com"
    langsmith_workspace_id: str | None = None
    database_url: SecretStr | None = None
    mongodb_uri: SecretStr | None = None

    app_timezone: str = "Asia/Kolkata"
    db_mode: Literal["native", "docker"] = "native"
    postgres_db: str = "voice_ai_agent"
    postgres_user: str = "voice_app"
    postgres_password: SecretStr | None = None
    mongodb_user: str = "voice_app"
    mongodb_password: SecretStr | None = None
    docker_postgres_user: str = "voice_app"
    docker_postgres_password: SecretStr | None = None
    docker_postgres_port: int = 5433
    mongo_initdb_root_username: str = "voice_admin"
    mongo_initdb_root_password: SecretStr | None = None
    docker_mongodb_port: int = 27018
    mongodb_database: str = "voice_ai_agent"

    @model_validator(mode="after")
    def build_local_urls(self) -> Self:
        docker = self.db_mode == "docker"
        pg_user = self.docker_postgres_user if docker else self.postgres_user
        pg_password = self.docker_postgres_password if docker else self.postgres_password
        pg_port = self.docker_postgres_port if docker else 5432
        if not self.database_url and pg_password and pg_user:
            password = quote(pg_password.get_secret_value(), safe="")
            self.database_url = SecretStr(
                f"postgresql+psycopg://{quote(pg_user, safe='')}:{password}"
                f"@127.0.0.1:{pg_port}/{quote(self.postgres_db, safe='')}"
            )

        user = self.mongo_initdb_root_username if docker else self.mongodb_user
        secret = self.mongo_initdb_root_password if docker else self.mongodb_password
        port = self.docker_mongodb_port if docker else 27017
        if self.mongodb_uri and self.mongodb_password:
            uri = self.mongodb_uri.get_secret_value()
            if uri.startswith("mongodb+srv://") and ":<db_password>@" in uri:
                parsed = urlsplit(uri)
                if parsed.password == "<db_password>" and (parsed.hostname or "").endswith(".mongodb.net"):
                    password = quote(self.mongodb_password.get_secret_value(), safe="")
                    self.mongodb_uri = SecretStr(uri.replace(":<db_password>@", f":{password}@", 1))
        if not self.mongodb_uri and secret and user:
            database = quote(self.mongodb_database, safe="")
            auth_source = "admin" if docker else database
            password = quote(secret.get_secret_value(), safe="")
            self.mongodb_uri = SecretStr(
                f"mongodb://{quote(user, safe='')}:{password}"
                f"@127.0.0.1:{port}/{database}?authSource={auth_source}"
            )
        return self

    def _require(self, *fields: str) -> Self:
        for field in fields:
            value = getattr(self, field)
            if isinstance(value, SecretStr):
                value = value.get_secret_value()
            if not value or not value.strip():
                raise ValueError(f"{field.upper()} is required")
        return self

    def require_gemini(self) -> Self:
        return self._require("google_api_key", "gemini_model")

    def require_langsmith(self) -> Self:
        return self._require("langsmith_api_key", "langsmith_project")

    def _validate_uri(
        self, field: str, value: SecretStr | None, parser: type[PostgresDsn] | type[MongoDsn]
    ) -> Self:
        if value is None or not value.get_secret_value().strip():
            raise ValueError(f"{field} is required")
        try:
            parser(value.get_secret_value())
        except ValidationError:
            raise ValueError(f"Invalid {field}") from None
        return self

    def require_postgres(self) -> Self:
        return self._validate_uri("DATABASE_URL", self.database_url, PostgresDsn)

    def require_mongodb(self) -> Self:
        self._validate_uri("MONGODB_URI", self.mongodb_uri, MongoDsn)
        return self._require("mongodb_database")
