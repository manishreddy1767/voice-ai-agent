"""Check every field passed to the SDK without sending test data to LangSmith."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import mongomock
import pytest

from src.agents.calling_agent import CallingAgent
from src.agents.decision_agent import DecisionAgent
from src.agents.detail_agent import DetailAgent, Details
from src.config import Settings
from src.database.mongodb import DecisionRepository, TranscriptRepository
from src.database.seed import write_rows
from src.graph.workflow import build_graph
from src.rag.pipeline import RAGPipeline, Selection
from src.services.gemini import GeminiService
from src.services.observability import client_for, correlation
from tests.test_langsmith_live import verified_link


@pytest.fixture
def traced_graph(connection):
    settings = Settings(_env_file=None, langsmith_tracing=True, langsmith_api_key="private-key",
                        langsmith_project="sandbox", google_api_key="private-google", gemini_model="test")
    write_rows(connection, date(2030, 1, 2))
    db = mongomock.MongoClient().test
    with patch("src.services.gemini.ChatGoogleGenerativeAI") as model, patch(
        "src.services.observability.Client"
    ) as sdk:
        llm = GeminiService(settings)
        graph = build_graph(CallingAgent(connection, TranscriptRepository(db)), DetailAgent(llm, db),
                            RAGPipeline(llm), DecisionAgent(connection, DecisionRepository(db)),
                            settings=settings)
        yield graph, sdk.return_value, model.return_value.with_structured_output.return_value


def runs(client):
    return [call.kwargs for call in client.create_run.call_args_list]


def test_private_nested_spans(traced_graph):
    graph, client, model = traced_graph
    model.invoke.side_effect = [
        Details(appliance_problem="private-problem", landmark="private-landmark",
                preferred_time_slot="private-time", changed_intent=None, urgent=False,
                safety_hazard=False, do_not_call=False, ambiguous_timing=False,
                customer_questions=["Inspection fee?"], unclear=False),
        Selection(source="prices.json#inspection", language="en"),
    ]
    call_id = uuid4().hex
    state = graph.invoke(dict(visit_id=-2, responses=[1],
                              transcript="private-problem private-landmark private-time Inspection fee?"),
                         {"configurable": {"thread_id": call_id}})
    assert state["decision"]["decision"] == "confirmed"
    spans = runs(client)
    assert {r["name"] for r in spans} == {
        "repair.workflow", "node.call", "node.detail", "gemini.structured", "node.rag",
        "rag.bm25", "node.decision", "decision.execute",
    }
    root = spans[-1]
    assert root["outputs"] == {"outcome": "confirmed"}
    assert root["parent_run_id"] is None
    by_id = {r["id"]: r for r in spans}
    for r in spans:
        assert r["trace_id"] == root["id"]
        assert r["project_name"] == "sandbox"
        assert r["extra"] == {"metadata": {"call_id": call_id}}
        assert not r["inputs"] and r["error"] is None
        if r is not root:
            assert r["dotted_order"].startswith(by_id[r["parent_run_id"]]["dotted_order"] + ".")
            assert r["outputs"] == {}
    assert "private-" not in repr(spans) and "Inspection fee" not in repr(spans)


def test_error_redacted(traced_graph):
    graph, client, model = traced_graph
    model.invoke.side_effect = ValueError("private-provider-error")
    result = graph.invoke(dict(visit_id=-2, responses=[1], transcript="private-text"),
                          {"configurable": {"thread_id": "private-label"}})
    assert result["__interrupt__"]
    spans = runs(client)
    assert "private-" not in repr(spans)
    assert any(r["name"] == "gemini.structured" and r["error"] == "Execution failed" for r in spans)
    assert spans[-1]["outputs"] == {"outcome": "review"}
    assert spans[-1]["extra"]["metadata"]["call_id"] == correlation("private-label")


def test_sdk_failure_does_not_retry_booking(traced_graph):
    graph, client, _ = traced_graph
    client.create_run.side_effect = RuntimeError("offline")
    state = graph.invoke(dict(visit_id=-2, responses=[1]), {"configurable": {"thread_id": "demo"}})
    assert state["decision"]["decision"] == "confirmed"
    assert sum(r["name"] == "decision.execute" for r in runs(client)) == 1


def test_disabled():
    with patch("src.services.observability.Client") as sdk:
        assert client_for(Settings(_env_file=None, langsmith_tracing=False)) is None
        sdk.assert_not_called()


def test_verify_before_publication(traced_graph):
    graph, client, _ = traced_graph
    call_id, trace_id = uuid4().hex, uuid4()
    graph.invoke(dict(visit_id=-1, responses=[None]),
                 {"configurable": {"thread_id": call_id}, "run_id": trace_id})
    reader = Mock()
    rows = [SimpleNamespace(**row, events=None, serialized=None, tags=None) for row in runs(client)]
    reader.list_runs.return_value = rows
    expected = {"repair.workflow", "node.call", "node.decision", "decision.execute", "node.handoff"}
    args = (reader, "sandbox", trace_id, call_id, "review", expected)
    rows[0].inputs = {"transcript": "private"}
    with pytest.raises(RuntimeError, match="Unexpected trace data"):
        verified_link(*args)
    reader.share_run.assert_not_called()
    rows[0].inputs = {}
    verified_link(*args)
    reader.share_run.assert_called_once_with(trace_id)
