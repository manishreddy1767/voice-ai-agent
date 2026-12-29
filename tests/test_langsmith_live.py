"""Opt-in live LangSmith export. Only synthetic calls can be published here."""

import json
import os
from datetime import date
from pathlib import Path
from time import sleep
from uuid import uuid4

import mongomock
import pytest

from src.agents.calling_agent import CallingAgent
from src.agents.decision_agent import DecisionAgent
from src.agents.detail_agent import DetailAgent
from src.config import Settings
from src.database.mongodb import DecisionRepository, TranscriptRepository
from src.database.seed import write_rows
from src.graph.workflow import build_graph
from src.rag.pipeline import RAGPipeline
from src.services.gemini import GeminiService


def verified_link(client, project, trace_id, call_id, outcome, required):
    client.flush()
    for _ in range(12):
        rows = list(client.list_runs(project_name=project, trace_id=trace_id))
        if required <= {r.name for r in rows}:
            break
        sleep(1)
    else:
        raise RuntimeError("Incomplete trace")
    for row in rows:
        root = row.id == trace_id
        metadata = dict(row.extra.get("metadata", {}))
        depth = metadata.pop("ls_run_depth", 0)
        failed = outcome == "failed"
        expected = {"outcome": outcome} if root and not failed else {}
        if row.name == "node.handoff":
            expected = {"outcome": "handoff"}
        if (row.trace_id != trace_id or row.name not in required or row.inputs
                or row.error != ("Execution failed" if failed else None)
                or row.events or row.serialized or row.tags
                or set(row.extra) != {"metadata"} or type(depth) is not int
                or metadata != {"call_id": call_id} or (row.outputs or {}) != expected):
            raise RuntimeError("Unexpected trace data")
    if not any(row.id == trace_id and row.name == "repair.workflow" for row in rows):
        raise RuntimeError("Missing root")
    return client.share_run(trace_id)


@pytest.mark.skipif(os.getenv("EXPORT_FAILED_TRACE") != "1", reason="Public export disabled")
def test_failed_unscheduled_visit(connection):
    settings = Settings().require_langsmith()
    assert settings.langsmith_tracing
    write_rows(connection, date(2030, 1, 2))
    db = mongomock.MongoClient().test
    llm = GeminiService(settings)
    graph = build_graph(CallingAgent(connection, TranscriptRepository(db)), DetailAgent(llm, db),
                        RAGPipeline(llm), DecisionAgent(connection, DecisionRepository(db)),
                        settings=settings)
    trace_id, call_id = uuid4(), uuid4().hex
    config = {"configurable": {"thread_id": call_id}, "run_id": trace_id}
    # Seed visit -11 is waiting and has no reservation. The real calling node rejects it.
    with pytest.raises(ValueError, match="A scheduled booking is required"):
        graph.invoke({"visit_id": -11, "responses": [1]}, config)
    assert not db.agent_decision_logs.count_documents({})
    link = verified_link(graph.client, settings.langsmith_project, trace_id, call_id,
                         "failed", {"repair.workflow", "node.call"})
    target = Path("logs/langsmith-failed.json")
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(dict(trace_id=str(trace_id), call_id=call_id, url=link,
                                      outcome="failed"), indent=2), encoding="utf-8")


@pytest.mark.skipif(os.getenv("EXPORT_LANGSMITH_TRACES") != "1", reason="Public export disabled")
def test_public_synthetic_workflows(connection):
    settings = Settings()
    if not settings.langsmith_tracing or not settings.langsmith_api_key:
        pytest.fail("Enable local LangSmith tracing and configure the API key", pytrace=False)
    write_rows(connection, date(2030, 1, 2))
    db = mongomock.MongoClient().test
    llm = GeminiService(settings)
    graph = build_graph(CallingAgent(connection, TranscriptRepository(db)), DetailAgent(llm, db),
                        RAGPipeline(llm), DecisionAgent(connection, DecisionRepository(db)),
                        settings=settings)
    common = {"repair.workflow", "node.call", "node.decision", "decision.execute"}
    target = Path("logs/langsmith-traces.json")
    target.parent.mkdir(exist_ok=True)
    exports = []
    for visit, outcome in [(-1, "confirmed"), (-2, "review")]:
        trace_id = uuid4()
        call_id = uuid4().hex
        config = {"configurable": {"thread_id": call_id}, "run_id": trace_id}
        request = {"visit_id": visit, "responses": [1] if outcome == "confirmed" else [None]}
        required = common.copy()
        if outcome == "review":
            required.add("node.handoff")
        result = graph.invoke(request, config)
        assert result["decision"]["decision"] == outcome
        if outcome == "review":
            assert result["__interrupt__"]
            assert result["status"] == "no_answer"
        try:
            link = verified_link(graph.client, settings.langsmith_project, trace_id,
                                 call_id, outcome, required)
        except Exception as exc:
            pytest.fail(f"Trace verification or sharing failed ({type(exc).__name__})", pytrace=False)
        exports.append(dict(outcome=outcome, reason=result["decision"]["reason"],
                            trace_id=str(trace_id), call_id=call_id, url=link))
        target.write_text(json.dumps(exports, indent=2), encoding="utf-8")
