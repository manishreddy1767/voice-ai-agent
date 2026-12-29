from contextlib import contextmanager

import pytest
from pymongo import MongoClient
from pymongo.errors import PyMongoError
from sqlalchemy import MetaData, create_engine
from sqlalchemy.dialects.postgresql import ExcludeConstraint

from src.config import Settings
from src.models.schema import Base


@pytest.fixture
def connection():
    # Exercise data writes offline. The live PostgreSQL suite covers GiST.
    metadata = MetaData()
    for table in Base.metadata.sorted_tables:
        clone = table.to_metadata(metadata)
        # Preserve partial uniqueness for active bookings and waiting entries.
        for index in clone.indexes:
            predicate = index.dialect_options["postgresql"].get("where")
            if predicate is not None:
                index.dialect_options["sqlite"]["where"] = predicate
        for constraint in list(clone.constraints):
            if isinstance(constraint, ExcludeConstraint):
                clone.constraints.remove(constraint)
    with create_engine("sqlite://").begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        metadata.create_all(conn)
        yield conn


@pytest.fixture(scope="session")
def live_mongo():
    """Check connectivity once, before opening SQL transactions or scheduling cleanup."""
    settings = Settings().require_mongodb()
    if settings.mongodb_database != "voice_ai_agent":
        pytest.fail("Unexpected integration database")
    with checked_mongo(settings) as db:
        yield db


@contextmanager
def checked_mongo(settings):
    with MongoClient(
        settings.mongodb_uri.get_secret_value(),
        connectTimeoutMS=5000,
        serverSelectionTimeoutMS=10000,
        timeoutMS=10000,
    ) as client:
        db = client[settings.mongodb_database]
        try:
            assert db.command("ping")["ok"] == 1
            assert db.command("connectionStatus")["authInfo"]["authenticatedUsers"]
        except PyMongoError as exc:
            message = str(exc).lower()
            detail = type(exc).__name__
            if "tlsv1_alert_internal_error" in message:
                detail += ", TLS peer internal error"
            elif "certificate_verify_failed" in message:
                detail += ", certificate verification failed"
            elif isinstance(getattr(exc, "code", None), int):
                detail += f", code {exc.code}"
            pytest.fail(f"MongoDB connection or authentication failed ({detail})", pytrace=False)
        yield db
