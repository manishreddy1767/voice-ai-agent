import pytest
from sqlalchemy import MetaData, create_engine
from sqlalchemy.dialects.postgresql import ExcludeConstraint

from src.models.schema import Base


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
