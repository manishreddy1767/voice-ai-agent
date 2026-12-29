# Relay · Bilingual repair visit coordinator

Relay simulates appliance repair calls in Hindi, English and mixed speech. An operator
can confirm or cancel a visit, request a different time, look up a simulated fee
and resolve a human handoff. The Streamlit dashboard runs the same LangGraph
workflow as the end-to-end tests. It does not dial a phone.

[Integration design · one page](docs/integration-design.pdf) ·
[Scenario results](docs/validation.md) · [Workflow API](docs/workflow.md) ·
[Database guide](docs/schema.md)

## Try a call locally

Use Python 3.12. From the repository root in PowerShell, run the following commands.
Keep an existing `.env` if you have one.

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
.venv\Scripts\python.exe -m streamlit run streamlit_app.py --server.address=127.0.0.1
```

1. Open the local URL printed by Streamlit. Select **Practice** for an isolated
   SQLite and mongomock schedule. No external database is needed. The app
   starts in Live mode, so missing connections can show warnings initially.
2. In **Call simulator**, select a pending visit, leave the response empty and
   submit key `1`. Inspect the executed stages, decision reason and call ID.
   For a review, submit `7` as the only key, then open **Human review**,
   record a resolution and choose **Save and resume**.
3. For speech, configure Gemini and restart. Try the Hindi or English presets
   or enter a mixed-language response. The customer record sets the IVR language.
   Try “Inspection fee?” for a sourced answer or “How much will the repair cost?”
   for an unsupported estimate. Practice also sends free text to Gemini.
4. **Overview** reads current workload and review counts. **Dispatch** lists
   reservations and waiting windows. Refresh after changes, reset practice
   data to repeat scenarios, or switch appearance in Streamlit settings.

## Architecture

```mermaid
flowchart TD
    UI[Streamlit or Python caller] --> C[Calling agent]
    C -->|Valid key and speech| D[Detail agent]
    C -->|Keypad only, blocked or unanswered| A[Decision agent]
    D -->|Customer questions| R[BM25 retrieval and Gemini selection]
    D -->|No question, hazard or opt-out| A
    R --> A
    A -->|Action or waitlist| F[Finish]
    A -->|Unclear, urgent or unsupported| H[Pause for human review]
    H -->|Resume with resolution| F
    A -.-> PG[(PostgreSQL)]
    C -.-> M[(MongoDB)]
    D -.-> M
    R -.-> M
    A -.-> M
```

The [graph](src/graph/workflow.py) uses the thread ID as the call ID.
The calling node accepts up to three keypad attempts. Booking changes wait
until the decision node has checked revised intent, safety and contact preferences.
[Gemini](docs/gemini.md) returns strict Pydantic fields. The detail agent
discards text it cannot find in the response. [RAG](docs/rag.md) ranks bilingual
entries and accepts only a retrieved source ID. The application renders
the approved text or simulated amount. It never asks the model to calculate repairs.

| Store | Responsibility | Why |
| --- | --- | --- |
| PostgreSQL | Customers, technicians, visits, waiting list, call responses and final schedule | Row locks, transactions, partial uniqueness and a GiST exclusion constraint protect capacity. Only `final_schedule` reserves time. |
| MongoDB | Transcripts, structured extractions and agent decision logs | Each stage can store a different document shape. A call ID links evidence and human resolutions without changing the scheduling schema. |

A busy replacement leaves the old reservation intact. A cancellation frees
time for the oldest eligible waiting visit whose window fits. SQL commits
the decision before the MongoDB mirror. Replay with the same call ID after a
write failure to avoid scheduling twice. A new instruction needs a new ID.

## Connect live services

Use [the environment template](.env.example). Keep secrets in the ignored
`.env` and restart after editing it. Explicit connection URLs take precedence.

| Settings | Purpose |
| --- | --- |
| `DB_MODE`, `POSTGRES_DB`, `MONGODB_DATABASE` | Choose `native` or `docker`. Keep both database names at `voice_ai_agent` for initialization and live tests. |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `MONGODB_USER`, `MONGODB_PASSWORD` | Native accounts on localhost ports 5432 and 27017. Provision the accounts and database first. |
| `DATABASE_URL`, `MONGODB_URI` | Optional PostgreSQL and MongoDB URLs. For Atlas, keep `<db_password>` in the SRV template and put the raw password in `MONGODB_PASSWORD`. Allow the client IP and keep TLS verification enabled. |
| `DOCKER_POSTGRES_USER`, `DOCKER_POSTGRES_PASSWORD`, `DOCKER_POSTGRES_PORT` | Compose PostgreSQL on host port 5433 by default. |
| `MONGO_INITDB_ROOT_USERNAME`, `MONGO_INITDB_ROOT_PASSWORD`, `DOCKER_MONGODB_PORT` | Local Compose MongoDB on host port 27018 by default. Use separate passwords. |
| `GOOGLE_API_KEY`, `GEMINI_MODEL` | Required for real speech extraction and answer selection. The validated model was `gemini-3.5-flash-lite`. |
| `GEMINI_TIMEOUT_SECONDS`, `GEMINI_MAX_RETRIES` | Defaults are 30 seconds per attempt and two retries. Live assignment tests disable SDK retries. |
| `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT` | Optional tracing, off by default. Practice disables tracing. |
| `LANGSMITH_ENDPOINT`, `LANGSMITH_WORKSPACE_ID` | Match the LangSmith region and workspace. See [observability](docs/observability.md). |
| `APP_TIMEZONE` | Defaults to `Asia/Kolkata`. Scheduling and reporting currently use IST explicitly. |

For local Compose, set `DB_MODE=docker`, configure both Docker passwords,
leave explicit URLs blank and run `docker compose up -d --wait`.
For native or hosted services skip Compose. The PostgreSQL database owner
must be able to install `btree_gist`, or an administrator must install it first.

Initialize a fresh simulation database and seed tomorrow's visits. This writes
to the configured database. The seed reserves negative IDs for synthetic data.

```powershell
@'
from sqlalchemy import create_engine, make_url
from src.config import Settings
from src.database.schema import initialize_schema

url = make_url(Settings().require_postgres().database_url.get_secret_value())
engine = create_engine(url.set(drivername="postgresql+psycopg"), hide_parameters=True)
initialize_schema(engine)
engine.dispose()
'@ | .venv\Scripts\python.exe -
.venv\Scripts\python.exe -m src.database.seed
```

Launch Streamlit as above and use **Live**. Submitting a live call can update
bookings, contact preferences and the waiting list. MongoDB must be available
for call recording and review.

## Required queries

[Tomorrow's technician schedule](queries/tomorrow_schedule.sql) uses a half-open
IST day so midnight at the start of the following day is excluded.

```sql
-- Visits starting tomorrow in India, independent of the database session timezone.
WITH day AS (
    SELECT (CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Kolkata')::date + 1 AS tomorrow
)
SELECT t.id AS technician_id, t.name AS technician, v.id AS visit_id,
       v.appliance, v.issue, v.status AS visit_status,
       s.starts_at AT TIME ZONE 'Asia/Kolkata' AS start_ist,
       s.ends_at AT TIME ZONE 'Asia/Kolkata' AS end_ist
FROM final_schedule AS s
JOIN technicians AS t ON t.id = s.technician_id
JOIN visits AS v ON v.id = s.visit_id
CROSS JOIN day
WHERE s.status IN ('scheduled', 'in_progress')
  AND v.status NOT IN ('cancelled', 'completed')
  AND s.starts_at >= (day.tomorrow::timestamp AT TIME ZONE 'Asia/Kolkata')
  AND s.starts_at < ((day.tomorrow + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')
ORDER BY t.name, t.id, s.starts_at, v.id;
```

[Human escalation cases](queries/human_escalations.js) reports final review
decisions and whether a human resolution exists. Select `voice_ai_agent` in mongosh.

```javascript
// Run in mongosh with the voice_ai_agent database selected.
// Report final escalations once per call, including their current resolution status.
db.agent_decision_logs.aggregate([
  { "$match": { "agent": "decision_agent", "human_escalation": true } },
  { "$lookup": {
      "from": "agent_decision_logs",
      "localField": "call_id",
      "foreignField": "call_id",
      "as": "history"
  } },
  { "$project": {
      "_id": 0, "call_id": 1, "visit_id": 1, "reason": 1, "created_at": 1,
      "resolved": { "$in": ["resolved", "$history.decision"] }
  } },
  { "$sort": { "created_at": -1, "call_id": 1 } }
])
```

## Training examples

Two of the ten [JSONL pairs](data/training.jsonl) are shown below. Each output
matches [`Details`](src/agents/detail_agent.py). The application computes
review and extraction failure flags separately. No model was fine-tuned.

```jsonl
{"input":"The fridge is leaking. Near City Park, Tuesday 2–4 pm.","output":{"appliance_problem":"fridge is leaking","landmark":"Near City Park","preferred_time_slot":"Tuesday 2–4 pm","changed_intent":null,"ambiguous_timing":false,"safety_hazard":false,"urgent":false,"do_not_call":false,"customer_questions":[],"unclear":false}}
{"input":"वॉशिंग मशीन नहीं चल रही है। शिव मंदिर के सामने, शुक्रवार सुबह 10 बजे।","output":{"appliance_problem":"वॉशिंग मशीन नहीं चल रही है","landmark":"शिव मंदिर के सामने","preferred_time_slot":"शुक्रवार सुबह 10 बजे","changed_intent":null,"ambiguous_timing":false,"safety_hazard":false,"urgent":false,"do_not_call":false,"customer_questions":[],"unclear":false}}
```

## Validation and traces

```powershell
.venv\Scripts\python.exe -m pytest -q
```

The final offline run passed **160 tests** and skipped **15 opt-in tests**.
The [live validation report](docs/validation.md)
covers all eight required cases with expected and observed behavior. Seven passed
on the first live run. The opt-out case passed separately after an extraction
failure. A separate forced-outage test on PostgreSQL and Atlas verified that
the opt-out persisted and the next call made zero attempts. All ten training
pairs validated. The authenticated database checks passed with TLS verification enabled.

These public LangSmith links open sanitized JSON for synthetic executions.
The records were checked without credentials. A handled review ends normally
after the graph pauses. The failed execution has an error on the root span.

| Trace | Observed outcome |
| --- | --- |
| [Confirmation](https://aws.api.smith.langchain.com/public/d25b3d8b-38c8-4dff-be2c-84a7767880eb/run) | Pressing 1 confirmed an existing booking. |
| [Handled no-answer](https://aws.api.smith.langchain.com/public/571c037a-35e3-4c46-9fa7-f103992e81fa/run) | No answer paused the workflow for a human. |
| [Failed execution](https://aws.api.smith.langchain.com/public/093d040d-87e3-4e78-bb59-00f9b8451a8f/run) | The calling node rejected an unscheduled visit before any decision was written. |

## Limitations

- The local dashboard has no authentication. Bind it to localhost and use
  synthetic data. Transcripts, review notes and checkpoints may contain sensitive text.
- No external booking API or telephony service is connected. The
  [one-page design](docs/integration-design.pdf) proposes that integration.
- Gemini requests consume quota and may incur charges. A narrow standalone
  opt-out check protects common phrases during extraction failures. Other
  wording still relies on the model and human review.
- Rescheduling needs a verified, timezone-aware interval. The UI uses 90-minute
  windows. All fees are simulated. Repair and replacement estimates go to review.
- The default graph checkpointer is in memory. The dashboard can reconstruct
  committed handoffs from MongoDB. Other interrupted work needs a persistent
  checkpointer to survive a restart.
