"""M7 acceptance scenarios through the compiled graph, with real retrieval and offline stores."""

from datetime import date, datetime, timedelta
from unittest.mock import create_autospec

import mongomock
import pytest
from langgraph.types import Command
from pymongo.errors import AutoReconnect
from sqlalchemy import select

from src.agents.calling_agent import CallingAgent
from src.agents.decision_agent import DecisionAgent, Slot
from src.agents.detail_agent import DetailAgent, Details
from src.config import Settings
from src.database.mongodb import DecisionRepository, TranscriptRepository
from src.database.seed import IST, write_rows
from src.graph.workflow import build_graph
from src.models.schema import (
    BookingStatus, CallResponse, Customer, FinalSchedule, Visit, VisitStatus, WaitingListEntry,
)
from src.rag.pipeline import RAGPipeline, Selection
from src.services.gemini import GeminiError, GeminiService

CONFIG = {"configurable": {"thread_id": "scenario"}}


@pytest.fixture
def db():
    return mongomock.MongoClient().test


@pytest.fixture
def llm():
    return create_autospec(GeminiService, instance=True)


@pytest.fixture
def graph(connection, db, llm):
    write_rows(connection, date(2030, 1, 2))
    return build_graph(CallingAgent(connection, TranscriptRepository(db)), DetailAgent(llm, db),
                       RAGPipeline(llm), DecisionAgent(connection, DecisionRepository(db)),
                       settings=Settings(_env_file=None, langsmith_tracing=False))


def extracted(**changes):
    return Details(**(dict(appliance_problem=None, landmark=None, preferred_time_slot=None,
                           changed_intent=None, ambiguous_timing=False, safety_hazard=False,
                           urgent=False, do_not_call=False, customer_questions=[], unclear=False)
                      | changes))


def run(graph, keys, **kwargs):
    return graph.invoke(dict(visit_id=-2, responses=keys, **kwargs), CONFIG)


def check_review(state, connection):
    assert state["__interrupt__"][0].value["call_id"] == "scenario"
    assert state["decision"]["human_escalation"]
    assert connection.scalar(select(Visit.status).where(Visit.id == -2)) == VisitStatus.PENDING
    assert connection.scalar(select(FinalSchedule.status).where(
        FinalSchedule.visit_id == -2)) == BookingStatus.SCHEDULED


def test_01_invalid_seven(graph, connection, llm):
    result = run(graph, [7])
    assert result["status"] == "invalid_response" and result["attempts"] == 1
    check_review(result, connection)
    llm.generate_structured.assert_not_called()


def test_02_no_answer(graph, connection):
    result = run(graph, [None])
    assert result["status"] == "no_answer" and result["attempts"] == 1
    check_review(result, connection)


def test_03_changed_intent(graph, connection, llm):
    llm.generate_structured.return_value = extracted(changed_intent="reschedule")
    result = run(graph, [1], transcript="Actually, I will not be home.")
    assert "interval" in result["decision"]["reason"]
    check_review(result, connection)


def test_04_ambiguous_timing(graph, connection, llm):
    llm.generate_structured.return_value = extracted(
        ambiguous_timing=True, preferred_time_slot="after lunch, maybe")
    result = run(graph, [3], transcript="Come sometime after lunch, maybe.")
    assert "timing" in result["decision"]["reason"]
    check_review(result, connection)


def test_05_full_slot(graph, connection, llm):
    llm.generate_structured.return_value = extracted(preferred_time_slot="9 am")
    start = datetime(2030, 1, 2, 9, tzinfo=IST)
    result = run(graph, [3], transcript="Come at 9 am", slot=Slot(start, start + timedelta(minutes=90)))
    assert result["decision"]["decision"] == "waitlisted"
    assert connection.scalar(select(WaitingListEntry.id).where(WaitingListEntry.visit_id == -2))
    assert connection.scalar(select(FinalSchedule.status).where(
        FinalSchedule.visit_id == -2)) == BookingStatus.SCHEDULED


def test_06_burning_smell(graph, connection, llm, db):
    llm.generate_structured.return_value = extracted(safety_hazard=True)
    result = run(graph, [1], transcript="There is a burning smell from the appliance.")
    assert "hazard" in result["decision"]["reason"]
    check_review(result, connection)
    resumed = graph.invoke(Command(resume="Technician safety team took over."), CONFIG)
    assert resumed["resolution"] == "Technician safety team took over."
    assert not graph.get_state(CONFIG).next
    assert db.agent_decision_logs.count_documents({"agent": "human"}) == 1
    assert db.agent_decision_logs.count_documents({"agent": "decision_agent"}) == 1
    llm.generate_structured.assert_called_once()


def test_07_unknown_repair_cost(graph, connection, llm):
    question = "How much will the repair cost?"
    llm.generate_structured.return_value = extracted(customer_questions=[question])
    result = run(graph, [1], transcript=question)
    assert result["answers"] == [{"answer": None, "source": None, "human_escalation": True}]
    assert "price" in result["decision"]["reason"]
    check_review(result, connection)


def test_08_opt_out(graph, connection, llm):
    llm.generate_structured.return_value = extracted(do_not_call=True)
    result = run(graph, [1], transcript="Do not call me again.")
    assert result["decision"]["decision"] == "do_not_call"
    for model in (Customer, Visit):
        assert connection.scalar(select(model.do_not_call).where(model.id == -2))
    blocked = graph.invoke(dict(visit_id=-2, responses=[1], transcript="ignored"),
                           {"configurable": {"thread_id": "blocked"}})
    assert blocked["attempts"] == 0
    llm.generate_structured.assert_called_once()


@pytest.mark.parametrize("speech,failure", [
    ("Do not call me again.", "provider"),
    ("मुझे दोबारा फ़ोन मत करना।", "schema"),
    ("Please don't call me again!", "missed"),
    ("Dobara call mat karna", "provider"),
])
def test_opt_out_survives_extraction_failure(graph, connection, llm, db, speech, failure):
    if failure == "provider":
        llm.generate_structured.side_effect = GeminiError("request failed")
    else:
        llm.generate_structured.return_value = {} if failure == "schema" else extracted()
    state = run(graph, [1], transcript=speech)
    assert state["details"]["do_not_call"]
    assert db.extracted_json.find_one({"call_id": "scenario"})["payload"]["do_not_call"]
    if failure != "missed":
        assert state["details"]["extraction_failed"]
        check_review(state, connection)
    for model in (Customer, Visit):
        assert connection.scalar(select(model.do_not_call).where(model.id == -2))
    blocked = graph.invoke(dict(visit_id=-2, responses=[1], transcript="ignored"),
                           {"configurable": {"thread_id": "followup"}})
    assert blocked["attempts"] == 0 and blocked["status"] == "do_not_call"
    llm.generate_structured.assert_called_once()


@pytest.mark.parametrize("speech", [
    "Do not call me again today, call tomorrow.",
    "What happens if I say 'do not call me again'?",
    "Please call me again.", "मुझे दोबारा फ़ोन करना।",
])
def test_failed_extraction_does_not_guess_opt_out(graph, connection, llm, speech):
    llm.generate_structured.side_effect = GeminiError("request failed")
    state = run(graph, [1], transcript=speech)
    check_review(state, connection)
    assert not state["details"]["do_not_call"]
    assert not connection.scalar(select(Customer.do_not_call).where(Customer.id == -2))


def test_supported_rag_and_shared_id(graph, connection, llm, db):
    text = "AC leaks, park, Monday. Inspection fee?"
    llm.generate_structured.side_effect = [
        extracted(appliance_problem="AC leaks", landmark="park", preferred_time_slot="Monday",
                  customer_questions=["Inspection fee?"]),
        Selection(source="prices.json#inspection", language="en"),
    ]
    result = run(graph, [7, 1], transcript=text)
    assert result["answers"][0]["source"] == "prices.json#inspection"
    assert result["decision"]["decision"] == "confirmed"
    assert connection.scalars(select(CallResponse.call_id)).all() == ["scenario"] * 3
    for collection in (db.call_transcripts, db.extracted_json, db.agent_decision_logs):
        assert collection.distinct("call_id") == ["scenario"]


def test_bounded_invalid_keys(graph, connection):
    result = run(graph, [7, 7, 7, 1])
    assert result["attempts"] == 3
    check_review(result, connection)


def test_retry_cancel_fifo(graph, db, connection, monkeypatch):
    save = DecisionRepository.save_decision
    calls = []

    def flaky(self, call_id, payload):
        calls.append(call_id)
        save(self, call_id, payload)
        if len(calls) == 1:
            raise AutoReconnect()

    monkeypatch.setattr(DecisionRepository, "save_decision", flaky)
    result = run(graph, [2])
    assert calls == ["scenario"] * 2
    assert result["decision"]["allocated_visit_ids"] == [-13]
    assert db.agent_decision_logs.count_documents({"agent": "decision_agent"}) == 1
    assert len(connection.scalars(select(FinalSchedule.id).where(
        FinalSchedule.visit_id == -13)).all()) == 1
    assert len(connection.scalars(select(CallResponse.id)).all()) == 2


def test_transcript_exhaustion_then_resume(graph, connection, db, monkeypatch):
    writes = []

    def offline(self, call_id, transcript):
        writes.append(call_id)
        raise AutoReconnect()

    with monkeypatch.context() as patch:
        patch.setattr(TranscriptRepository, "save_ivr", offline)
        with pytest.raises(AutoReconnect):
            run(graph, [1])
    assert writes == ["scenario"] * 3
    assert connection.scalars(select(CallResponse.call_id)).all() == ["scenario"]
    assert not db.agent_decision_logs.count_documents({})
    result = graph.invoke(None, CONFIG)
    assert result["decision"]["decision"] == "confirmed"
    assert connection.scalars(select(CallResponse.call_id)).all() == ["scenario"] * 2
    assert db.call_transcripts.count_documents({}) == 1


def test_replay_detail_and_reschedule(graph, connection, db, llm):
    llm.generate_structured.return_value = extracted(preferred_time_slot="6 pm")
    start = datetime(2030, 1, 2, 18, tzinfo=IST)
    args = dict(transcript="Come at 6 pm", slot=Slot(start, start + timedelta(minutes=90)))
    first = run(graph, [3], **args)
    replay = run(graph, [3], **args)
    assert first["decision"] == replay["decision"]
    assert replay["decision"]["decision"] == "rescheduled"
    assert len(connection.scalars(select(FinalSchedule.id).where(
        FinalSchedule.visit_id == -2)).all()) == 2
    assert db.extracted_json.count_documents({}) == 1
    assert db.agent_decision_logs.count_documents({"agent": "decision_agent"}) == 1
    assert db.call_transcripts.count_documents({}) == 2
    llm.generate_structured.assert_called_once()
