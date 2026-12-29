"""Transactional repair scheduling with a replayable MongoDB decision log."""

from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
from sqlalchemy import Connection, Engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.agents.detail_agent import DetailResult
from src.database.mongodb import DecisionRepository
from src.models.schema import (
    BookingStatus, CallResponse, CallStatus, Customer, CustomerStatus, FinalSchedule,
    Technician, TechnicianStatus, Visit, VisitStatus, WaitingListEntry, WaitingStatus,
)
from src.rag.pipeline import Answer
from src.services.observability import traced

IST = ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True)
class Slot:
    start: datetime
    end: datetime

    def __post_init__(self):
        if self.start.utcoffset() is None or self.end.utcoffset() is None or self.start >= self.end:
            raise ValueError("Expected an increasing timezone-aware interval")


class Decision(BaseModel):
    visit_id: int
    decision: str
    reason: str
    human_escalation: bool = False
    allocated_visit_ids: list[int] = Field(default_factory=list)


def _booking(session, visit_id):
    return session.scalar(select(FinalSchedule).where(
        FinalSchedule.visit_id == visit_id, FinalSchedule.status != BookingStatus.CANCELLED,
    ).with_for_update())


def _waiting(session, visit_id):
    return session.scalar(select(WaitingListEntry).where(
        WaitingListEntry.visit_id == visit_id, WaitingListEntry.status == WaitingStatus.WAITING,
    ).with_for_update())


def _available(session, start, end, visit_id, technician_id=None):
    busy = select(FinalSchedule.id).where(
        FinalSchedule.technician_id == Technician.id,
        FinalSchedule.status != BookingStatus.CANCELLED,
        FinalSchedule.starts_at < end, FinalSchedule.ends_at > start,
    )
    if visit_id is not None:
        busy = busy.where(FinalSchedule.visit_id != visit_id)
    busy = busy.exists()
    query = select(Technician).where(Technician.status == TechnicianStatus.ACTIVE, ~busy)
    if technician_id is not None:
        query = query.where(Technician.id == technician_id)
    return session.scalar(query.order_by(Technician.id).limit(1).with_for_update())


def _replace(session, visit, old, technician_id, start, end):
    if old:
        old.status = BookingStatus.CANCELLED
        session.flush()  # Release both unique and exclusion constraints before inserting.
    session.add(FinalSchedule(visit_id=visit.id, technician_id=technician_id,
                              starts_at=start, ends_at=end))
    waiting = _waiting(session, visit.id)
    if waiting:
        waiting.status = WaitingStatus.ASSIGNED
    session.flush()


def _fill(session, released):
    """A waiting reschedule can release another interval. Each assignment leaves the queue."""
    assigned = []
    while released:
        start, end = released.starts_at, released.ends_at
        tech = _available(session, start, end, None, released.technician_id)
        if not tech:
            break
        candidates = session.scalars(
            select(Visit).join(WaitingListEntry).join(Customer, Customer.id == Visit.customer_id)
            .where(
                WaitingListEntry.status == WaitingStatus.WAITING,
                Visit.status.in_([VisitStatus.PENDING, VisitStatus.RESCHEDULE_REQUESTED]),
                Visit.requested_at <= start, Visit.available_until >= end,
                Customer.status == CustomerStatus.ACTIVE,
                Customer.do_not_call.is_(False), Visit.do_not_call.is_(False),
            ).order_by(WaitingListEntry.created_at, WaitingListEntry.id).with_for_update()
        )
        for visit in candidates:
            old = _booking(session, visit.id)
            if old and (old.status != BookingStatus.SCHEDULED or
                        visit.status != VisitStatus.RESCHEDULE_REQUESTED):
                continue
            visit.status = VisitStatus.PENDING
            _replace(session, visit, old, tech.id, start, end)
            assigned.append(visit.id)
            released = old
            break
        else:
            break
    return assigned


class DecisionAgent:
    def __init__(self, bind: Engine | Connection, decisions: DecisionRepository):
        self.bind = bind
        self.decisions = decisions

    @traced("decision.execute")
    def decide(self, call_id: str, visit_id: int, status: CallStatus, *,
               details: DetailResult | None = None, answers: tuple[Answer, ...] = (),
               slot: Slot | None = None) -> Decision:
        """One final decision per call. Retry the same ID after a MongoDB failure."""
        if not isinstance(call_id, str) or not call_id.strip():
            raise ValueError("A call ID is required")
        with Session(self.bind, join_transaction_mode="create_savepoint") as session, session.begin():
            if session.get_bind().dialect.name == "postgresql":
                # Serialize FIFO selection and replay checks with the simulation seeder.
                session.execute(text("SELECT pg_advisory_xact_lock(8429164)"))
            prior = session.scalar(select(CallResponse).where(
                CallResponse.call_id == call_id, CallResponse.notes.startswith("decision:")
            ))
            if prior is None:  # Read audit rows written before shared call IDs.
                prior = session.scalar(select(CallResponse).where(
                    CallResponse.call_id == f"decision:{call_id}"))
            if prior:
                if prior.visit_id != visit_id:
                    raise ValueError("Call already decided for another visit")
                result = Decision.model_validate_json(prior.notes.removeprefix("decision:"))
            else:
                visit = session.get(Visit, visit_id, with_for_update=True)
                if not visit:
                    raise ValueError("Unknown visit")
                customer = session.get(Customer, visit.customer_id, with_for_update=True)
                if status == CallStatus.DO_NOT_CALL or (details and details.do_not_call):
                    customer.do_not_call = visit.do_not_call = True
                try:
                    with session.begin_nested():
                        result = self._apply(session, visit, customer, status, details, answers, slot)
                except IntegrityError as exc:
                    constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
                    if constraint not in {"ex_technician_overlap", "uq_active_booking_visit",
                                          "uq_waiting_visit"}:
                        raise
                    result = Decision(visit_id=visit_id, decision="review", human_escalation=True,
                                      reason="Concurrent scheduling conflict requires review.")
                audit_status = {
                    "confirmed": CallStatus.CONFIRMED, "cancelled": CallStatus.CANCELLED,
                    "rescheduled": CallStatus.RESCHEDULE, "waitlisted": CallStatus.RESCHEDULE,
                    "do_not_call": CallStatus.DO_NOT_CALL,
                }.get(result.decision, CallStatus.ESCALATED)
                session.add(CallResponse(visit_id=visit_id, call_id=call_id, status=audit_status,
                                         notes="decision:" + result.model_dump_json()))
        self.decisions.save_decision(call_id, result.model_dump(mode="json"))
        return result

    @staticmethod
    def _apply(session, visit, customer, status, details, answers, slot):
        def outcome(action, reason, released=None):
            if action in ("review", "do_not_call"):
                queued = _waiting(session, visit.id)
                if queued:
                    queued.status = WaitingStatus.WITHDRAWN
            assigned = _fill(session, released)
            if assigned:
                reason += " Released time assigned in eligible FIFO order."
            return Decision(visit_id=visit.id, decision=action, reason=reason,
                            human_escalation=action == "review", allocated_visit_ids=assigned)

        if details and (details.urgent or details.safety_hazard):
            return outcome("review", "Urgent issue or safety hazard requires immediate review.")
        if details and (details.unclear or details.ambiguous_timing or details.extraction_failed):
            return outcome("review", "Unclear response or timing requires clarification.")
        if (details and len(answers) < len(details.customer_questions)) or any(
            a.human_escalation or not a.source or not a.answer for a in answers
        ):
            return outcome("review", "Unsupported question or unknown price requires review.")
        if customer.do_not_call or visit.do_not_call:
            return outcome("do_not_call", "Contact suppressed by customer preference.")
        if details and details.changed_intent:
            status = {"confirm": CallStatus.CONFIRMED, "cancel": CallStatus.CANCELLED,
                      "reschedule": CallStatus.RESCHEDULE}.get(details.changed_intent)
        booking = _booking(session, visit.id)
        if visit.status == VisitStatus.COMPLETED or (booking and booking.status != BookingStatus.SCHEDULED):
            return outcome("review", "Work already started or completed.")
        waiting = _waiting(session, visit.id)
        if status == CallStatus.CANCELLED:
            if booking:
                booking.status = BookingStatus.CANCELLED
            elif visit.status == VisitStatus.CANCELLED:
                # The IVR may already have released this reservation.
                booking = session.scalar(select(FinalSchedule).where(
                    FinalSchedule.visit_id == visit.id, FinalSchedule.status == BookingStatus.CANCELLED,
                ).order_by(FinalSchedule.updated_at.desc(), FinalSchedule.id.desc()).limit(1))
            visit.status = VisitStatus.CANCELLED
            if waiting:
                waiting.status = WaitingStatus.WITHDRAWN
            session.flush()
            return outcome("cancelled", "Customer cancelled the visit.", booking)
        if visit.status == VisitStatus.CANCELLED or customer.status != CustomerStatus.ACTIVE:
            return outcome("review", "Inactive customer or cancelled visit cannot be booked.")
        if status == CallStatus.CONFIRMED and booking:
            if details and not all((details.appliance_problem, details.landmark,
                                    details.preferred_time_slot)):
                return outcome("review", "Incomplete visit details require clarification.")
            technician = session.get(Technician, booking.technician_id, with_for_update=True)
            if technician.status != TechnicianStatus.ACTIVE:
                return outcome("review", "The reserved technician is unavailable.")
            visit.status = VisitStatus.CONFIRMED
            if waiting:
                waiting.status = WaitingStatus.WITHDRAWN
            return outcome("confirmed", "Customer confirmed the existing reservation.")
        if status not in (CallStatus.RESCHEDULE, CallStatus.CONFIRMED):
            return outcome("review", "No unambiguous booking instruction.")
        if not slot:
            return outcome("review", "A verified replacement interval is required.")
        start, end = slot.start.astimezone(IST), slot.end.astimezone(IST)
        visit.requested_at, visit.available_until = start, end
        tech = _available(session, start, end, visit.id)
        if not tech:
            visit.status = VisitStatus.RESCHEDULE_REQUESTED
            if not waiting:
                session.add(WaitingListEntry(visit_id=visit.id))
            return outcome("waitlisted", "No active technician is free for the requested interval.")
        _replace(session, visit, booking, tech.id, start, end)
        visit.status = VisitStatus.CONFIRMED
        if booking:
            return outcome("rescheduled", "Reserved the requested replacement interval.", booking)
        return outcome("confirmed", "Reserved the requested available interval.")
