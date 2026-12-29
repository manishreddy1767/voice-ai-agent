from datetime import date, datetime, timedelta

import mongomock
import pytest
from pymongo.errors import AutoReconnect
from sqlalchemy import func, select, update

from src.agents.calling_agent import CallingAgent
from src.agents.decision_agent import DecisionAgent, Slot
from src.agents.detail_agent import DetailResult
from src.database.mongodb import DecisionRepository, TranscriptRepository
from src.database.seed import IST, write_rows
from src.models.schema import (
    BookingStatus, CallResponse, CallStatus, Customer, FinalSchedule, Technician,
    TechnicianStatus, Visit, VisitStatus, WaitingListEntry, WaitingStatus,
)
from src.rag.pipeline import Answer


@pytest.fixture
def agent(connection):
    write_rows(connection, date(2030, 1, 2))
    return DecisionAgent(connection, DecisionRepository(mongomock.MongoClient().test))


def details(**changes):
    data = dict(appliance_problem="leak", landmark="park", preferred_time_slot="Friday",
                changed_intent=None, ambiguous_timing=False, urgent=False, safety_hazard=False,
                do_not_call=False, unclear=False, customer_questions=[])
    return DetailResult(**(data | changes))


def slot(hour, minute=0):
    start = datetime(2030, 1, 2, hour, minute, tzinfo=IST)
    return Slot(start, start + timedelta(minutes=90))


def active(conn, visit_id):
    return conn.execute(select(FinalSchedule.__table__).where(
        FinalSchedule.visit_id == visit_id, FinalSchedule.status == BookingStatus.SCHEDULED,
    )).one_or_none()


def test_confirm_and_changed_intent(agent, connection):
    result = agent.decide("one", -1, CallStatus.CONFIRMED)
    assert result.decision == "confirmed"
    assert connection.scalar(select(Visit.status).where(Visit.id == -1)) == VisitStatus.CONFIRMED
    result = agent.decide("two", -1, CallStatus.CONFIRMED, details=details(changed_intent="cancel"))
    assert result.decision == "cancelled" and not active(connection, -1)
    assert agent.decisions.for_call("two")[0]["reason"] == result.reason


def test_fifo_after_ivr_cancel(agent, connection):
    # Seed IDs are negative. Make -12 older than -14 despite ID order.
    connection.execute(update(WaitingListEntry).where(WaitingListEntry.id == -12)
                       .values(created_at=datetime(2020, 1, 1)))
    caller = CallingAgent(connection, TranscriptRepository(mongomock.MongoClient().test))
    call = caller.call(-3, [2])
    result = agent.decide(call.call_id, -3, call.status)
    assert result.allocated_visit_ids == [-12]
    assert active(connection, -12).technician_id == -1
    assert not active(connection, -14)
    assert connection.scalar(select(WaitingListEntry.status).where(
        WaitingListEntry.id == -12)) == WaitingStatus.ASSIGNED
    assert agent.decide(call.call_id, -3, call.status) == result
    assert len(agent.decisions.for_call(call.call_id)) == 1


def test_busy_then_release(agent, connection):
    original = active(connection, -3)
    for key in ("a", "b"):
        result = agent.decide(key, -3, CallStatus.RESCHEDULE, slot=slot(9))
        assert result.decision == "waitlisted"
        assert active(connection, -3) == original
    assert connection.scalar(select(func.count()).select_from(WaitingListEntry)
                             .where(WaitingListEntry.visit_id == -3)) == 1
    result = agent.decide("c", -1, CallStatus.CANCELLED)
    assert result.allocated_visit_ids[0] == -3
    assert len(result.allocated_visit_ids) == 2
    assert active(connection, -3).starts_at.hour == 9


def test_overlap_and_adjacent(agent, connection):
    connection.execute(update(Technician).where(Technician.id != -1)
                       .values(status=TechnicianStatus.ON_LEAVE))
    assert agent.decide("a", -1, CallStatus.RESCHEDULE, slot=slot(11, 30)).decision == "waitlisted"
    result = agent.decide("b", -1, CallStatus.RESCHEDULE, slot=slot(12, 30))
    assert result.decision == "rescheduled"
    assert active(connection, -1).starts_at.hour == 12
    assert not active(connection, -13)


@pytest.mark.parametrize("flags", [
    {"safety_hazard": True}, {"urgent": True}, {"ambiguous_timing": True},
    {"unclear": True}, {"changed_intent": "other"}, {"customer_questions": ["Price?"]},
])
def test_escalate(agent, connection, flags):
    result = agent.decide("abc", -1, CallStatus.CANCELLED, details=details(**flags))
    assert result.human_escalation and active(connection, -1)
    assert result.reason and len(result.reason.splitlines()) == 1
    assert agent.decisions.human_escalations("abc")[0]["reason"] == result.reason


def test_unknown_price_and_no_answer(agent):
    assert agent.decide("a", -2, CallStatus.CONFIRMED, answers=(Answer(),)).human_escalation
    assert agent.decide("b", -2, CallStatus.NO_ANSWER).human_escalation
    assert agent.decide("c", -2, CallStatus.RESCHEDULE).human_escalation


def test_opt_out_even_when_urgent(agent, connection):
    result = agent.decide("a", -13, CallStatus.CONFIRMED,
                          details=details(do_not_call=True, urgent=True))
    assert result.human_escalation
    for model in (Customer, Visit):
        assert connection.scalar(select(model.do_not_call).where(model.id == -13))
    assert not agent.decide("b", -2, CallStatus.CANCELLED).allocated_visit_ids


def test_retry_after_mongo_failure(agent, connection, monkeypatch):
    def fail(*args):
        raise AutoReconnect()

    with monkeypatch.context() as patch:
        patch.setattr(agent.decisions, "save_decision", fail)
        with pytest.raises(AutoReconnect):
            agent.decide("a", -2, CallStatus.CANCELLED)
    booking = active(connection, -13)
    assert booking
    result = agent.decide("a", -2, CallStatus.CANCELLED)
    assert result.allocated_visit_ids == [-13]
    assert active(connection, -13) == booking
    assert connection.scalar(select(func.count()).select_from(CallResponse)) == 1
    with pytest.raises(ValueError):
        agent.decide("a", -1, CallStatus.CANCELLED)


def test_conflict_rolls_back_replacement_and_fifo(agent, connection, monkeypatch):
    from types import SimpleNamespace

    from sqlalchemy.exc import IntegrityError

    from src.agents import decision_agent

    original = active(connection, -2)
    replace = decision_agent._replace

    def race(session, visit, *args):
        replace(session, visit, *args)
        if visit.id == -13:
            error = Exception("simulated exclusion failure")
            error.diag = SimpleNamespace(constraint_name="ex_technician_overlap")
            raise IntegrityError(None, None, error)

    monkeypatch.setattr(decision_agent, "_replace", race)
    result = agent.decide("race", -2, CallStatus.RESCHEDULE, slot=slot(18))
    assert result.human_escalation and "conflict" in result.reason
    assert active(connection, -2) == original
    assert not active(connection, -13)
    assert connection.scalar(select(WaitingListEntry.status).where(
        WaitingListEntry.visit_id == -13)) == WaitingStatus.WAITING
    assert agent.decisions.human_escalations("race")


def test_review_blocks_later_assignment(agent, connection):
    result = agent.decide("a", -13, CallStatus.CONFIRMED, details=details(safety_hazard=True))
    assert result.human_escalation
    agent.decide("b", -2, CallStatus.CANCELLED)
    assert not active(connection, -13)


def test_direct_opt_out(agent, connection):
    result = agent.decide("a", -1, CallStatus.DO_NOT_CALL)
    assert result.decision == "do_not_call" and active(connection, -1)
    assert connection.scalar(select(Customer.do_not_call).where(Customer.id == -1))
