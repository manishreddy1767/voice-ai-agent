"""Dashboard data access and isolated per-session workflow execution."""

from datetime import datetime, timedelta
from uuid import uuid4

from langgraph.types import Command
from pymongo import MongoClient
from sqlalchemy import MetaData, create_engine, select
from sqlalchemy.dialects.postgresql import ExcludeConstraint
from sqlalchemy.pool import StaticPool

from src.agents.calling_agent import CallingAgent, IST
from src.agents.decision_agent import DecisionAgent, Slot
from src.agents.detail_agent import DetailAgent
from src.database.mongodb import DecisionRepository, TranscriptRepository
from src.database.seed import write_rows
from src.graph.workflow import build_graph
from src.models.schema import (
    Base, BookingStatus, Customer, FinalSchedule, Technician, TechnicianStatus,
    Visit, VisitStatus, WaitingListEntry, WaitingStatus,
)
from src.rag.pipeline import RAGPipeline
from src.services.gemini import GeminiError, GeminiService


def practice_stores():
    import mongomock

    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})
    schema = MetaData()
    for table in Base.metadata.sorted_tables:
        clone = table.to_metadata(schema)
        for index in clone.indexes:
            predicate = index.dialect_options["postgresql"].get("where")
            if predicate is not None:
                index.dialect_options["sqlite"]["where"] = predicate
        for constraint in list(clone.constraints):
            if isinstance(constraint, ExcludeConstraint):
                clone.constraints.remove(constraint)
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        schema.create_all(conn)
        write_rows(conn, datetime.now(IST).date() + timedelta(days=1))
    return engine, mongomock.MongoClient().practice


def mongo_store(settings):
    client = MongoClient(settings.require_mongodb().mongodb_uri.get_secret_value(),
                         serverSelectionTimeoutMS=3000, connectTimeoutMS=3000, timeoutMS=5000)
    return client[settings.mongodb_database]


def local(value):
    return value.astimezone(IST) if value.tzinfo else value.replace(tzinfo=IST)


def snapshot(engine):
    bookings = select(
        Visit.id, Visit.appliance, Visit.status, Customer.preferred_language,
        (Customer.do_not_call | Visit.do_not_call).label("blocked"),
        Technician.name, Technician.id.label("tech"), FinalSchedule.starts_at,
        FinalSchedule.ends_at, FinalSchedule.status.label("booking"),
    ).select_from(FinalSchedule).join(Visit).join(Customer).join(
        Technician, Technician.id == FinalSchedule.technician_id
    ).where(FinalSchedule.status.in_([BookingStatus.SCHEDULED, BookingStatus.IN_PROGRESS])
            ).order_by(FinalSchedule.starts_at, Technician.name)
    waiting = select(Visit.id, Visit.appliance, Visit.requested_at, Visit.available_until,
                     WaitingListEntry.created_at).join(WaitingListEntry).where(
        WaitingListEntry.status == WaitingStatus.WAITING
    ).order_by(WaitingListEntry.created_at, WaitingListEntry.id)
    with engine.connect() as conn:
        rows = conn.execute(bookings).all()
        queue = conn.execute(waiting).all()
        active = dict(conn.execute(select(Technician.id, Technician.name).where(
            Technician.status == TechnicianStatus.ACTIVE)).all())
    return rows, queue, active


def full_slot(rows, active):
    for row in rows:
        start = local(row.starts_at)
        end = start + timedelta(minutes=90)
        busy = {r.tech for r in rows if local(r.starts_at) < end and local(r.ends_at) > start}
        if active and set(active) <= busy and start > datetime.now(IST):
            return Slot(start, end)
    return None


def reviews(db):
    logs = DecisionRepository(db).collection
    closed = set(logs.distinct("call_id", {"agent": "human", "decision": "resolved"}))
    return [item for item in logs.find({"agent": "decision_agent", "human_escalation": True})
            .sort("created_at", 1) if item["call_id"] not in closed]


class LazyGemini:
    """Keypad calls work without Gemini. Failed text requests use the agents' review path."""

    def __init__(self, settings):
        self.settings = settings
        self.service = None

    def generate_structured(self, prompt, schema):
        if self.service is None:
            try:
                self.service = GeminiService(self.settings)
            except ValueError:
                raise GeminiError("Gemini unavailable") from None
        return self.service.generate_structured(prompt, schema)


class Desk:
    def __init__(self, engine, db, settings):
        self.db = db
        llm = LazyGemini(settings)
        self.graph = build_graph(
            CallingAgent(engine, TranscriptRepository(db)), DetailAgent(llm, db),
            RAGPipeline(llm), DecisionAgent(engine, DecisionRepository(db)), settings=settings,
        )
        self.last = None
        self.pending = None
        self.steps = []

    def run(self, request=None):
        if request is not None:
            self.pending = {"configurable": {"thread_id": uuid4().hex}}
            self.last = None
            self.steps = []
        if not self.pending:
            raise ValueError("No pending call")
        for update in self.graph.stream(request, self.pending, stream_mode="updates"):
            for node in update:
                self.steps.append("handoff" if node == "__interrupt__" else node)
        self.last = self.graph.get_state(self.pending).values
        self.pending = None

    def resume(self, item, note):
        if not note.strip():
            raise ValueError("A resolution is required")
        call_id = item["call_id"]
        config = {"configurable": {"thread_id": call_id}}
        if self.db.agent_decision_logs.find_one({"_id": f"review:{call_id}"}):
            return
        state = self.graph.get_state(config)
        if not state.values:
            # Rebuild only the interrupt from a committed review after session loss.
            self.graph.update_state(config, {
                "visit_id": item["visit_id"], "call_id": call_id, "answers": [],
                "decision": {"reason": item["reason"], "human_escalation": True},
            }, as_node="decision")
            self.graph.invoke(None, config)
        if self.graph.get_state(config).next != ("handoff",):
            raise ValueError("Checkpoint no longer awaiting handoff")
        self.graph.invoke(Command(resume=note.strip()), config)
        if self.last and self.last["call_id"] == call_id:
            self.last = self.graph.get_state(config).values
            self.steps.append("close_review")
