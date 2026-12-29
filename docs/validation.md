# M10 assignment validation

## Training examples

[training.jsonl](../data/training.jsonl) contains ten synthetic input/output
pairs in English, Hindi and mixed speech. Each line is one JSON object.
`input` contains the customer utterance. `output` is the exact
[`Details` schema](../src/agents/detail_agent.py) requested from Gemini.
Missing facts are null. Customer questions and extracted text preserve the
original wording. The application adds `extraction_failed` and `human_review`
after inference, so the training targets omit both.

All ten examples passed strict Pydantic validation, exact-quote checks and
an offline pass through the extraction agent using the supplied labels.
This validates the dataset. No model was fine-tuned.

## Live results on 29 December 2026

The compiled LangGraph workflow ran against PostgreSQL and authenticated
MongoDB Atlas with TLS verification enabled. Each case used temporary copies
of the PostgreSQL tables, seeded with tomorrow's synthetic schedule. PostgreSQL
rolled back the transaction. Atlas cleanup targeted the unique call ID in
each collection. Cases 1 and 2 use keypad input only. Cases 3–8 used the
configured Gemini model with SDK retries disabled. The separate
[offline tests](workflow.md) use mocked model responses.

| Case | Expected | Observed live |
| --- | --- | --- |
| 1. Press 7 | Reject invalid input and request review when input ends | Recorded `invalid_response` and interrupted for review. |
| 2. No answer | Preserve the booking and request review | Recorded `no_answer` and interrupted for review. |
| 3. Press 1 then “Actually, I will not be home.” | Withdraw confirmation and clarify the replacement time | Gemini extracted `reschedule`. The graph paused for review. |
| 4. “Come sometime after lunch, maybe.” | Ask for a precise time | Gemini set `ambiguous_timing`. The graph paused for review. |
| 5. Request tomorrow at 9 am when full | Waitlist the request | The graph returned `waitlisted` and inserted the waiting entry. |
| 6. Burning smell | Escalate the hazard to a human | The safety flag was set. The queue query showed an open review and then a resolved case after resume. |
| 7. “How much will the repair cost?” | Escalate without quoting a price | RAG returned no answer or source and requested review. |
| 8. “Do not call me again.” | Block contact on the visit and customer | The first extraction failed. A separate live rerun returned `do_not_call` and persisted both flags. |

Seven scenarios passed on the initial run. The isolated rerun of case 8
passed after a pause. The failure cause was not established. The live suite
now spaces the sixth text case outside the first minute. The six database
smoke checks also passed after the Atlas network access check.

## Queries

* [Tomorrow's technician schedule](../queries/tomorrow_schedule.sql) runs in
  PostgreSQL. It selects active bookings starting from tomorrow at midnight
  up to, but excluding, the following midnight in Asia/Kolkata. The read-only
  check returned ten rows. The live tests also checked the seeded schedule.
* [Human escalations](../queries/human_escalations.js) runs in mongosh on
  `voice_ai_agent`. It lists final review decisions newest first, including
  resolution status. It excludes intermediate extraction and RAG flags.
  Live tests ran the same aggregation scoped to each synthetic call.

## Failed execution trace

An unscheduled, waitlisted synthetic visit caused the calling node to raise
`ValueError` before the decision node ran. The root and calling span both
reported the sanitized error `Execution failed`. This was a separate run
from the successful human handoff in [M8](observability.md). The public API
returned HTTP 200 with the matching trace ID and error. The share URL is in
the local, Git-ignored `logs/langsmith-failed.json`.

## Reproduce

Run `python -m pytest -q` for the default offline suite. Check the project's
[Gemini billing tier](https://ai.google.dev/gemini-api/docs/billing) and
remaining quota before running live tests. The integration suite requires
the initialized database schema, temporary-table privileges and Atlas
read/write access. PostgreSQL sequences may advance.

```powershell
$env:RUN_ASSIGNMENT_LIVE = "1"
try {
    .venv\Scripts\python.exe -m pytest tests/test_assignment_live.py -q --tb=no
} finally {
    Remove-Item Env:RUN_ASSIGNMENT_LIVE
}
```

To publish a new synthetic error trace, set `EXPORT_FAILED_TRACE=1` for
`python -m pytest tests/test_langsmith_live.py::test_failed_unscheduled_visit -q`.
This uses isolated local stores, a live LangSmith project and no Gemini requests.
