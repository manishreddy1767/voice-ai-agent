"""Use the same synthetic records for offline and opt-in Atlas verification."""

import os
from contextlib import ExitStack
from uuid import uuid4

import mongomock
import pytest
from pymongo import MongoClient

from src.config import Settings
from src.database.mongodb import DecisionRepository, ExtractionRepository, TranscriptRepository


def verify_records(db):
    call_id = uuid4().hex
    transcripts = TranscriptRepository(db)
    extractions = ExtractionRepository(db)
    decisions = DecisionRepository(db)
    payload = {"appliance": "test", "preferences": {"days": ["Monday"]}}

    with ExitStack() as cleanup:
        for repo in (transcripts, extractions, decisions):
            # Register before the write so even a lost acknowledgement is covered.
            cleanup.callback(repo.collection.delete_many, {"call_id": call_id})
        transcript = transcripts.insert(call_id, "Synthetic request for assistance")
        extraction = extractions.insert(call_id, payload)
        routine = decisions.insert(call_id, "test", "collect")
        escalation = decisions.insert(call_id, "test", "review", human_escalation=True)

        assert transcripts.get(transcript)["transcript"] == "Synthetic request for assistance"
        assert extractions.get(extraction)["payload"] == payload
        result = extractions.collection.update_one(
            {"_id": extraction, "call_id": call_id},
            {"$set": {"payload.appliance": "updated"}},
        )
        assert result.modified_count == 1
        assert extractions.get(extraction)["payload"]["appliance"] == "updated"
        assert decisions.get(routine)["human_escalation"] is False
        assert [r["_id"] for r in decisions.for_call(call_id)] == [routine, escalation]
        assert [r["_id"] for r in decisions.human_escalations(call_id)] == [escalation]

    for repo in (transcripts, extractions, decisions):
        assert repo.for_call(call_id) == []


def test_repository_round_trip():
    db = mongomock.MongoClient().voice_ai_agent
    decisions = DecisionRepository(db)
    existing = decisions.insert("existing", "test", "review", human_escalation=True)
    verify_records(db)
    assert [r["_id"] for r in decisions.human_escalations()] == [existing]


def test_cleanup_on_failed_read(monkeypatch):
    db = mongomock.MongoClient().voice_ai_agent
    def fail(*args):
        raise RuntimeError("simulated read failure")

    monkeypatch.setattr(ExtractionRepository, "get", fail)
    with pytest.raises(RuntimeError, match="simulated"):
        verify_records(db)
    assert all(db[name].count_documents({}) == 0 for name in db.list_collection_names())


@pytest.mark.skipif(os.getenv("RUN_DB_SMOKE") != "1", reason="Live database tests disabled")
def test_mongodb_authenticated():
    stage = 'configuration'
    try:
        settings = Settings().require_mongodb()
        if settings.mongodb_database != "voice_ai_agent":
            pytest.fail("Expected voice_ai_agent")
        stage = 'connection and authentication'
        with MongoClient(
            settings.mongodb_uri.get_secret_value(),
            serverSelectionTimeoutMS=10000,
            timeoutMS=10000,
        ) as client:
            db = client[settings.mongodb_database]
            assert db.command("ping")["ok"] == 1
            assert db.command("connectionStatus")["authInfo"]["authenticatedUsers"]
            stage = 'CRUD and cleanup'
            verify_records(db)
    except Exception as exc:
        error = type(exc).__name__
        if isinstance(getattr(exc, "code", None), int):
            error += f" code {exc.code}"
    else:
        return
    pytest.fail(f"MongoDB {stage} failed ({error})", pytrace=False)
