"""Offline tests using PostgreSQL's SQL compiler, without a database client."""

from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import DateTime, Enum, create_mock_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateIndex, CreateTable

from src.database.schema import initialize_schema
from src.models.schema import Base, FinalSchedule, WaitingListEntry


def compile_sql(statement):
    return " ".join(str(statement.compile(dialect=postgresql.dialect())).split())


def test_schema_compiles_in_dependency_order():
    configure_mappers()
    statements = []
    engine = create_mock_engine(
        "postgresql+psycopg://", lambda sql, *args, **kw: statements.append(compile_sql(sql))
    )
    Base.metadata.create_all(engine, checkfirst=False)
    tables = [s.split()[2] for s in statements if s.startswith("CREATE TABLE")]
    assert set(tables) == {
        "customers", "technicians", "visits", "waiting_list", "call_responses", "final_schedule"
    }
    assert sum(s.startswith("CREATE TYPE") for s in statements) == 6
    for table in Base.metadata.tables.values():
        for fk in table.foreign_keys:
            assert tables.index(fk.column.table.name) < tables.index(table.name)


def test_keys_and_required_fields():
    expected = {
        "visits.customer_id": "customers.id",
        "waiting_list.visit_id": "visits.id",
        "call_responses.visit_id": "visits.id",
        "final_schedule.visit_id": "visits.id",
        "final_schedule.technician_id": "technicians.id",
    }
    actual = {}
    for table in Base.metadata.tables.values():
        assert list(table.primary_key.columns.keys()) == ["id"]
        for fk in table.foreign_keys:
            assert not fk.parent.nullable
            actual[str(fk.parent)] = fk.target_fullname
        assert isinstance(table.c.status.type, Enum)
        assert not table.c.status.nullable
        assert all(c.type.timezone for c in table.c if isinstance(c.type, DateTime))
        assert table.c.created_at.server_default is not None
        assert table.c.updated_at.onupdate is not None
    assert actual == expected


def test_contact_preferences():
    for name in ("customers", "visits"):
        assert "do_not_call BOOLEAN DEFAULT false NOT NULL" in compile_sql(
            CreateTable(Base.metadata.tables[name])
        )
    assert "do_not_call" in Base.metadata.tables["call_responses"].c.status.type.enums


def test_booking_exclusion():
    ddl = compile_sql(CreateTable(FinalSchedule.__table__))
    assert "CHECK (ends_at > starts_at)" in ddl
    assert "starts_at TIMESTAMP WITH TIME ZONE NOT NULL" in ddl
    assert "ends_at TIMESTAMP WITH TIME ZONE NOT NULL" in ddl
    assert (
        "EXCLUDE USING gist (technician_id WITH =, "
        "tstzrange(starts_at, ends_at, '[)') WITH &&) WHERE (status <> 'cancelled')"
    ) in ddl


@pytest.mark.parametrize(
    "model, predicate",
    [(WaitingListEntry, "status = 'waiting'"), (FinalSchedule, "status <> 'cancelled'")],
)
def test_partial_unique_indexes(model, predicate):
    indexes = [compile_sql(CreateIndex(i)) for i in model.__table__.indexes if i.unique]
    assert any(f"(visit_id) WHERE {predicate}" in sql for sql in indexes)


def test_initializer_installs_extension_first():
    engine = MagicMock()
    engine.dialect.name = "postgresql"
    connection = engine.begin.return_value.__enter__.return_value
    connection.exec_driver_sql.return_value.scalar_one.return_value = "voice_ai_agent"
    with patch.object(Base.metadata, "create_all") as create:
        create.side_effect = lambda conn: conn.exec_driver_sql.assert_called_with(
            "CREATE EXTENSION IF NOT EXISTS btree_gist"
        )
        initialize_schema(engine)
        create.assert_called_once_with(connection)


def test_initializer_rejects_other_dialects():
    engine = MagicMock()
    engine.dialect.name = "sqlite"
    with pytest.raises(ValueError, match="PostgreSQL"):
        initialize_schema(engine)
    engine.begin.assert_not_called()


def test_wrong_database_rejected_before_ddl():
    engine = MagicMock()
    engine.dialect.name = "postgresql"
    connection = engine.begin.return_value.__enter__.return_value
    connection.exec_driver_sql.return_value.scalar_one.return_value = "postgres"
    with pytest.raises(ValueError, match="voice_ai_agent"):
        initialize_schema(engine)
    connection.exec_driver_sql.assert_called_once_with("SELECT current_database()")
