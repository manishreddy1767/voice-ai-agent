"""Call artifacts stored in MongoDB, linked by the same application call ID."""

from datetime import UTC, datetime

from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.database import Database


class CallRepository:
    collection_name: str

    def __init__(self, database: Database):
        self.collection = database[self.collection_name]

    def _insert(self, call_id: str, **fields) -> ObjectId:
        if not isinstance(call_id, str) or not call_id.strip():
            raise ValueError("A call ID is required")
        return self.collection.insert_one(
            {"call_id": call_id, "created_at": datetime.now(UTC), **fields}
        ).inserted_id

    def get(self, record_id: ObjectId) -> dict | None:
        return self.collection.find_one({"_id": record_id})

    def save_once(self, stage: str, call_id: str, **fields) -> dict:
        """Return the first committed artifact for this stage, even on replay."""
        if not isinstance(call_id, str) or not call_id.strip():
            raise ValueError("A call ID is required")
        return self.collection.find_one_and_update(
            {"_id": f"{stage}:{call_id}"},
            {"$setOnInsert": dict(call_id=call_id, created_at=datetime.now(UTC), **fields)},
            upsert=True, return_document=ReturnDocument.AFTER,
        )

    def for_call(self, call_id: str) -> list[dict]:
        return list(self.collection.find({"call_id": call_id}).sort([("created_at", 1), ("_id", 1)]))


class TranscriptRepository(CallRepository):
    collection_name = "call_transcripts"

    def save_ivr(self, call_id: str, transcript: str) -> None:
        """An acknowledged write can safely be retried for the same call."""
        self.collection.update_one(
            {"_id": f"ivr:{call_id}"},
            {"$setOnInsert": {
                "call_id": call_id, "transcript": transcript, "created_at": datetime.now(UTC),
            }},
            upsert=True,
        )

    def insert(self, call_id: str, transcript: str) -> ObjectId:
        return self._insert(call_id, transcript=transcript)


class ExtractionRepository(CallRepository):
    collection_name = "extracted_json"

    def insert(self, call_id: str, payload: dict) -> ObjectId:
        return self._insert(call_id, payload=payload)


class DecisionRepository(CallRepository):
    collection_name = "agent_decision_logs"

    def save_decision(self, call_id: str, payload: dict) -> None:
        """Mirror a committed scheduling decision once, including after retries."""
        self.collection.update_one(
            {"_id": f"decision:{call_id}"},
            {"$setOnInsert": {
                "call_id": call_id, "agent": "decision_agent", "created_at": datetime.now(UTC),
                **payload,
            }},
            upsert=True,
        )

    def insert(
        self, call_id: str, agent: str, decision: str, *, human_escalation: bool = False
    ) -> ObjectId:
        return self._insert(
            call_id, agent=agent, decision=decision, human_escalation=human_escalation
        )

    def human_escalations(self, call_id: str | None = None) -> list[dict]:
        query = {"human_escalation": True}
        if call_id is not None:
            query["call_id"] = call_id
        return list(self.collection.find(query).sort([("created_at", -1), ("_id", -1)]))
