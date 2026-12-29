"""PostgreSQL persistence models. Only final_schedule reserves technician time."""

from datetime import datetime
from enum import StrEnum, auto

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    false,
    func,
    literal_column,
    text,
)
from sqlalchemy.dialects.postgresql import ExcludeConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class CustomerStatus(StrEnum):
    ACTIVE = auto()
    INACTIVE = auto()


class TechnicianStatus(StrEnum):
    ACTIVE = auto()
    ON_LEAVE = auto()
    INACTIVE = auto()


class VisitStatus(StrEnum):
    PENDING = auto()
    CONFIRMED = auto()
    RESCHEDULE_REQUESTED = auto()
    CANCELLED = auto()
    COMPLETED = auto()


class WaitingStatus(StrEnum):
    WAITING = auto()
    ASSIGNED = auto()
    WITHDRAWN = auto()


class CallStatus(StrEnum):
    CONFIRMED = auto()
    RESCHEDULE = auto()
    CANCELLED = auto()
    NO_ANSWER = auto()
    INVALID_RESPONSE = auto()
    DO_NOT_CALL = auto()
    ESCALATED = auto()


class BookingStatus(StrEnum):
    SCHEDULED = auto()
    IN_PROGRESS = auto()
    COMPLETED = auto()
    CANCELLED = auto()


def status_column(kind: type[StrEnum], default: StrEnum | None = None):
    enum = Enum(
        kind,
        name=kind.__name__.lower(),
        values_callable=lambda members: [member.value for member in members],
        validate_strings=True,
    )
    return mapped_column(enum, server_default=default.value if default else None)


class Base(DeclarativeBase):
    pass


class Record(Base):
    __abstract__ = True

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Customer(Record):
    __tablename__ = "customers"

    name: Mapped[str]
    phone: Mapped[str]
    address: Mapped[str]
    landmark: Mapped[str | None]
    preferred_language: Mapped[str | None]
    do_not_call: Mapped[bool] = mapped_column(server_default=false())
    status: Mapped[CustomerStatus] = status_column(CustomerStatus, CustomerStatus.ACTIVE)


class Technician(Record):
    __tablename__ = "technicians"

    name: Mapped[str]
    phone: Mapped[str]
    status: Mapped[TechnicianStatus] = status_column(TechnicianStatus, TechnicianStatus.ACTIVE)


class Visit(Record):
    __tablename__ = "visits"

    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    appliance: Mapped[str]
    issue: Mapped[str]
    available_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    do_not_call: Mapped[bool] = mapped_column(server_default=false())
    status: Mapped[VisitStatus] = status_column(VisitStatus, VisitStatus.PENDING)


class WaitingListEntry(Record):
    __tablename__ = "waiting_list"

    visit_id: Mapped[int] = mapped_column(ForeignKey("visits.id"))
    status: Mapped[WaitingStatus] = status_column(WaitingStatus, WaitingStatus.WAITING)

    __table_args__ = (
        Index("uq_waiting_visit", visit_id, unique=True, postgresql_where=text("status = 'waiting'")),
    )


class CallResponse(Record):
    __tablename__ = "call_responses"

    visit_id: Mapped[int] = mapped_column(ForeignKey("visits.id"), index=True)
    call_id: Mapped[str | None]
    status: Mapped[CallStatus] = status_column(CallStatus)
    notes: Mapped[str | None]
    called_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FinalSchedule(Record):
    __tablename__ = "final_schedule"

    visit_id: Mapped[int] = mapped_column(ForeignKey("visits.id"))
    technician_id: Mapped[int] = mapped_column(ForeignKey("technicians.id"))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[BookingStatus] = status_column(BookingStatus, BookingStatus.SCHEDULED)

    __table_args__ = (
        CheckConstraint("ends_at > starts_at", name="ck_booking_positive_duration"),
        Index(
            "uq_booked_visit", visit_id, unique=True,
            postgresql_where=text("status <> 'cancelled'"),
        ),
        # Half-open intervals permit a new booking exactly when another ends.
        ExcludeConstraint(
            (technician_id, "="),
            (func.tstzrange(starts_at, ends_at, literal_column("'[)'")), "&&"),
            name="ex_technician_overlap",
            using="gist",
            where=text("status <> 'cancelled'"),
        ),
    )
