"""Offline by default. Live usage requires separate, explicit authorization."""

import os
from unittest.mock import patch

import pytest
from langchain_core.messages import AIMessage
from pydantic import BaseModel, ValidationError

from src.config import Settings
from src.services.gemini import GeminiError, GeminiService


class Reply(BaseModel):
    answer: int


@pytest.fixture
def settings():
    return Settings(
        _env_file=None, google_api_key="mock-only", gemini_model="gemini-test",
        gemini_timeout_seconds=12.5, gemini_max_retries=0,
    )


@pytest.fixture
def client():
    with patch("src.services.gemini.ChatGoogleGenerativeAI") as constructor:
        yield constructor


@pytest.mark.parametrize("retries", [0, 2, 3])
def test_client_configuration_and_reuse(client, settings, retries):
    settings.gemini_max_retries = retries
    service = GeminiService(settings)
    client.assert_called_once_with(
        model="gemini-test", api_key=settings.google_api_key, timeout=12.5,
        max_retries=retries + 1, vertexai=False,
    )
    client.return_value.invoke.return_value = AIMessage(content=[{"type": "text", "text": "OK"}])
    assert service.generate("First") == service.generate("Second") == "OK"
    assert client.call_count == 1


@pytest.mark.parametrize("field,value", [
    ("gemini_max_retries", -1), ("gemini_max_retries", 4),
    ("gemini_timeout_seconds", 0), ("gemini_timeout_seconds", 301),
])
def test_invalid_bounds(field, value):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{field: value})


def test_missing_config(client):
    for field in ("google_api_key", "gemini_model"):
        with pytest.raises(ValueError, match=field.upper()):
            GeminiService(Settings(_env_file=None, google_api_key="test", gemini_model="test")
                          .model_copy(update={field: None}))
    client.assert_not_called()


@pytest.mark.parametrize("result", [Reply(answer=42), {"answer": 42}])
def test_structured_output(client, settings, result):
    structured = client.return_value.with_structured_output
    structured.return_value.invoke.return_value = result
    reply = GeminiService(settings).generate_structured("Question", Reply)
    assert reply == Reply(answer=42)
    structured.assert_called_once_with(Reply, method="json_schema")
    structured.return_value.invoke.assert_called_once_with("Question")


def test_bad_output(client, settings):
    service = GeminiService(settings)
    client.return_value.with_structured_output.return_value.invoke.return_value = {"answer": "private"}
    with pytest.raises(GeminiError, match="did not match") as exc:
        service.generate_structured("Question", Reply)
    assert "private" not in str(exc.value)
    client.return_value.invoke.return_value = AIMessage(content="")
    with pytest.raises(GeminiError, match="no text"):
        service.generate("Question")


def test_invalid_input_never_invokes(client, settings):
    service = GeminiService(settings)
    with pytest.raises(ValueError):
        service.generate(" ")
    with pytest.raises(TypeError):
        service.generate_structured("Question", dict)
    client.return_value.invoke.assert_not_called()
    client.return_value.with_structured_output.assert_not_called()


@pytest.mark.parametrize("stage", ["init", "text", "structured"])
def test_failures_redacted(client, settings, stage):
    failure = TimeoutError("mock-only private-prompt")
    if stage == "init":
        client.side_effect = failure
    elif stage == "text":
        client.return_value.invoke.side_effect = failure
    else:
        client.return_value.with_structured_output.return_value.invoke.side_effect = failure
    with pytest.raises(GeminiError) as exc:
        service = GeminiService(settings)
        if stage == "structured":
            service.generate_structured("private-prompt", Reply)
        else:
            service.generate("private-prompt")
    assert exc.value.__suppress_context__
    assert "mock-only" not in str(exc.value)
    assert "private-prompt" not in str(exc.value)


@pytest.mark.skipif(
    os.getenv("RUN_GEMINI_LIVE") != "1",
    reason="Requires explicit approval for one potentially billable Gemini request",
)
def test_gemini_live():
    service = GeminiService(Settings(gemini_max_retries=0))
    result = service.generate_structured("What is 20 plus 22?", Reply)
    assert result.answer == 42
