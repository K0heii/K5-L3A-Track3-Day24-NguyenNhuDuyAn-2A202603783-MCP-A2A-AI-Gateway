"""In-process tests of the case-review MCP Apps server (bonus 1)."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from case_review import UI_URI, build_server  # noqa: E402
from mcp import Client  # noqa: E402

REF_A = "ev_MOCK_" + "a" * 32
REF_B = "ev_MOCK_" + "b" * 32  # cited in the output but never consumed in the trace


def _world(tmp_path: Path) -> Path:
    (tmp_path / "outputs").mkdir()
    (tmp_path / "traces").mkdir()
    output = {
        "case_id": "L3A_MOCK_001",
        "assessment": {"primary_issue": "canceled_order_paid", "case_status": "action_required",
                       "confidence": 0.95},
        "root_cause_analysis": {"ranked_causes": [], "responsible_parties": [
            {"party_type": "platform", "party_id": None}]},
        "evidence_refs": [REF_A, REF_B],
        "data_conflicts": [],
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": 56.47,
                                 "refund_lines": [{"reason_code": "FULL_REFUND", "amount_brl": 56.47,
                                                   "entity_id": "o1"}]},
    }
    (tmp_path / "outputs" / "L3A_MOCK_001.json").write_text(json.dumps(output), encoding="utf-8")
    events = [
        {"case_id": "L3A_MOCK_001", "event_type": "case_received", "actor": "coordinator"},
        {"case_id": "L3A_MOCK_001", "event_type": "tool_result_consumed", "actor": "order-agent",
         "tool_name": "get_order", "evidence_refs": [REF_A]},
        {"case_id": "L3A_MOCK_002", "event_type": "tool_result_consumed", "actor": "order-agent",
         "tool_name": "get_order", "evidence_refs": [REF_B]},  # other case: must not link
    ]
    (tmp_path / "traces" / "trace.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    return tmp_path


def run(coro):
    return asyncio.run(coro)


def test_tools_and_ui_resource(tmp_path):
    async def go():
        async with Client(build_server(_world(tmp_path))) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert tools["review_case"].meta["ui"]["resourceUri"] == UI_URI
            assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]
            assert {"list_cases", "list_flagged"} <= set(tools)
            resource = await client.read_resource(UI_URI)
            content = resource.contents[0]
            assert content.mime_type == "text/html;profile=mcp-app"
            assert "ui/initialize" in content.text and "innerHTML" not in content.text
    run(go())


def test_review_detects_unlinked_ref(tmp_path):
    async def go():
        async with Client(build_server(_world(tmp_path))) as client:
            result = await client.call_tool("review_case", {"case_id": "L3A_MOCK_001"})
            assert not result.is_error
            data = result.structured_content
            assert data["unlinked_refs"] == [REF_B]
            assert data["evidence"][0]["consumed_by"] == ["order-agent:get_order"]
            assert [e["event_type"] for e in data["timeline"]] == [
                "case_received", "tool_result_consumed"]
            assert "canceled_order_paid" in result.content[0].text  # text for non-Apps hosts
    run(go())


def test_path_traversal_rejected(tmp_path):
    async def go():
        async with Client(build_server(_world(tmp_path))) as client:
            for bad in ("../secrets", "..\\secrets", "l3a_mock_001"):
                result = await client.call_tool("review_case", {"case_id": bad})
                assert result.is_error
            bad_reason = await client.call_tool(
                "flag_case", {"case_id": "L3A_MOCK_001", "reason_code": "x; rm"})
            assert bad_reason.is_error
    run(go())


def test_flag_is_idempotent_and_outputs_untouched(tmp_path):
    root = _world(tmp_path)
    before = (root / "outputs" / "L3A_MOCK_001.json").read_bytes()

    async def go():
        async with Client(build_server(root)) as client:
            args = {"case_id": "L3A_MOCK_001", "reason_code": "LOW_CONFIDENCE"}
            first = await client.call_tool("flag_case", args)
            second = await client.call_tool("flag_case", args)
            assert first.structured_content["created"] is True
            assert second.structured_content["created"] is False
            flagged = await client.call_tool("list_flagged", {})
            assert not flagged.is_error
    run(go())
    lines = (root / "review" / "flags.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert (root / "outputs" / "L3A_MOCK_001.json").read_bytes() == before
