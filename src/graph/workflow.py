"""One checkpoint thread per simulated call. Only the decision node schedules."""

from typing import NotRequired, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy, interrupt
from pydantic import TypeAdapter
from pymongo.errors import AutoReconnect
from sqlalchemy.exc import OperationalError

from src.agents.calling_agent import CallingAgent, TranscriptPending
from src.agents.decision_agent import DecisionAgent, Slot
from src.agents.detail_agent import DetailAgent, DetailResult
from src.config import Settings
from src.models.schema import CallStatus
from src.rag.pipeline import Answer, RAGPipeline
from src.services.observability import ObservedGraph, traced


class CallInput(TypedDict):
    visit_id: int
    responses: list[int | str | None]
    transcript: NotRequired[str]
    slot: NotRequired[Slot]


class AnswerState(TypedDict):
    answer: str | None
    source: str | None
    human_escalation: bool


class DecisionState(TypedDict):
    visit_id: int
    decision: str
    reason: str
    human_escalation: bool
    allocated_visit_ids: list[int]


class WorkflowState(CallInput, total=False):
    call_id: str
    status: str
    attempts: int
    details: dict[str, str | bool | list[str] | None]
    answers: list[AnswerState]
    decision: DecisionState
    resolution: str


RETRY = RetryPolicy(max_attempts=3, initial_interval=0.1, jitter=False,
                    retry_on=(TranscriptPending, AutoReconnect, OperationalError))


def build_graph(calling: CallingAgent, detail: DetailAgent, rag: RAGPipeline,
                decision: DecisionAgent, *, checkpointer: BaseCheckpointSaver | None = None,
                settings: Settings | None = None):
    graph = StateGraph(WorkflowState, input_schema=CallInput)

    def call(state: WorkflowState, config: RunnableConfig):
        call_id = config["configurable"]["thread_id"]
        result = calling.call(state["visit_id"], state["responses"], call_id=call_id,
                              defer_booking=True)
        return dict(call_id=result.call_id, status=result.status.value, attempts=result.attempts,
                    details={}, answers=[])

    def after_call(state: WorkflowState):
        if state["status"] in (CallStatus.DO_NOT_CALL, CallStatus.INVALID_RESPONSE, CallStatus.NO_ANSWER):
            return "decision"
        return "detail" if "transcript" in state else "decision"

    def extract(state: WorkflowState):
        result = detail.extract(state["call_id"], state["transcript"])
        return {"details": result.model_dump(exclude_computed_fields=True)}

    def after_detail(state: WorkflowState):
        data = DetailResult.model_validate(state["details"])
        if data.urgent or data.safety_hazard or data.do_not_call:
            return "decision"
        return "rag" if data.customer_questions else "decision"

    def retrieve(state: WorkflowState):
        questions = DetailResult.model_validate(state["details"]).customer_questions
        answers = []
        for index, question in enumerate(questions[:5]):
            answer = rag.ask(question)
            record = decision.decisions.save_once(
                f"rag-{index}", state["call_id"], agent="rag",
                decision="review" if answer.human_escalation else "answer",
                question=question, payload=answer.model_dump(), human_escalation=answer.human_escalation,
            )
            answers.append(record["payload"])
            if answers[-1]["human_escalation"]:
                break
        return {"answers": answers}

    def decide(state: WorkflowState):
        details = DetailResult.model_validate(state["details"]) if state["details"] else None
        result = decision.decide(
            state["call_id"], state["visit_id"], CallStatus(state["status"]), details=details,
            answers=tuple(Answer.model_validate(a) for a in state["answers"]),
            slot=TypeAdapter(Slot).validate_python(state["slot"]) if state.get("slot") else None,
        )
        return {"decision": result.model_dump()}

    def handoff(state: WorkflowState):
        resolution = interrupt({
            "call_id": state["call_id"], "visit_id": state["visit_id"],
            "reason": state["decision"]["reason"], "answers": state["answers"],
        })
        if not isinstance(resolution, str) or not resolution.strip():
            raise ValueError("Human review requires a non-empty resolution")
        return {"resolution": resolution.strip()}

    def close_review(state: WorkflowState):
        saved = decision.decisions.save_once(
            "review", state["call_id"], agent="human", decision="resolved",
            resolution=state["resolution"], human_escalation=False,
        )
        return {"resolution": saved["resolution"]}

    for name, node in (("call", call), ("detail", extract), ("rag", retrieve),
                       ("decision", decide), ("close_review", close_review)):
        graph.add_node(name, traced(f"node.{name}")(node), retry_policy=RETRY)
    graph.add_node("handoff", traced("node.handoff")(handoff))
    graph.add_edge(START, "call")
    graph.add_conditional_edges("call", after_call, ["detail", "decision"])
    graph.add_conditional_edges("detail", after_detail, ["rag", "decision"])
    graph.add_edge("rag", "decision")
    graph.add_conditional_edges("decision", lambda s: "handoff" if s["decision"]["human_escalation"]
                                else END, ["handoff", END])
    graph.add_edge("handoff", "close_review")
    graph.add_edge("close_review", END)
    compiled = graph.compile(checkpointer=checkpointer if checkpointer is not None else InMemorySaver())
    return ObservedGraph(compiled, settings or Settings())
