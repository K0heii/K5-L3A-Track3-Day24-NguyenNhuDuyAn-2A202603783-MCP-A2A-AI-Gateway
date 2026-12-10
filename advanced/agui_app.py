"""AG-UI backend: runs the real solve_case and streams its progress as SSE (bonus 2).

    python advanced/agui_app.py               # http://127.0.0.1:8200/  (needs `day24 mock-server`)

- every attempt sent to the MCP server -> TOOL_CALL_START / ARGS / END / RESULT (a retried call
  shows up as a failed attempt followed by a new one)
- task_assigned / handoff -> STEP_STARTED / STEP_FINISHED
- every trace event -> STATE_DELTA add /timeline/-; final output -> STATE_DELTA replace /output
- follow-up questions in the same threadId are answered only from that output (rules, no LLM)
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

from ag_ui.core import (
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from ag_ui.encoder import EventEncoder

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from student_agent.cases import load_case_set  # noqa: E402
from student_agent.config import Settings  # noqa: E402
from student_agent.contracts import Contracts  # noqa: E402
from student_agent.fallback import emit_fallback_trace, insufficient_evidence_output  # noqa: E402
from student_agent.mcp_gateway import connect_gateway  # noqa: E402
from student_agent.resilience import GatewayError, ResilientGateway  # noqa: E402
from student_agent.trace import TraceWriter  # noqa: E402
from student_agent.workflow import solve_case  # noqa: E402

CASE_TOKEN = re.compile(r"\b[A-Z0-9][A-Z0-9_-]{2,63}\b")
_END = object()


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class ObservingSource:
    """Wraps the raw MCP source (inside ResilientGateway): one AG-UI tool call per attempt.

    Only a summary (evidence_ref, domain, found) goes to the browser, never the record itself.
    """

    def __init__(self, inner: Any, queue: asyncio.Queue) -> None:
        self._inner = inner
        self._queue = queue

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        call_id = _id("tc")
        put = self._queue.put_nowait
        put(ToolCallStartEvent(toolCallId=call_id, toolCallName=tool_name))
        put(ToolCallArgsEvent(toolCallId=call_id,
                              delta=json.dumps({"case_id": case_id, **arguments})))
        put(ToolCallEndEvent(toolCallId=call_id))
        try:
            evidence = await self._inner.call(tool_name, case_id=case_id, **arguments)
        except Exception as exc:
            put(ToolCallResultEvent(messageId=_id("msg"), toolCallId=call_id,
                                    content=json.dumps({"error": str(exc)[:160]})))
            raise
        data = evidence.get("data") or {}
        put(ToolCallResultEvent(messageId=_id("msg"), toolCallId=call_id, content=json.dumps({
            "evidence_ref": evidence.get("evidence_ref"), "domain": evidence.get("domain"),
            "found": data.get("found", True) if isinstance(data, dict) else True})))
        return evidence


class ObservingTrace(TraceWriter):
    """Writes the demo trace (separate file) and mirrors it as STEP_* and STATE_DELTA events."""

    def __init__(self, path: Path, contracts: Contracts, queue: asyncio.Queue) -> None:
        super().__init__(path, contracts)
        self._queue = queue
        self.open_steps: list[str] = []

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = super().emit(**kwargs)
        kind, put = event["event_type"], self._queue.put_nowait
        if kind == "task_assigned":
            self.open_steps.append(event["target"])
            put(StepStartedEvent(stepName=event["target"]))
        elif kind in ("handoff", "verification_completed") and event["actor"] in self.open_steps:
            self.open_steps.remove(event["actor"])
            put(StepFinishedEvent(stepName=event["actor"]))
        summary = {k: event.get(k) for k in
                   ("event_type", "actor", "target", "decision_code", "tool_name")}
        put(StateDeltaEvent(delta=[{"op": "add", "path": "/timeline/-", "value": summary}]))
        return event

    def close_steps(self) -> None:
        while self.open_steps:
            self._queue.put_nowait(StepFinishedEvent(stepName=self.open_steps.pop()))


def answer(output: dict[str, Any] | None, question: str) -> str:
    """Rule-based answer from an existing output only; never invents data."""
    if output is None:
        return "Chưa có kết quả điều tra trong cuộc trò chuyện này. Hãy gõ một case_id, ví dụ L3A_MOCK_021."
    q = question.lower()
    a, fin = output["assessment"], output["financial_resolution"]
    if any(w in q for w in ("hoàn", "refund", "bao nhiêu", "tiền", "money")):
        lines = "; ".join(f"{x['reason_code']} {x['amount_brl']} BRL ({x['entity_id']})"
                          for x in fin["refund_lines"]) or "không có dòng hoàn"
        return f"Hoàn {fin['recommended_refund_brl']} BRL: {lines}."
    if any(w in q for w in ("trách nhiệm", "responsible", "ai ", "lỗi của ai", "who")):
        parties = ", ".join(p["party_type"] + (f" {p['party_id']}" if p["party_id"] else "")
                            for p in output["root_cause_analysis"]["responsible_parties"])
        return f"Bên chịu trách nhiệm: {parties or 'không có (không có lỗi cần xử lý)'}."
    if any(w in q for w in ("bằng chứng", "evidence", "ref", "chứng cứ")):
        return "Evidence đã trích: " + ", ".join(output["evidence_refs"]) + "."
    if any(w in q for w in ("xung đột", "conflict")):
        c = output["data_conflicts"]
        return (f"Có {len(c)} xung đột, chọn nguồn {c[0]['selected_source']}." if c
                else "Không có xung đột nguồn dữ liệu.")
    return (f"{output['case_id']}: {a['primary_issue']}, {a['case_status']}, confidence "
            f"{a['confidence']}, hoàn {fin['recommended_refund_brl']} BRL.")


def _text(message: str) -> list[Any]:
    mid = _id("msg")
    return [TextMessageStartEvent(messageId=mid, role="assistant"),
            TextMessageContentEvent(messageId=mid, delta=message),
            TextMessageEndEvent(messageId=mid)]


SourceFactory = Callable[[], AbstractAsyncContextManager[Any]]


class Agent:
    def __init__(self, *, cases: dict[str, dict] | None = None,
                 source_factory: SourceFactory | None = None, solver=solve_case,
                 trace_path: Path = ROOT / "traces" / "agui-trace.jsonl") -> None:
        self._cases = cases
        self._source_factory = source_factory or self._mcp_source
        self._solver = solver
        self._trace_path = trace_path
        self._contracts = Contracts(ROOT / "contracts" / "schemas")
        self.outputs: dict[str, dict[str, Any]] = {}  # threadId -> last output

    @property
    def cases(self) -> dict[str, dict]:
        if self._cases is None:
            self._cases = load_case_set(ROOT).cases
        return self._cases

    def _mcp_source(self) -> AbstractAsyncContextManager[Any]:
        settings = Settings.load(ROOT)
        return connect_gateway(settings.mcp_endpoint, settings.team_api_key, self._contracts)

    async def run(self, run_input: RunAgentInput) -> AsyncIterator[Any]:
        thread, run_id = run_input.thread_id, run_input.run_id
        yield RunStartedEvent(threadId=thread, runId=run_id)
        users = [m for m in run_input.messages if m.role == "user"]
        text = str(users[-1].content) if users else ""
        case_id = next((t for t in CASE_TOKEN.findall(text) if t in self.cases), None)
        if case_id is None:
            for event in _text(answer(self.outputs.get(thread), text)):
                yield event
            yield RunFinishedEvent(threadId=thread, runId=run_id)
            return
        queue: asyncio.Queue = asyncio.Queue()
        trace = ObservingTrace(self._trace_path, self._contracts, queue)
        yield StateSnapshotEvent(snapshot={"case_id": case_id, "status": "running",
                                           "timeline": [], "output": None})
        task = asyncio.create_task(self._investigate(self.cases[case_id], trace, queue))
        try:
            while (event := await queue.get()) is not _END:
                yield event
            output = task.result()  # re-raises the solver's error, if any
        except Exception as exc:  # noqa: BLE001 - every failure must end the stream cleanly
            trace.close_steps()
            while not queue.empty():
                if (event := queue.get_nowait()) is not _END:
                    yield event
            yield RunErrorEvent(message=f"{type(exc).__name__}: {exc}", code="SOLVER_ERROR")
            return
        finally:
            task.cancel()  # client went away: stop the investigation too
        self.outputs[thread] = output
        yield StateDeltaEvent(delta=[{"op": "replace", "path": "/output", "value": output},
                                     {"op": "replace", "path": "/status", "value": "done"}])
        for event in _text(answer(output, "")):
            yield event
        yield RunFinishedEvent(threadId=thread, runId=run_id)

    async def _investigate(self, case: dict, trace: ObservingTrace,
                           queue: asyncio.Queue) -> dict[str, Any]:
        case_id = case["case_id"]
        try:
            async with self._source_factory() as raw:
                gateway = ResilientGateway(ObservingSource(raw, queue))
                trace.emit(case_id=case_id, event_type="case_received", actor="coordinator")
                try:
                    output = await self._solver(case, gateway, trace)
                except GatewayError as exc:  # same safe fallback as `day24 run`
                    output = insufficient_evidence_output(case_id, reason=f"TOOL_{exc.kind}")
                    emit_fallback_trace(trace, case_id, f"TOOL_{exc.kind}")
                trace.close_steps()
                trace.emit(case_id=case_id, event_type="case_finalized", actor="coordinator")
                return output
        finally:
            queue.put_nowait(_END)


def make_app(agent: Agent | None = None):
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import HTMLResponse, StreamingResponse
    from starlette.routing import Route

    agent = agent or Agent()
    encoder = EventEncoder()

    async def index(_: Request) -> HTMLResponse:
        return HTMLResponse((Path(__file__).parent / "agui.html").read_text(encoding="utf-8"))

    async def run(request: Request) -> StreamingResponse:
        run_input = RunAgentInput.model_validate(await request.json())

        async def body() -> AsyncIterator[str]:
            async for event in agent.run(run_input):
                yield encoder.encode(event)

        return StreamingResponse(body(), media_type="text/event-stream")

    return Starlette(routes=[Route("/", index), Route("/agent", run, methods=["POST"])])


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(make_app(), host="127.0.0.1", port=8200, log_level="warning")
