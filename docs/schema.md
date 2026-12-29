# PostgreSQL schema

The six mapped classes live in `src.models.schema`. Importing the models or
initializer does not connect to PostgreSQL.

## Initialize a fresh database

Provision an empty `voice_ai_agent` database first. Its owner must be able to
install the `btree_gist` extension, or an administrator must install it first.
Pass a SQLAlchemy engine targeting that fresh database to
`src.database.schema.initialize_schema(engine)`. The function creates the
extension and missing objects in one transaction. It does not create the
database or migrate existing tables.

## Scheduling rules

- A visit is a customer request. Only a final schedule row reserves time.
- One waiting entry per visit can have status `waiting`. A visit can have at
  most one non-cancelled booking.
- Each interval includes its start and excludes its end. A 10:00 to 11:00
  booking allows the next visit to start at 11:00. PostgreSQL rejects
  zero-length, reversed, and overlapping intervals for the same technician.
- Cancel the schedule row to release the slot. Changing visit status alone
  does not change a booking. Completed bookings retain their historical slot.
- Both customer and visit contact preferences must be checked before calling.
  The schema stores these flags independently of call history.

Run `python -m pytest tests/test_schema.py` for offline DDL and initializer
checks. These tests do not apply DDL to a server.
