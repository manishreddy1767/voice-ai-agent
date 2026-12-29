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

## Live verification

Run the following in a fresh PowerShell session with the ignored `.env` configured.
Use a PostgreSQL account with access to `voice_ai_agent` and an Atlas database
user with read/write access to the same database name. For Atlas, leave the literal `<db_password>` marker in the `mongodb+srv` URI and put the raw database user password in `MONGODB_PASSWORD`. The app encodes it in memory. A complete URI with an already encoded password takes precedence.

```powershell
$env:RUN_DB_SMOKE = '1'
$env:INIT_VOICE_SCHEMA = '1'
.venv\Scripts\python.exe -m pytest tests/test_postgres_live.py tests/test_database_smoke.py -q
Remove-Item Env:INIT_VOICE_SCHEMA, Env:RUN_DB_SMOKE
```

Omit `INIT_VOICE_SCHEMA` to check an existing schema without creating objects.
PostgreSQL rolls back synthetic bookings. Sequences may advance. MongoDB tests
use a fresh UUID as the call ID and clean up only documents for that ID.
The collections are `call_transcripts`, `extracted_json`, and `agent_decision_logs`.
Use `DecisionRepository(db).human_escalations()` for newest-first escalation
logs, optionally passing a call ID to limit results.
