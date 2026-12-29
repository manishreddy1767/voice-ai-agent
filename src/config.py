"""Load settings locally. Call require_* before creating each service client."""

from pathlib import Path
from typing import Self

from pydantic import MongoDsn, PostgresDsn, SecretStr, ValidationError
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
    langsmith_api_key: SecretStr | None = None
    langsmith_tracing: bool = False
    langsmith_project: str = "voice-ai-agent"
    database_url: SecretStr | None = None
    mongodb_uri: SecretStr | None = None
    mongodb_database: str = ""
    app_timezone: str = "Asia/Kolkata"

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
