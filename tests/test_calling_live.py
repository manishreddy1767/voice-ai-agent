"""Live IVR round trip using a rolled-back booking and a unique transcript."""

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pymongo import MongoClient
from sqlalchemy import create_engine, make_url, select
from sqlalchemy.orm import Session

from src.agents.calling_agent import CallingAgent
from src.config import Settings
from src.database.mongodb import TranscriptRepository
from src.database.schema import initialize_schema
from src.models.schema import CallResponse, CallStatus, Customer, FinalSchedule, Technician, Visit


@pytest.mark.skipif(os.getenv("RUN_DB_SMOKE") != "1", reason="Live database tests disabled")
def test_live_call(monkeypatch):
    call_id = uuid4()
    monkeypatch.setattr("src.agents.calling_agent.uuid4", lambda: call_id)
    settings = Settings().require_postgres().require_mongodb()
    url = make_url(settings.database_url.get_secret_value())
    if url.database != "voice_ai_agent" or settings.mongodb_database != "voice_ai_agent":
        pytest.fail("Unexpected integration database")
    engine = create_engine(url.set(drivername="postgresql+psycopg"), hide_parameters=True)
    try:
        if os.getenv("INIT_VOICE_SCHEMA") == "1":
            initialize_schema(engine)
        with engine.connect() as conn, MongoClient(
            settings.mongodb_uri.get_secret_value(), timeoutMS=10000, serverSelectionTimeoutMS=10000
        ) as client:
            assert conn.exec_driver_sql("SELECT current_database()").scalar_one() == "voice_ai_agent"
            conn.exec_driver_sql("SET LOCAL search_path TO public")
            repo = TranscriptRepository(client[settings.mongodb_database])
            try:
                with Session(conn) as session:
                    customer = Customer(name="Test", phone="TEST", address="Test", preferred_language="Hindi")
                    tech = Technician(name="Test", phone="TEST")
                    session.add_all([customer, tech])
                    session.flush()
                    visit = Visit(customer_id=customer.id, appliance="Test", issue="Test")
                    session.add(visit)
                    session.flush()
                    start = datetime.now(UTC) + timedelta(days=1)
                    session.add(FinalSchedule(
                        technician_id=tech.id, visit_id=visit.id, starts_at=start,
                        ends_at=start + timedelta(hours=1),
                    ))
                    session.flush()
                    result = CallingAgent(conn, repo).call(visit.id, ["#", 1])
                    history = select(CallResponse.status).where(
                        CallResponse.call_id == call_id.hex
                    ).order_by(CallResponse.id)
                    assert session.scalars(history).all() == [CallStatus.INVALID_RESPONSE, CallStatus.CONFIRMED]
                    assert repo.for_call(call_id.hex)[0]["transcript"] == result.transcript
            finally:
                conn.rollback()
                repo.collection.delete_one({"_id": f"ivr:{call_id.hex}", "call_id": call_id.hex})
            assert not repo.for_call(call_id.hex)
            assert not conn.scalars(history).all()
    finally:
        engine.dispose()
