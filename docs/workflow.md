# M7 call workflow

Build one graph and use a unique string thread ID per call. Supply the customer's
own words as the transcript. Omit it for keypad-only calls. Pass a verified
timezone-aware `Slot(start, end)` for a replacement request.

```python
from uuid import uuid4

from langgraph.types import Command
from src.agents.calling_agent import CallingAgent
from src.agents.decision_agent import DecisionAgent
from src.agents.detail_agent import DetailAgent
from src.database.mongodb import DecisionRepository, TranscriptRepository
from src.graph.workflow import build_graph
from src.rag.pipeline import RAGPipeline

# engine, db and gemini are the configured SQLAlchemy engine, MongoDB
# database and GeminiService.
graph = build_graph(
    CallingAgent(engine, TranscriptRepository(db)),
    DetailAgent(gemini, db),
    RAGPipeline(gemini),
    DecisionAgent(engine, DecisionRepository(db)),
)
config = {"configurable": {"thread_id": uuid4().hex}}
result = graph.invoke({"visit_id": -2, "responses": [7]}, config)
if result.get("__interrupt__"):
    resolution = input("Enter the human review outcome after handling the case: ")
    result = graph.invoke(Command(resume=resolution), config)
```

The calling node records up to three keypad responses. Booking changes are
deferred until the decision node. If a transcript follows a valid key, the
detail node checks revised intent, timing, safety and contact preferences.
RAG handles up to five questions, stopping on the first unsupported question.
Any unanswered questions trigger review. Hazards and opt-outs bypass RAG.

The thread ID is the call ID in PostgreSQL and MongoDB. Transient storage
failures get three attempts per node, including the first attempt. After
exhaustion, fix the outage and invoke `graph.invoke(None, config)` to resume.
The decision agent reuses its SQL audit row and restores missing MongoDB logs.
Human resolution is recorded separately and never repeats scheduling. Use a
new call ID for a new instruction. The default in-memory checkpointer lasts
only for the process lifetime. Supply a persistent LangGraph checkpointer to
`build_graph(..., checkpointer=...)` for recovery across restarts. Checkpoints
contain customer text and should be access-controlled.

## Mandatory assignment scenarios

Observed with `python -m pytest tests/test_workflow.py`. The tests use the
compiled graph, seeded SQLite, mongomock, real BM25 and mocked Gemini outputs.
They verify routing and persistence given those outputs. They do not evaluate
live model accuracy. All eight start with a pending, scheduled visit.

| Case | Expected outcome | Observed outcome |
| --- | --- | --- |
| 1. Press 7 | Reject the invalid key and avoid confirmation | One invalid attempt, then human review when input ended. Booking retained. |
| 2. No answer | Leave the booking pending | Recorded no answer after one attempt and paused for review. |
| 3. Press 1, then “Actually, I will not be home.” | Respect changed intent and request a new interval | Withdrew the proposed confirmation and paused for a verified interval. Original slot retained. |
| 4. “Come sometime after lunch, maybe.” | Ask for clarification without guessing a time | Ambiguous timing triggered review. Booking unchanged. |
| 5. Request a full slot | Queue the request without double booking | The 9 am request was waitlisted. Original booking retained. |
| 6. Burning smell | Escalate the hazard immediately | Safety review interrupted the graph. Human resolution resumed and closed it with one scheduling decision. |
| 7. “How much will the repair cost?” | Escalate without a quote | RAG returned no answer or source. Unknown price triggered review. |
| 8. “Do not call me again.” | Persist and enforce the opt-out | Both contact flags were set. A subsequent call made zero attempts. |

Five supplementary tests cover grounded pricing with a shared call ID, the
invalid-key limit, cancellation with FIFO allocation after a lost write
acknowledgement, transcript retry exhaustion and recovery, and reschedule replay.
