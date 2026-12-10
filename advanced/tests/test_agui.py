"""AG-UI stream tests (bonus 2): event order, state replay, follow-up chat, solver failure."""

from __future__ import annotations

import asyncio
import copy
import secrets
import sys
from contextlib import asynccontextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ag_ui.core import RunAgentInput  # noqa: E402
from agui_app import Agent  # noqa: E402

ORDER = "o" * 32
CASE = {"case_id": "L3A_MOCK_001", "channel": "chat", "received_at": "2018-07-21T10:32:58Z",
        "customer_id": "c1", "referenced_order_ids": [ORDER],
        "customer_message": f"My order {ORDER} was canceled but I was still charged R$ 56.47."}
DATA = {
    "get_order": {"order_id": ORDER, "order_status": "canceled", "customer_id": "c1"},
    "get_order_items": {"order_id": ORDER, "found": True, "items": [{
        "item_id": ORDER + "#1", "seller_id": "s1", "price": 40.0, "freight_value": 16.47,
        "shipping_limit_date": "2018-07-25 10:45:15"}]},
    "get_payments": {"order_id": ORDER, "found": True, "payments": [{
        "payment_reference": "pay_1", "authorization_id": "auth_1", "payment_sequential": 1,
        "payment_value": 56.47, "status": "captured"}]},
    "get_refunds": {"order_id": ORDER, "found": True, "refunds": []},
    "get_policy": {"topic": "refund"},
}
REQUIRED = {"case_received", "task_assigned", "handoff", "verification_completed",
            "case_finalized"}


class FakeSource:
    def __init__(self, fail_first: int = 0) -> None:
        self.fail_first = fail_first

    async def list_tools(self) -> list[str]:
        return sorted(DATA)

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict:
        if self.fail_first:
            self.fail_first -= 1
            raise RuntimeError("MCP tool failed: 503 service unavailable, try again")
        return {"evidence_ref": "ev_TEST_" + secrets.token_urlsafe(24), "domain": "x",
                "data": copy.deepcopy(DATA[tool_name])}


def make_agent(tmp_path: Path, **kwargs) -> Agent:
    source = kwargs.pop("source", FakeSource())

    @asynccontextmanager
    async def factory():
        yield source

    return Agent(cases={"L3A_MOCK_001": CASE}, source_factory=factory,
                 trace_path=tmp_path / "agui-trace.jsonl", **kwargs)


def run(agent: Agent, text: str, thread: str = "t1") -> list:
    run_input = RunAgentInput(threadId=thread, runId="r_" + secrets.token_hex(3), state={},
                              messages=[{"id": "m1", "role": "user", "content": text}],
                              tools=[], context=[], forwardedProps={})

    async def collect():
        return [event async for event in agent.run(run_input)]
    return asyncio.run(collect())


def kind(event) -> str:
    return event.type.value


def check_order(events: list) -> None:
    kinds = [kind(e) for e in events]
    assert kinds[0] == "RUN_STARTED"
    assert kinds[-1] in ("RUN_FINISHED", "RUN_ERROR")
    assert kinds.count("RUN_FINISHED") + kinds.count("RUN_ERROR") == 1
    texts: dict[str, list[str]] = {}
    tools: dict[str, list[str]] = {}
    open_steps: list[str] = []
    for event in events:
        k = kind(event)
        if k.startswith("TEXT_MESSAGE_"):
            texts.setdefault(event.message_id, []).append(k)
        if k.startswith("TOOL_CALL_"):
            tools.setdefault(event.tool_call_id, []).append(k)
        if k == "STEP_STARTED":
            open_steps.append(event.step_name)
        if k == "STEP_FINISHED":
            assert event.step_name in open_steps
            open_steps.remove(event.step_name)
    assert not open_steps
    for seq in texts.values():
        assert seq[0] == "TEXT_MESSAGE_START" and seq[-1] == "TEXT_MESSAGE_END"
        assert set(seq[1:-1]) == {"TEXT_MESSAGE_CONTENT"}
    for seq in tools.values():
        assert seq == ["TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"]


def replay(events: list) -> dict:
    state: dict = {}
    for event in events:
        if kind(event) == "STATE_SNAPSHOT":
            state = copy.deepcopy(event.snapshot)
        elif kind(event) == "STATE_DELTA":
            for op in event.delta:
                op = op if isinstance(op, dict) else op.model_dump(by_alias=True)
                key = op["path"].split("/")[1]
                if op["path"].endswith("/-"):
                    state[key].append(op["value"])
                else:
                    state[key] = op["value"]
    return state


def test_investigation_order_and_state(tmp_path):
    events = run(make_agent(tmp_path), "L3A_MOCK_001")
    check_order(events)
    assert kind(events[-1]) == "RUN_FINISHED"
    state = replay(events)
    assert state["status"] == "done"
    assert state["output"]["case_id"] == "L3A_MOCK_001"
    assert state["output"]["assessment"]["primary_issue"] == "canceled_order_paid"
    assert {e["event_type"] for e in state["timeline"]} >= REQUIRED
    results = [e.content for e in events if kind(e) == "TOOL_CALL_RESULT"]
    assert all("payment_value" not in r for r in results)  # only summaries leave the server
    assert (tmp_path / "agui-trace.jsonl").is_file()


def test_retry_shows_as_extra_tool_call(tmp_path):
    events = run(make_agent(tmp_path, source=FakeSource(fail_first=1)), "L3A_MOCK_001")
    check_order(events)
    results = [e.content for e in events if kind(e) == "TOOL_CALL_RESULT"]
    assert "503" in results[0] and "evidence_ref" in results[1]
    assert replay(events)["status"] == "done"


def test_follow_up_answers_from_output(tmp_path):
    agent = make_agent(tmp_path)
    run(agent, "L3A_MOCK_001", thread="t9")
    events = run(agent, "hoàn bao nhiêu?", thread="t9")
    check_order(events)
    text = "".join(e.delta for e in events if kind(e) == "TEXT_MESSAGE_CONTENT")
    assert "56.47" in text
    other = run(agent, "hoàn bao nhiêu?", thread="other")
    assert "Chưa có kết quả" in "".join(
        e.delta for e in other if kind(e) == "TEXT_MESSAGE_CONTENT")


def test_solver_error_ends_with_run_error(tmp_path):
    async def broken(case, gateway, trace):
        trace.emit(case_id=case["case_id"], event_type="task_assigned", actor="coordinator",
                   target="order-agent", decision_code="LOOKUP_ORDER")
        raise NotImplementedError("Implement the L3A multi-agent workflow in solve_case()")

    events = run(make_agent(tmp_path, solver=broken), "L3A_MOCK_001")
    check_order(events)
    assert kind(events[-1]) == "RUN_ERROR"
    assert "NotImplementedError" in events[-1].message
