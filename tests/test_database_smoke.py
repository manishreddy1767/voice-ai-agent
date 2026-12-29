"""Use the same synthetic records for offline and opt-in Atlas verification."""

import os
from contextlib import ExitStack
from uuid import uuid4

import mongomock
import pytest
from pymongo.errors import PyMongoError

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
def test_mongodb_authenticated(live_mongo):
    try:
        verify_records(live_mongo)
    except PyMongoError as exc:
        pytest.fail(f"MongoDB CRUD or cleanup failed ({type(exc).__name__})", pytrace=False)


def test_mongo_preflight_redacts_tls_error(monkeypatch):
    from unittest.mock import MagicMock

    from pymongo.errors import ServerSelectionTimeoutError

    from tests import conftest

    client = MagicMock()
    monkeypatch.setattr(conftest, "MongoClient", client)
    db = client.return_value.__enter__.return_value.__getitem__.return_value
    db.command.side_effect = ServerSelectionTimeoutError("private TLSV1_ALERT_INTERNAL_ERROR")
    with pytest.raises(pytest.fail.Exception, match="TLS peer internal error") as failure:
        with conftest.checked_mongo(MagicMock()):
            pytest.fail("Unexpected successful connection")
    assert "private" not in str(failure.value)
    assert client.call_args.kwargs["serverSelectionTimeoutMS"] == 10000
    assert client.call_args.kwargs["connectTimeoutMS"] == 5000
    client.return_value.__exit__.assert_called_once()
