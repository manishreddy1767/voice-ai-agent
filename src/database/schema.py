"""Explicit initialization for a new PostgreSQL database. No import-time I/O."""

from sqlalchemy import Engine

from src.models.schema import Base


def initialize_schema(engine: Engine) -> None:
    """Create missing objects and apply the additive IVR schema upgrade."""
    if engine.dialect.name != "postgresql":
        raise ValueError("Schema initialization requires PostgreSQL")
    with engine.begin() as connection:
        if connection.exec_driver_sql("SELECT current_database()").scalar_one() != "voice_ai_agent":
            raise ValueError("Refusing schema changes outside voice_ai_agent")
        connection.exec_driver_sql("SET LOCAL search_path TO public")
        # GiST needs the integer equality operator class for technician_id.
        connection.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS btree_gist")
        Base.metadata.create_all(connection)
        connection.exec_driver_sql(
            "ALTER TYPE public.callstatus ADD VALUE IF NOT EXISTS 'invalid_response'"
        )
        connection.exec_driver_sql(
            "ALTER TABLE public.call_responses ADD COLUMN IF NOT EXISTS call_id VARCHAR"
        )
