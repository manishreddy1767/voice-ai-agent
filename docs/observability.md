# M8 LangSmith observability

Set `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY` and `LANGSMITH_PROJECT`
in the ignored local `.env`. Set `LANGSMITH_ENDPOINT` to the workspace's
[regional API host](https://docs.langchain.com/langsmith/ip-allowlist)
when using a region other than the default US endpoint. Set
`LANGSMITH_WORKSPACE_ID` when the key requires an explicit workspace.
Keep the project name free of customer details.

Use the graph returned by `build_graph` as described in [the workflow guide](workflow.md).
Each invocation or resumption starts a `repair.workflow` trace. Filter by
`metadata.call_id` to find related runs. Generated UUID4 thread IDs are
preserved. Other labels use the SHA-256 digest returned by
`src.services.observability.correlation`.

The graph suppresses automatic argument capture and sends explicit spans for
each executed node and retry. Nested spans time Gemini requests, BM25
retrieval and decision execution. The SDK receives stage names, timing,
identifiers and fixed outcome labels. Errors use a fixed message. Customer
text, prompts, model output, credentials, SQL records and reviewer notes
stay out of these spans. Standalone calls outside the graph do not export
spans. A failed upload does not rerun a scheduling transaction.

## Synthetic trace export

The opt-in test runs the compiled graph using isolated seeded SQLite and
mongomock stores. It uploads real spans to LangSmith. Both paths use only
the keypad and make no Gemini requests. The test checks the remote span
names, inputs, outputs and call IDs before generating public links. Anyone
with a link can view its shared trace. Ordinary calls are never shared by
this exporter.

| Scenario | Verified live outcome on AWS US |
| --- | --- |
| Press 1 | The call and decision nodes run. The existing reservation is confirmed once. The root reports `confirmed`. |
| No answer | The decision routes the pending visit to human review. The handoff interrupts the graph. The root reports `review`, a handled failure. |

Both synthetic runs were retrieved from the project before sharing. Public
API reads without credentials returned HTTP 200 and matched each trace ID
and outcome. The web viewer returned CloudFront HTTP 403 to the automated
client, so browser rendering remains unverified. To read the public JSON for
an AWS US share, use the token from its viewer link in
`https://aws.api.smith.langchain.com/public/<token>/run`.
Gemini and BM25 spans were checked separately in the offline test suite.

Run the offline privacy tests with `python -m pytest tests/test_observability.py -q`.
To publish a fresh pair of synthetic runs from PowerShell, run the following
with available LangSmith tracing quota.

```powershell
$env:EXPORT_LANGSMITH_TRACES = '1'
try {
    .venv\Scripts\python.exe -m pytest tests/test_langsmith_live.py -q --tb=no
} finally {
    Remove-Item Env:EXPORT_LANGSMITH_TRACES
}
```

The exporter writes verified links, trace IDs, call IDs and outcomes to
`logs/langsmith-traces.json` outside version control. Each execution creates
new trace IDs. The opt-in test fails if ingestion, readback or sharing fails.
