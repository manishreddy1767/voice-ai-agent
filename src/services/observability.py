"""Explicit LangSmith spans. Never serialize graph state, model arguments or exceptions."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import wraps
from hashlib import sha256
from uuid import UUID, uuid4

from langgraph.errors import GraphInterrupt
from langsmith import Client, tracing_context

from src.config import Settings


@dataclass(frozen=True)
class Span:
    id: UUID
    order: str
    trace_id: UUID
    call_id: str
    client: Client
    project: str


_current: ContextVar[Span | None] = ContextVar("voice_span", default=None)


def correlation(value: str) -> str:
    """Preserve generated UUIDs. Pseudonymize arbitrary caller-supplied thread labels."""
    try:
        if UUID(value).version == 4 and len(value) in (32, 36):
            return value
    except ValueError:
        pass
    return sha256(value.encode()).hexdigest()


def client_for(settings: Settings) -> Client | None:
    if not settings.langsmith_tracing:
        return None
    settings.require_langsmith()
    return Client(api_key=settings.langsmith_api_key.get_secret_value(),
                  api_url=settings.langsmith_endpoint, workspace_id=settings.langsmith_workspace_id,
                  omit_traced_runtime_info=True, hide_inputs=True)


@contextmanager
def span(name, kind="chain", *, root=None):
    parent = _current.get()
    if root is None and parent is None:
        yield {}
        return
    start = datetime.now(UTC)
    run_id = root[3] if root is not None else uuid4()
    order = start.strftime("%Y%m%dT%H%M%S%fZ") + str(run_id)
    if root is not None:
        client, project, call_id, _ = root
        current = Span(run_id, order, run_id, correlation(call_id), client, project)
        parent = None
    else:
        current = Span(run_id, f"{parent.order}.{order}", parent.trace_id, parent.call_id,
                       parent.client, parent.project)
    token = _current.set(current)
    result = {}
    error = None
    try:
        yield result
    except GraphInterrupt:
        result["outcome"] = "handoff"
        raise
    except BaseException:
        error = "Execution failed"
        raise
    finally:
        _current.reset(token)
        try:
            current.client.create_run(
                name=name, run_type=kind, id=current.id, trace_id=current.trace_id,
                parent_run_id=parent.id if parent else None, dotted_order=current.order,
                project_name=current.project, start_time=start, end_time=datetime.now(UTC),
                inputs={}, outputs=result, error=error,
                extra={"metadata": {"call_id": current.call_id}},
            )
        except Exception:
            # Observability must never retry a booking or replace its exception.
            pass


def traced(name, kind="chain"):
    def decorate(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            with tracing_context(enabled=False), span(name, kind):
                return fn(*args, **kwargs)
        return wrapped
    return decorate


class ObservedGraph:
    """Guard the graph boundary before LangChain can attach a raw automatic tracer."""

    def __init__(self, graph, settings: Settings):
        self.graph = graph
        self.client = client_for(settings)
        self.project = settings.langsmith_project

    def __getattr__(self, key):
        return getattr(self.graph, key)

    @contextmanager
    def _trace(self, config):
        with tracing_context(enabled=False):
            if self.client is None:
                yield {}
                return
            config = config or {}
            call_id = str(config.get("configurable", {}).get("thread_id", ""))
            # Generate IDs internally rather than forwarding arbitrary config values.
            run_id = config.get("run_id")
            if not isinstance(run_id, UUID):
                run_id = uuid4()
            root = (self.client, self.project, call_id, run_id)
            with span("repair.workflow", root=root) as result:
                yield result

    @staticmethod
    def _outcome(state, result):
        if isinstance(state, dict):
            decision = state.get("decision")
            action = decision.get("decision") if isinstance(decision, dict) else None
            if action in ("confirmed", "cancelled", "rescheduled", "waitlisted", "review", "do_not_call"):
                result["outcome"] = action

    def invoke(self, input, config=None, **kwargs):
        with self._trace(config) as result:
            state = self.graph.invoke(input, config, **kwargs)
            self._outcome(state, result)
            return state

    async def ainvoke(self, input, config=None, **kwargs):
        with self._trace(config) as result:
            state = await self.graph.ainvoke(input, config, **kwargs)
            self._outcome(state, result)
            return state

    def stream(self, input, config=None, **kwargs):
        with self._trace(config):
            yield from self.graph.stream(input, config, **kwargs)

    async def astream(self, input, config=None, **kwargs):
        with self._trace(config):
            async for event in self.graph.astream(input, config, **kwargs):
                yield event
