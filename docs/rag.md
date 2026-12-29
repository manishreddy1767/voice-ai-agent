# M5 bilingual repair FAQ

This fictional service uses [bilingual FAQs](../data/faq.json) and a
[simulated INR price list](../data/prices.json). The simulated inspection fee
is ₹299 and the simulated standard service fee is ₹599. Neither covers repairs
or replacement parts. No repair estimates are available.

```python
from src.rag.pipeline import RAGPipeline
from src.services.gemini import GeminiService

rag = RAGPipeline(GeminiService())
result = rag.ask("जाँच का शुल्क कितना है?")
if result.human_escalation:
    print("Route to a human")
else:
    print(result.answer, result.source)
```

The caller handles escalation. A rejected question returns no answer or source.
References such as `prices.json#inspection` identify a file in `data/` and
the record's `id`. Rebuild the pipeline after editing either file.

BM25Plus ranks bilingual search terms with a minimum score of 0.25.
FAQ candidates must cover at least 70% of distinct non-stopword query terms.
Fee requests require full coverage and an exact service name or alias after
removing fee terms. Unrecognized wording, numbers, and proposed amounts can
therefore trigger review even for legitimate requests.

Gemini receives candidate text and a JSON-encoded question. It can select
only a retrieved source and language. The application copies the answer
or formats the simulated fee locally. Provider errors and invalid selections
also trigger review. See [Gemini configuration](gemini.md) for live use.

Run `python -m pytest tests/test_rag.py` for offline tests with real retrieval
and mocked model responses.
