"""Set RUN_DB_SMOKE=1 to verify live databases. Schema creation is opt-in."""

import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.config import Settings
from src.database.schema import initialize_schema
from src.models.schema import Customer, FinalSchedule, Technician, Visit

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_SMOKE") != "1", reason="Live database tests disabled"
)


def test_postgres_authenticated():
    try:
        url = make_url(Settings().require_postgres().database_url.get_secret_value())
        if url.database != "voice_ai_agent" or not url.username or not url.password:
            pytest.fail("Expected credentials for voice_ai_agent")
        if url.drivername == "postgresql":
            url = url.set(drivername="postgresql+psycopg")
        engine = create_engine(url, connect_args={"connect_timeout": 5}, hide_parameters=True)
        try:
            with engine.connect() as conn:
                target = conn.exec_driver_sql("SELECT current_user, current_database()").one()
                if target != (url.username, "voice_ai_agent"):
                    pytest.fail("Unexpected PostgreSQL identity or database")
            if os.getenv("INIT_VOICE_SCHEMA") == "1":
                initialize_schema(engine)
            expected = {"customers", "technicians", "visits", "waiting_list",
                        "call_responses", "final_schedule"}
            assert expected <= set(inspect(engine).get_table_names(schema="public"))
            with Session(engine) as session:
                session.execute(text("SET LOCAL search_path TO public"))
                check_bookings(session)
                session.rollback()
        finally:
            engine.dispose()
    except Exception as exc:
        error = type(exc).__name__
    else:
        return
    pytest.fail(f"PostgreSQL verification failed ({error})", pytrace=False)


def check_bookings(session):
    customer = Customer(name="Smoke", phone="000", address="Test")
    tech = Technician(name="Smoke", phone="000")
    session.add_all([customer, tech])
    session.flush()
    start = datetime(2035, 1, 1, tzinfo=UTC)

    def book(minutes):
        visit = Visit(customer_id=customer.id, appliance="Test", issue="Test")
        session.add(visit)
        session.flush()
        when = start + timedelta(minutes=minutes)
        session.add(FinalSchedule(visit_id=visit.id, technician_id=tech.id,
                                  starts_at=when, ends_at=when + timedelta(hours=1)))
        session.flush()

    book(0)
    book(60)
    with pytest.raises(IntegrityError) as conflict:
        with session.begin_nested():
            book(30)
    assert conflict.value.orig.sqlstate == "23P01"
    assert conflict.value.orig.diag.constraint_name == "ex_technician_overlap"

    # Exercise the agent's PostgreSQL transaction and replay path inside the
    # smoke test's rollback boundary. Reserve a new interval without releasing
    # any time to the shared waitlist.
    from uuid import uuid4

    import mongomock

    from src.agents.decision_agent import DecisionAgent, Slot
    from src.database.mongodb import DecisionRepository
    from src.models.schema import CallStatus

    visit = Visit(customer_id=customer.id, appliance="Test", issue="Test")
    session.add(visit)
    session.flush()
    agent = DecisionAgent(session.connection(), DecisionRepository(mongomock.MongoClient().test))
    call_id = uuid4().hex
    slot = Slot(start + timedelta(hours=2), start + timedelta(hours=3))
    result = agent.decide(call_id, visit.id, CallStatus.CONFIRMED, slot=slot)
    assert result.decision == "confirmed"
    assert agent.decide(call_id, visit.id, CallStatus.CONFIRMED, slot=slot) == result
    assert len(agent.decisions.for_call(call_id)) == 1
