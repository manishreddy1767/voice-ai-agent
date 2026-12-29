# Gemini service

Set `GOOGLE_API_KEY` and `GEMINI_MODEL` in the ignored local `.env`.
`GeminiService()` checks both settings and reuses a LangChain client.
Imports do not require credentials. Each generation method can incur charges.

```python
from pydantic import BaseModel
from src.services.gemini import GeminiService


class RepairRequest(BaseModel):
    appliance: str
    issue: str


def extract(service: GeminiService, prompt: str) -> RepairRequest:
    return service.generate_structured(prompt, RepairRequest)
```

Use `service.generate(prompt)` for plain text. Handle `GeminiError` for
provider and output failures. Missing configuration and invalid prompts
raise `ValueError`. Avoid logging credentials, prompts or raw provider errors.

`GEMINI_TIMEOUT_SECONDS` defaults to 30 per attempt (maximum 300).
`GEMINI_MAX_RETRIES` defaults to 2 additional attempts (range 0 to 3).
The SDK handles transient failures. Set retries to zero to allow one attempt.

Run `python -m pytest tests/test_gemini.py` for mocked tests. The live smoke
test is independent of database tests. Only after approval for a potentially
billable request, set `RUN_GEMINI_LIVE=1` in the process environment and run
`python -m pytest tests/test_gemini.py::test_gemini_live`. The smoke test
disables retries and sends a synthetic arithmetic question.
