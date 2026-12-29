"""Keypad simulation only. No telephone or external voice API is used."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from pymongo.errors import PyMongoError
from sqlalchemy import Connection, Engine, select, text
from sqlalchemy.orm import Session

from src.database.mongodb import TranscriptRepository
from src.models.schema import (
    BookingStatus, CallResponse, CallStatus, Customer, FinalSchedule, Visit, VisitStatus,
)

IST = ZoneInfo("Asia/Kolkata")
PROMPTS = {
    "English": (
        "Your repair visit is scheduled for {slot} IST. Press 1 to confirm, "
        "2 to cancel, or 3 to request a different time."
    ),
    "Hindi": (
        "आपकी मरम्मत की बुकिंग {slot} बजे है। पुष्टि के लिए 1, "
        "रद्द करने के लिए 2 या समय बदलने के लिए 3 दबाएँ।"
    ),
}
MESSAGES = {
    "English": {
        CallStatus.CONFIRMED: "Your visit is confirmed.",
        CallStatus.CANCELLED: "Your visit has been cancelled.",
        CallStatus.RESCHEDULE: "Your request to change the time has been recorded.",
        CallStatus.INVALID_RESPONSE: "Invalid key.",
        CallStatus.NO_ANSWER: "No answer.",
    },
    "Hindi": {
        CallStatus.CONFIRMED: "आपकी बुकिंग की पुष्टि हो गई है।",
        CallStatus.CANCELLED: "आपकी बुकिंग रद्द कर दी गई है।",
        CallStatus.RESCHEDULE: "समय बदलने का आपका अनुरोध दर्ज कर लिया गया है।",
        CallStatus.INVALID_RESPONSE: "गलत बटन दबाया गया।",
        CallStatus.NO_ANSWER: "कोई जवाब नहीं मिला।",
    },
}
KEYS = {"1": CallStatus.CONFIRMED, "2": CallStatus.CANCELLED, "3": CallStatus.RESCHEDULE}


@dataclass(frozen=True)
class CallResult:
    call_id: str
    status: CallStatus
    attempts: int
    transcript: str


class TranscriptPending(RuntimeError):
    def __init__(self, call_id: str):
        self.call_id = call_id
        super().__init__(f"Call committed. Retry sync_transcript for {call_id}")


class CallingAgent:
    def __init__(self, bind: Engine | Connection, transcripts: TranscriptRepository):
        self.bind = bind
        self.transcripts = transcripts

    def call(self, visit_id: int, responses: Iterable[str | int | None], *,
             call_id: str | None = None, defer_booking: bool = False) -> CallResult:
        """Read at most three keypad responses, including the first attempt."""
        replayable = call_id is not None
        if call_id is None:
            call_id = uuid4().hex
        if not call_id.strip() or call_id.startswith("decision:"):
            raise ValueError("Invalid call ID")
        with Session(self.bind, join_transaction_mode="create_savepoint") as session, session.begin():
            if replayable:
                if session.get_bind().dialect.name == "postgresql":
                    session.execute(text("SELECT pg_advisory_xact_lock(8429164)"))
                history = session.scalars(select(CallResponse).where(
                    CallResponse.call_id == call_id, ~CallResponse.notes.startswith("decision:")
                ).order_by(CallResponse.id)).all()
                if history:
                    if history[0].visit_id != visit_id:
                        raise ValueError("Call belongs to another visit")
                    status = history[-1].status
                    if status == CallStatus.DO_NOT_CALL:
                        return CallResult(call_id, status, 0, "")
                    transcript = "\n".join(row.notes for row in history)
                    self.transcripts.save_ivr(call_id, transcript)
                    return CallResult(call_id, status, len(history), transcript)
            row = session.execute(
                select(Visit, Customer, FinalSchedule)
                .join(Customer, Customer.id == Visit.customer_id)
                .join(FinalSchedule, FinalSchedule.visit_id == Visit.id)
                .where(Visit.id == visit_id, FinalSchedule.status == BookingStatus.SCHEDULED)
                .with_for_update()
            ).one_or_none()
            if row is None:
                raise ValueError("A scheduled booking is required")
            visit, customer, booking = row
            if customer.do_not_call or visit.do_not_call:
                session.add(CallResponse(
                    visit_id=visit_id, call_id=call_id, status=CallStatus.DO_NOT_CALL,
                    notes="Skipped before contact",
                ))
                return CallResult(call_id, CallStatus.DO_NOT_CALL, 0, "")
            if visit.status != VisitStatus.PENDING:
                raise ValueError("Visit is no longer pending confirmation")

            lang = "Hindi" if customer.preferred_language == "Hindi" else "English"
            start = booking.starts_at
            local = start.astimezone(IST) if start.tzinfo else start.replace(tzinfo=IST)
            prompt = PROMPTS[lang].format(slot=local.strftime("%d/%m/%Y %H:%M"))
            inputs = iter(responses)
            turns = []
            for attempt in range(1, 4):
                try:
                    response = next(inputs)
                except StopIteration:
                    if turns:
                        attempt -= 1
                        break
                    response = None
                key = "" if response is None else str(response).strip()
                status = KEYS.get(key, CallStatus.INVALID_RESPONSE) if key else CallStatus.NO_ANSWER
                # Never persist arbitrary caller input.
                label = key if key in KEYS else ("?" if key else "-")
                message = MESSAGES[lang][status]
                if defer_booking and key in KEYS:
                    message = ("आपका जवाब दर्ज किया गया है।" if lang == "Hindi"
                               else "Your response has been recorded.")
                turn = f"{prompt}\nDTMF: {label}\n{message}"
                turns.append(turn)
                session.add(CallResponse(
                    visit_id=visit_id, call_id=call_id, status=status, notes=turn,
                    called_at=datetime.now(UTC),
                ))
                if status != CallStatus.INVALID_RESPONSE:
                    break

            if not defer_booking:
                if status == CallStatus.CONFIRMED:
                    visit.status = VisitStatus.CONFIRMED
                elif status == CallStatus.CANCELLED:
                    visit.status = VisitStatus.CANCELLED
                    booking.status = BookingStatus.CANCELLED
                elif status == CallStatus.RESCHEDULE:
                    visit.status = VisitStatus.RESCHEDULE_REQUESTED

        transcript = "\n".join(turns)
        try:
            self.transcripts.save_ivr(call_id, transcript)
        except PyMongoError:
            raise TranscriptPending(call_id) from None
        return CallResult(call_id, status, attempt, transcript)

    def sync_transcript(self, call_id: str) -> None:
        """Recover a failed MongoDB write without repeating the call."""
        with Session(self.bind, join_transaction_mode="create_savepoint") as session:
            turns = session.scalars(
                select(CallResponse.notes)
                .where(CallResponse.call_id == call_id, CallResponse.status != CallStatus.DO_NOT_CALL,
                       ~CallResponse.notes.startswith("decision:"))
                .order_by(CallResponse.id)
            ).all()
        if not turns:
            raise ValueError("No transcript for this call")
        self.transcripts.save_ivr(call_id, "\n".join(turns))
