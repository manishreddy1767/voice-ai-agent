from datetime import date, timedelta
from itertools import combinations

import pytest
from sqlalchemy import MetaData, create_engine, select
from sqlalchemy.dialects.postgresql import ExcludeConstraint

from src.database.seed import IST, dataset, write_rows
from src.models.schema import Base, Customer, FinalSchedule, Technician, Visit, WaitingListEntry

DAY = date(2026, 12, 30)


def test_simulation_relationships():
    rows = dataset(DAY)
    assert [len(rows[m]) for m in (Customer, Technician, Visit, FinalSchedule, WaitingListEntry)] == [
        14, 3, 14, 10, 4
    ]
    customers = {r["id"] for r in rows[Customer]}
    technicians = {r["id"] for r in rows[Technician]}
    visits = {r["id"] for r in rows[Visit]}
    booked = {r["visit_id"] for r in rows[FinalSchedule]}
    waiting = {r["visit_id"] for r in rows[WaitingListEntry]}
    assert len(customers) == len(visits) == 14
    assert {r["customer_id"] for r in rows[Visit]} == customers
    assert booked.isdisjoint(waiting) and booked | waiting == visits
    assert {r["technician_id"] for r in rows[FinalSchedule]} == technicians
    assert {r["preferred_language"] for r in rows[Customer]} == {"Hindi", "English"}
    assert all(r["landmark"] for r in rows[Customer])
    assert all(r["phone"].startswith("SIM-") for r in rows[Customer] + rows[Technician])


def test_slots_are_local_and_do_not_overlap():
    rows = dataset(DAY)
    visits = {r["id"]: r for r in rows[Visit]}
    for visit in visits.values():
        assert visit["requested_at"].tzinfo == IST
        assert visit["requested_at"].date() == DAY
        assert visit["requested_at"] < visit["available_until"]
    for booking in rows[FinalSchedule]:
        visit = visits[booking["visit_id"]]
        assert visit["requested_at"] <= booking["starts_at"] < booking["ends_at"] <= visit["available_until"]
    for a, b in combinations(rows[FinalSchedule], 2):
        if a["technician_id"] == b["technician_id"]:
            assert a["ends_at"] <= b["starts_at"] or b["ends_at"] <= a["starts_at"]


@pytest.fixture
def connection():
    # Exercise data writes offline. The live PostgreSQL suite covers GiST.
    metadata = MetaData()
    for table in Base.metadata.sorted_tables:
        clone = table.to_metadata(metadata)
        for constraint in list(clone.constraints):
            if isinstance(constraint, ExcludeConstraint):
                clone.constraints.remove(constraint)
    with create_engine("sqlite://").begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        metadata.create_all(conn)
        yield conn


def test_repeatable_seeding(connection):
    assert write_rows(connection, DAY) == 45
    assert write_rows(connection, DAY) == 0
    tomorrow = DAY + timedelta(days=1)
    assert write_rows(connection, tomorrow) == 24
    assert write_rows(connection, tomorrow) == 0
    for model, records in dataset(tomorrow).items():
        assert set(connection.scalars(select(model.id))) == {r["id"] for r in records}


def test_unrelated_data_preserved(connection):
    table = Customer.__table__
    connection.execute(table.insert().values(id=1, name="Existing", phone="TEST", address="Test"))
    write_rows(connection, DAY)
    assert connection.scalar(select(Customer.name).where(Customer.id == 1)) == "Existing"
    connection.execute(table.update().where(Customer.id == -1).values(phone="UNRELATED"))
    with pytest.raises(ValueError, match="Conflicting"):
        write_rows(connection, DAY)
