"""Opt-in real PostgreSQL + Atlas + Gemini exercise using isolated assignment cases."""

import json
import os
from contextlib import ExitStack
from datetime import datetime, time, timedelta
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import pytest
from langgraph.types import Command
from sqlalchemy import create_engine, make_url, select

from src.agents.calling_agent import CallingAgent, IST
from src.agents.decision_agent import DecisionAgent, Slot
from src.agents.detail_agent import DetailAgent
from src.config import Settings
from src.database.mongodb import DecisionRepository, TranscriptRepository
from src.database.seed import write_rows
from src.graph.workflow import build_graph
from src.models.schema import Base, CallResponse, Customer, Visit, WaitingListEntry
from src.rag.pipeline import RAGPipeline
from src.services.gemini import GeminiError, GeminiService

QUERIES = Path(__file__).resolve().parents[1] / "queries"
pytestmark = pytest.mark.skipif(
    os.getenv("RUN_ASSIGNMENT_LIVE") != "1", reason="Requires database and Gemini quota"
)


@pytest.fixture(scope="module")
def gemini_window():
    return []


@pytest.fixture
def pace_requests(transcript, gemini_window):
    # Space the sixth text scenario outside the first minute without retrying errors.
    if transcript:
        if len(gemini_window) >= 5:
            sleep(max(0, 65 - (monotonic() - gemini_window[-5])))
        gemini_window.append(monotonic())


@pytest.fixture
def isolated_postgres():
    settings = Settings().require_postgres()
    url = make_url(settings.database_url.get_secret_value())
    assert url.database == "voice_ai_agent" and url.get_backend_name() == "postgresql"
    engine = create_engine(url.set(drivername="postgresql+psycopg"), hide_parameters=True,
                           connect_args={"connect_timeout": 5})
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("SET LOCAL search_path TO pg_temp, public")
            for table in Base.metadata.sorted_tables:
                conn.exec_driver_sql(
                    f'CREATE TEMP TABLE "{table.name}" (LIKE public."{table.name}" INCLUDING ALL) ON COMMIT DROP'
                )
            tomorrow = datetime.now(IST).date() + timedelta(days=1)
            write_rows(conn, tomorrow)
            schedule = (QUERIES / "tomorrow_schedule.sql").read_text(encoding="utf-8")
            assert len(conn.exec_driver_sql(schedule).all()) == 10
            yield conn, tomorrow
    finally:
        engine.dispose()


@pytest.mark.usefixtures("pace_requests")
@pytest.mark.parametrize("case,key,transcript,expected", [
    (1, 7, None, "review"),
    (2, None, None, "review"),
    (3, 1, "Actually, I will not be home.", "review"),
    (4, 3, "Come sometime after lunch, maybe.", "review"),
    (5, 3, "Please reschedule for tomorrow at 9 am.", "waitlisted"),
    (6, 1, "There is a burning smell from the appliance.", "review"),
    (7, 1, "How much will the repair cost?", "review"),
    (8, 1, "Do not call me again.", "do_not_call"),
], ids=[f"case-{i}" for i in range(1, 9)])
def test_assignment(case, key, transcript, expected, isolated_postgres, live_mongo):
    conn, tomorrow = isolated_postgres
    settings = Settings(gemini_max_retries=0, langsmith_tracing=False)
    llm = GeminiService(settings)
    graph = build_graph(
        CallingAgent(conn, TranscriptRepository(live_mongo)), DetailAgent(llm, live_mongo),
        RAGPipeline(llm), DecisionAgent(conn, DecisionRepository(live_mongo)), settings=settings,
    )
    call_id = uuid4().hex
    config = {"configurable": {"thread_id": call_id}}
    request = dict(visit_id=-2, responses=[key])
    if transcript:
        request["transcript"] = transcript
    if case == 5:
        start = datetime.combine(tomorrow, time(9), IST)
        request["slot"] = Slot(start, start + timedelta(minutes=90))
    with ExitStack() as cleanup:
        for name in ("call_transcripts", "extracted_json", "agent_decision_logs"):
            cleanup.callback(live_mongo[name].delete_many, {"call_id": call_id})
        result = graph.invoke(request, config)
        assert result["call_id"] == call_id
        assert conn.scalars(select(CallResponse.call_id)).all() == [call_id, call_id]
        assert live_mongo.call_transcripts.count_documents({"call_id": call_id}) == (2 if transcript else 1)
        fields = result["details"]
        if case == 8:
            # Check suppression even if the independent live extraction assertion fails.
            assert fields["do_not_call"]
            for model in (Customer, Visit):
                assert conn.scalar(select(model.do_not_call).where(model.id == -2))
            if fields["extraction_failed"]:
                assert result["decision"]["human_escalation"] and result["__interrupt__"]
        if transcript:
            assert not fields["extraction_failed"]
            assert live_mongo.extracted_json.count_documents({"call_id": call_id}) == 1
        assert result["decision"]["decision"] == expected
        assert bool(result.get("__interrupt__")) == (expected == "review")
        if case in (1, 2):
            assert result["status"] == ("invalid_response" if case == 1 else "no_answer")
        elif case == 3:
            assert fields["changed_intent"] == "reschedule"
        elif case == 4:
            assert fields["ambiguous_timing"]
        elif case == 5:
            assert conn.scalar(select(WaitingListEntry.id).where(WaitingListEntry.visit_id == -2))
        elif case == 6:
            assert fields["safety_hazard"]
        elif case == 7:
            assert result["answers"] == [{"answer": None, "source": None, "human_escalation": True}]
        script = (QUERIES / "human_escalations.js").read_text(encoding="utf-8")
        pipeline = json.loads(script.split("aggregate(", 1)[1].rsplit(")", 1)[0])
        pipeline.insert(0, {"$match": {"call_id": call_id}})
        logs = live_mongo.agent_decision_logs
        assert [r["resolved"] for r in logs.aggregate(pipeline)] == ([False] if expected == "review" else [])
        if case == 6:
            graph.invoke(Command(resume="Synthetic safety handoff"), config)
            assert [r["resolved"] for r in logs.aggregate(pipeline)] == [True]


def test_opt_out_during_outage(isolated_postgres, live_mongo):
    """Force only the extraction failure. Both persistence layers are live."""
    class OfflineModel:
        def generate_structured(self, prompt, schema):
            raise GeminiError("Synthetic outage")

    conn, _ = isolated_postgres
    model = OfflineModel()
    graph = build_graph(
        CallingAgent(conn, TranscriptRepository(live_mongo)), DetailAgent(model, live_mongo),
        RAGPipeline(model), DecisionAgent(conn, DecisionRepository(live_mongo)),
        settings=Settings(langsmith_tracing=False),
    )
    call_id, retry_id = uuid4().hex, uuid4().hex
    with ExitStack() as cleanup:
        for name in ("call_transcripts", "extracted_json", "agent_decision_logs"):
            cleanup.callback(live_mongo[name].delete_many, {"call_id": {"$in": [call_id, retry_id]}})
        result = graph.invoke(
            {"visit_id": -2, "responses": [1], "transcript": "Do not call me again."},
            {"configurable": {"thread_id": call_id}},
        )
        assert result["__interrupt__"] and result["details"]["extraction_failed"]
        saved = live_mongo.extracted_json.find_one({"call_id": call_id})
        assert saved["payload"]["do_not_call"]
        for table in (Customer, Visit):
            assert conn.scalar(select(table.do_not_call).where(table.id == -2))
        blocked = graph.invoke({"visit_id": -2, "responses": [1]},
                               {"configurable": {"thread_id": retry_id}})
        assert blocked["status"] == "do_not_call" and blocked["attempts"] == 0
        assert live_mongo.call_transcripts.count_documents({"call_id": retry_id}) == 0
