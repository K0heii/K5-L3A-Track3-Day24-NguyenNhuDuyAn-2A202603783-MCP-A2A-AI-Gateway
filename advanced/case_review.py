"""MCP server `case-review`: human review of solve_case results (MCP Apps, ext-apps 2026-01-26).

Read-only over ``outputs/`` and ``traces/trace.jsonl``; never calls the Evidence Gateway and never
creates an ``ev_...`` ref. Flags go to ``review/flags.jsonl``.

    python advanced/case_review.py            # stdio server for an MCP Apps host
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, TextContent

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from student_agent.cases import CASE_ID_PATTERN  # noqa: E402

UI_URI = "ui://case-review/review.html"
REASON_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
HTML = (Path(__file__).parent / "review.html").read_text(encoding="utf-8")


def _case_id(case_id: str) -> str:
    # blocks path traversal such as "../secrets" before any file is opened
    if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
        raise ValueError(f"invalid case_id {case_id!r}")
    return case_id


def _result(text: str, data: dict[str, Any]) -> CallToolResult:
    # text content keeps the tool useful for hosts without MCP Apps support
    return CallToolResult(content=[TextContent(type="text", text=text)], structured_content=data)


def review_data(root: Path, case_id: str) -> dict[str, Any]:
    case_id = _case_id(case_id)
    path = root / "outputs" / f"{case_id}.json"
    if not path.is_file():
        raise ValueError(f"no output for {case_id}: run `day24 run` first")
    output = json.loads(path.read_text(encoding="utf-8"))
    events = []
    trace_path = root / "traces" / "trace.jsonl"
    if trace_path.is_file():
        for line in trace_path.read_text(encoding="utf-8").splitlines():
            if line.strip() and (event := json.loads(line)).get("case_id") == case_id:
                events.append(event)
    consumers: dict[str, list[str]] = {}
    for event in events:
        if event["event_type"] == "tool_result_consumed":
            for ref in event.get("evidence_refs", []):
                consumers.setdefault(ref, []).append(f"{event['actor']}:{event.get('tool_name')}")
    evidence = [{"ref": ref, "consumed_by": consumers.get(ref, []), "linked": ref in consumers}
                for ref in output.get("evidence_refs", [])]
    fin = output["financial_resolution"]
    return {
        "case_id": case_id,
        "assessment": output["assessment"],
        "refund_brl": fin["recommended_refund_brl"],
        "refund_lines": fin["refund_lines"],
        "responsible_parties": output["root_cause_analysis"]["responsible_parties"],
        "data_conflicts": output["data_conflicts"],
        "timeline": [{k: e.get(k) for k in
                      ("occurred_at", "actor", "event_type", "target", "decision_code",
                       "tool_name")} for e in events],
        "evidence": evidence,
        "unlinked_refs": [item["ref"] for item in evidence if not item["linked"]],
    }


def flag(root: Path, case_id: str, reason_code: str) -> dict[str, Any]:
    case_id = _case_id(case_id)
    if not isinstance(reason_code, str) or not REASON_PATTERN.fullmatch(reason_code):
        raise ValueError("reason_code must match ^[A-Z][A-Z0-9_]{2,79}$")
    path = root / "review" / "flags.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] \
        if path.is_file() else []
    created = not any(f["case_id"] == case_id and f["reason_code"] == reason_code
                      for f in existing)
    if created:  # idempotent: one line per (case_id, reason_code)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"case_id": case_id, "reason_code": reason_code}) + "\n")
    return {"case_id": case_id, "reason_code": reason_code, "created": created}


def build_server(root: Path = ROOT) -> MCPServer:
    apps = Apps()
    apps.add_html_resource(UI_URI, HTML, title="Case review")

    @apps.tool(resource_uri=UI_URI, description="Review one case: conclusion, refund, trace "
               "timeline and which agent consumed each evidence_ref.")
    def review_case(case_id: str) -> CallToolResult:
        data = review_data(root, case_id)
        a = data["assessment"]
        text = (f"{data['case_id']}: {a['primary_issue']} ({a['case_status']}, confidence "
                f"{a['confidence']}), refund {data['refund_brl']} BRL, "
                f"{len(data['timeline'])} trace events, unlinked refs: "
                f"{len(data['unlinked_refs'])}")
        return _result(text, data)

    @apps.tool(resource_uri=UI_URI, visibility=["app"],
               description="Flag a case for human re-review (UI only, idempotent).")
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        data = flag(root, case_id, reason_code)
        verb = "flagged" if data["created"] else "already flagged"
        return _result(f"{data['case_id']} {verb} with {data['reason_code']}", data)

    server = MCPServer("case-review", extensions=[apps])

    @server.tool(description="List case ids that have an output.")
    def list_cases() -> list[str]:
        return sorted(p.stem for p in (root / "outputs").glob("*.json"))

    @server.tool(description="List flags written by reviewers.")
    def list_flagged() -> list[dict[str, str]]:
        path = root / "review" / "flags.jsonl"
        if not path.is_file():
            return []
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]

    return server


if __name__ == "__main__":
    build_server().run()
