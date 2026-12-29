"""Reusable Gemini text and Pydantic generation. Importing makes no requests."""

from typing import Protocol, TypeVar

from langchain_core.exceptions import OutputParserException
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel, ValidationError

from src.config import Settings
from src.services.observability import traced

Model = TypeVar("Model", bound=BaseModel)


class StructuredGenerator(Protocol):
    def generate_structured(self, prompt: str, schema: type[Model]) -> Model: ...


class GeminiError(RuntimeError):
    """A sanitized failure safe to report without provider details."""


class GeminiService:
    def __init__(self, settings: Settings | None = None):
        config = (settings or Settings()).require_gemini()
        try:
            self._client = ChatGoogleGenerativeAI(
                model=config.gemini_model.strip(),
                api_key=config.google_api_key,
                vertexai=False,
                timeout=config.gemini_timeout_seconds,
                # langchain-google-genai 4.6.1 maps this to SDK total attempts.
                max_retries=1 + config.gemini_max_retries,
            )
        except Exception:
            raise GeminiError("Gemini client initialization failed.") from None

    @staticmethod
    def _check_prompt(prompt: str) -> None:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("A non-empty prompt is required.")

    @traced("gemini.generate", "llm")
    def generate(self, prompt: str) -> str:
        """Generate text, including from a response containing multiple text blocks."""
        self._check_prompt(prompt)
        try:
            text = self._client.invoke(prompt).text
        except Exception:
            raise GeminiError("Gemini request failed.") from None
        if not isinstance(text, str) or not text.strip():
            raise GeminiError("Gemini returned no text.")
        return text

    @traced("gemini.structured", "llm")
    def generate_structured(self, prompt: str, schema: type[Model]) -> Model:
        """Use native JSON schema output and return a validated Pydantic model."""
        self._check_prompt(prompt)
        if not isinstance(schema, type) or not issubclass(schema, BaseModel):
            raise TypeError("Expected a Pydantic model class.")
        try:
            runnable = self._client.with_structured_output(schema, method="json_schema")
            return schema.model_validate(runnable.invoke(prompt))
        except (ValidationError, OutputParserException):
            raise GeminiError("Gemini response did not match the schema.") from None
        except Exception:
            raise GeminiError("Gemini structured request failed.") from None
