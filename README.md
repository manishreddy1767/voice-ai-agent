# voice-ai-agent
An intelligent multi-agent system for automated customer call simulation, multilingual information extraction, technician scheduling, and human escalation using LangGraph, LangChain, and RAG.

## Relay dashboard

From the project root, with the dependencies installed, run

```powershell
.venv\Scripts\python.exe -m streamlit run streamlit_app.py --server.address=127.0.0.1
```

Open the local URL printed by Streamlit. Change the appearance in Settings.
This local operator console has no login. Keep it on localhost.

* **Live** reads [PostgreSQL and MongoDB](docs/schema.md) using the ignored
  local `.env`. Refresh data to reread bookings, availability and open reviews.
  A submitted live call can change bookings, waiting entries and contact preferences.
  Live resolution notes are saved in MongoDB. No phone calls are placed.
* **Practice** creates separate session-only SQLite and mongomock stores using
  tomorrow's seed schedule. Reset practice data to repeat the eight
  [assignment scenarios](docs/workflow.md). Practice disables LangSmith.
  Both modes use [Gemini](docs/gemini.md) for free-text responses, which may
  incur charges. Use synthetic inputs. Keypad-only calls work without a model.
* **Call simulator** accepts up to three keypad responses. The selected
  customer's preferred language controls the IVR. Switch the response preset
  between Hindi and English, or enter mixed speech. For a known fee, try
  “Inspection fee?” in Custom call. The execution panel shows the actual
  stages, extracted fields, decision reason and any [RAG sources](docs/rag.md).
* **Dispatch** lists active reservations and FIFO waiting windows in IST.
  **Human review** resumes a paused graph after you record a resolution.
  If the original session has ended, it restores the handoff from the saved
  review without replaying any scheduling steps.

Run `python -m pytest tests/test_dashboard.py -q` for offline UI checks.

See [assignment validation](docs/validation.md) for the bilingual training
examples, database queries, live results and failed execution trace.
