from datetime import date

import mongomock
import pytest
from pymongo.errors import AutoReconnect
from sqlalchemy import select

from src.agents.calling_agent import CallingAgent, TranscriptPending
from src.database.mongodb import TranscriptRepository
from src.database.seed import write_rows
from src.models.schema import (
    BookingStatus, CallResponse, CallStatus, Customer, FinalSchedule, Visit, VisitStatus,
)


@pytest.fixture
def agent(connection):
    write_rows(connection, date(2030, 1, 2))
    return CallingAgent(connection, TranscriptRepository(mongomock.MongoClient().test))


@pytest.mark.parametrize("visit_id, prompt", [(-1, "दबाएँ"), (-2, "Press 1")])
@pytest.mark.parametrize("inputs, outcome, state", [
    ([1], CallStatus.CONFIRMED, VisitStatus.CONFIRMED),
    (["2"], CallStatus.CANCELLED, VisitStatus.CANCELLED),
    (["3"], CallStatus.RESCHEDULE, VisitStatus.RESCHEDULE_REQUESTED),
    ([None, 1], CallStatus.NO_ANSWER, VisitStatus.PENDING),
    ([], CallStatus.NO_ANSWER, VisitStatus.PENDING),
    ([" "], CallStatus.NO_ANSWER, VisitStatus.PENDING),
])
def test_outcomes(agent, connection, visit_id, prompt, inputs, outcome, state):
    result = agent.call(visit_id, inputs)
    assert result.status == outcome and result.attempts == 1
    assert prompt in result.transcript and "02/01/2030" in result.transcript
    assert connection.scalar(select(Visit.status).where(Visit.id == visit_id)) == state
    booking = connection.scalar(select(FinalSchedule.status).where(FinalSchedule.visit_id == visit_id))
    assert booking == (BookingStatus.CANCELLED if inputs == ["2"] else BookingStatus.SCHEDULED)
    assert connection.execute(select(CallResponse.visit_id, CallResponse.call_id, CallResponse.status)).one() == (
        visit_id, result.call_id, outcome
    )
    assert agent.transcripts.for_call(result.call_id)[0]["transcript"] == result.transcript


@pytest.mark.parametrize("inputs, expected", [
    (["#", "1"], ["invalid_response", "confirmed"]),
    (["0", None], ["invalid_response", "no_answer"]),
    (["9", "*", "3"], ["invalid_response", "invalid_response", "reschedule"]),
    (["private", "5", 0, 1], ["invalid_response"] * 3),
])
def test_retry_history(connection, agent, inputs, expected):
    result = agent.call(-2, inputs)
    assert result.attempts == len(expected)
    assert result.status == expected[-1]
    assert "private" not in result.transcript
    assert connection.scalars(select(CallResponse.status).order_by(CallResponse.id)).all() == expected
    assert len(agent.transcripts.for_call(result.call_id)) == 1


@pytest.mark.parametrize("model", [Customer, Visit])
def test_do_not_call(connection, agent, model):
    connection.execute(model.__table__.update().where(model.id == -1).values(do_not_call=True))
    result = agent.call(-1, None)  # Would fail if the input were consumed.
    assert result.attempts == 0 and not result.transcript
    assert connection.scalar(select(CallResponse.status)) == CallStatus.DO_NOT_CALL
    assert connection.scalar(select(Visit.status).where(Visit.id == -1)) == VisitStatus.PENDING
    assert agent.transcripts.for_call(result.call_id) == []


def test_skip_waitlisted_and_already_handled(agent):
    with pytest.raises(ValueError):
        agent.call(-11, [1])
    agent.call(-1, [1])
    with pytest.raises(ValueError):
        agent.call(-1, [2])


def test_recover_transcript_without_redial(agent, connection, monkeypatch):
    def unavailable(*args):
        raise AutoReconnect()

    with monkeypatch.context() as patch:
        patch.setattr(agent.transcripts, "save_ivr", unavailable)
        with pytest.raises(TranscriptPending) as error:
            agent.call(-1, ["#", 1])
    call_id = error.value.call_id
    agent.sync_transcript(call_id)
    agent.sync_transcript(call_id)
    records = agent.transcripts.for_call(call_id)
    assert len(records) == 1 and records[0]["transcript"].count("DTMF") == 2
    assert len(connection.scalars(select(CallResponse.id)).all()) == 2
