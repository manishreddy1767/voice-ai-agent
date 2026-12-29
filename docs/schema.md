# PostgreSQL schema

The six mapped classes live in `src.models.schema`. Importing the models or
initializer does not connect to PostgreSQL.

## Initialize a fresh database

Provision an empty `voice_ai_agent` database first. Its owner must be able to
install the `btree_gist` extension, or an administrator must install it first.
Pass a SQLAlchemy engine targeting that fresh database to
`src.database.schema.initialize_schema(engine)`. The function creates the
extension and missing objects, then adds the IVR call ID column and invalid response enum value if missing. It does not create the database.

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

## Seed the repair simulation

After initialization, run `python -m src.database.seed` from the repository root.
It targets only `voice_ai_agent` and adds three nullable columns for existing
installations. Run it as the table owner. The write is transactional.

The script reserves negative IDs for synthetic records and uses non-dialable
SIM identifiers. Leave these identifiers unchanged. The 14 pending visit
requests include 10 scheduled visits awaiting confirmation and four on the
waiting list. Each customer is available from `requested_at` through
`available_until`. Bookings last 90 minutes within two-hour windows.

Rerunning on the same Kolkata date leaves the generated rows unchanged.
Running on a later day moves the simulation windows to the next local day.
The script aborts on conflicting identifiers or attempts to move processed
visits or bookings. It does not clear call history or delete existing rows.

## Simulated repair calls

Use `CallingAgent(engine, TranscriptRepository(mongo_db)).call(visit_id, ["9", "1"])`
with a SQLAlchemy engine and a PyMongo database. This example retries once
and confirms the pending visit. The agent never dials a phone number.
Keys 2 and 3 cancel or request a reschedule. Cancellation releases the slot.
Rescheduling leaves the existing slot reserved until a replacement is arranged.
Silence (None, blank, or exhausted input) ends the call immediately.
After three invalid keys the visit stays pending.

Each keypad attempt gets a PostgreSQL row with the same call ID. A blocked call
gets one do-not-call audit row, no prompts and no MongoDB transcript.
The agent commits the visit and response rows before saving one transcript.
If MongoDB fails, catch `TranscriptPending` and pass its `call_id` to
`agent.sync_transcript(call_id)` to retry without another call.

## Scheduling decisions

Create `DecisionAgent(engine, DecisionRepository(mongo_db))` from
`src.agents.decision_agent`. Call `decide(call_id, visit_id, status, details=details,
answers=answers, slot=slot)` once per finalized call. Pass the IVR CallStatus,
optional DetailResult, one RAG Answer per question, and a verified timezone-aware
Slot(start, end) when requesting a new time. A new customer instruction needs
a new call ID. The agent never interprets free text as a calendar interval.

Unavailable replacements keep the existing booking and queue the new window.
Released slots go to the oldest eligible waiting entry by creation time then ID.
The entire interval must fit. Allocations return to pending for confirmation.
Review and opt-out decisions withdraw waiting entries from automatic allocation.
Neither action cancels an existing reservation.

PostgreSQL serializes decisions with the seeder's transaction advisory lock.
The schedule, waitlist and one-line reason commit together. The CallResponse
notes use a decision: prefix to keep the shared call ID separate from keypad transcript content.
The MongoDB log uses the original call ID. If the MongoDB write fails, retry
with the same call ID to mirror the committed result without rescheduling.
