"""L3A multi-agent workflow: coordinator -> specialist agents -> policy -> verifier.

Every fact comes from the MCP Evidence Gateway; the customer message is only used to decide
which specialists to call. Decisions follow the text of ``get_policy``:

- refund/canceled_or_unavailable_after_payment: refund the full captured amount, line on order_id
- late_delivery: late = delivery calendar day after the estimate; refund total freight; seller is
  responsible when handed to the carrier after the latest item shipping_limit_date (date + time)
- refund_sla: pending within SLA -> no new refund; failed -> re-issue the full refund amount
- payments: split valid when sum == items + freight; duplicate = same authorization and amount;
  overcharge -> refund the difference
- data_sources: carrier tracking (shipment) wins over the order record for the delivery date
"""

from __future__ import annotations

import re
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

HIGH = 0.95  # deterministic rule over complete evidence
MEDIUM = 0.75  # rule applied, but the evidence has a gap (e.g. overdue pending refund)
LOW = 0.4  # insufficient evidence: the conclusion itself is "we cannot tell"

PAYMENT_HINT = re.compile(r"charg|paid|pay|amount|price|money", re.I)
DELIVERY_HINT = re.compile(r"late|arriv|deliver|receiv|package|promised", re.I)


def _money(value: float) -> float:
    return round(float(value) + 1e-9, 2)


class Case:
    """Per-case context: the only place evidence refs are kept, so they never cross cases."""

    def __init__(self, case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter):
        self.case = case
        self.cid: str = case["case_id"]
        self.gateway = gateway
        self.trace = trace
        self.refs: dict[str, str] = {}  # tool name (+topic) -> evidence_ref received in this case

    def assign(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="task_assigned", actor="coordinator",
                        target=agent, decision_code=code)

    def handoff(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="handoff", actor=agent,
                        target="coordinator", decision_code=code)

    async def fetch(self, agent: str, tool: str, key: str | None = None, **args: str) -> dict:
        """Call a tool through the resilient gateway and record that ``agent`` consumed it."""
        evidence = await self.gateway.call(tool, case_id=self.cid, **args)
        self.refs[key or tool] = evidence["evidence_ref"]
        self.trace.emit(case_id=self.cid, event_type="tool_result_consumed", actor=agent,
                        tool_name=tool, evidence_refs=[evidence["evidence_ref"]])
        return evidence["data"]

    def cite(self, *keys: str) -> list[str]:
        return list(dict.fromkeys(self.refs[k] for k in keys if k in self.refs))


# --- specialist agents ---------------------------------------------------------------------

async def order_agent(ctx: Case, order_id: str) -> tuple[dict, list[dict]]:
    ctx.assign("order-agent", "LOOKUP_ORDER")
    order = await ctx.fetch("order-agent", "get_order", order_id=order_id)
    if not order.get("found", True):
        ctx.handoff("order-agent", "ORDER_NOT_FOUND")
        return order, []
    items = (await ctx.fetch("order-agent", "get_order_items", order_id=order_id))["items"]
    ctx.handoff("order-agent", f"ORDER_{str(order.get('order_status', 'unknown')).upper()}")
    return order, items


async def payment_agent(ctx: Case, order_id: str, items: list[dict]) -> dict:
    ctx.assign("payment-agent", "CHECK_PAYMENTS")
    payments = (await ctx.fetch("payment-agent", "get_payments", order_id=order_id))["payments"]
    captured = [p for p in payments if p.get("status", "captured") == "captured"]
    expected = _money(sum(i["price"] + i["freight_value"] for i in items))
    paid = _money(sum(p["payment_value"] for p in captured))
    seen: dict[tuple, dict] = {}
    duplicate = None
    for p in sorted(captured, key=lambda p: p.get("payment_sequential", 0)):
        signature = (p.get("authorization_id"), _money(p["payment_value"]))
        if signature in seen:
            duplicate = p  # the later capture of the same authorization and amount
            break
        seen[signature] = p
    if duplicate:
        finding = "DUPLICATE_CAPTURE"
    elif items and paid > expected:
        finding = "OVERCHARGE"
    elif items and len(captured) > 1 and paid == expected:
        finding = "VALID_SPLIT"
    elif items and paid == expected:
        finding = "PAID_MATCHES_ORDER"
    else:
        finding = "PAYMENTS_CAPTURED" if captured else "NO_CAPTURE"
    ctx.handoff("payment-agent", finding)
    return {"finding": finding, "captured": captured, "paid": paid, "expected": expected,
            "duplicate": duplicate}


async def refund_agent(ctx: Case, order_id: str) -> list[dict]:
    ctx.assign("refund-agent", "CHECK_REFUNDS")
    refunds = (await ctx.fetch("refund-agent", "get_refunds", order_id=order_id))["refunds"]
    ctx.handoff("refund-agent", "REFUNDS_FOUND" if refunds else "NO_REFUND")
    return refunds


async def shipment_agent(ctx: Case, order: dict, items: list[dict]) -> dict:
    ctx.assign("shipment-agent", "CHECK_DELIVERY")
    shipment = await ctx.fetch("shipment-agent", "get_shipment", order_id=order["order_id"])
    result: dict[str, Any] = {"shipment": shipment, "conflict": None}
    if not shipment.get("found", True) or not shipment.get("delivered_at"):
        ctx.handoff("shipment-agent", "NOT_DELIVERED")
        result["finding"] = "NOT_DELIVERED"
        return result
    order_date = order.get("order_delivered_customer_date")
    delivered = shipment["delivered_at"]
    if order_date and order_date != delivered:
        result["conflict"] = order_date  # resolved by the policy agent (data_sources)
    estimate = order.get("order_estimated_delivery_date") or shipment["estimated_delivery_date"]
    late = delivered[:10] > estimate[:10]  # calendar days, not hours
    if not late:
        result["finding"] = "ON_TIME"
    else:
        # date + time comparison: same day but a later hour is still a late hand-off
        limit = max(i["shipping_limit_date"] for i in items)
        result["finding"] = ("SELLER_LATE_HANDOFF" if shipment["handed_to_carrier_at"] > limit
                             else "CARRIER_DELAY")
    ctx.handoff("shipment-agent", result["finding"])
    return result


async def policy_agent(ctx: Case, topic: str, code: str) -> dict:
    ctx.assign("policy-agent", f"POLICY_{topic.upper()}")
    policy = await ctx.fetch("policy-agent", "get_policy", key=f"policy:{topic}", topic=topic)
    ctx.trace.emit(case_id=ctx.cid, event_type="policy_decided", actor="policy-agent",
                   decision_code=code, evidence_refs=ctx.cite(f"policy:{topic}"))
    ctx.handoff("policy-agent", code)
    return policy


# --- output assembly -----------------------------------------------------------------------

def _output(ctx: Case, issue: str, status: str, confidence: float, *, causes: list[str],
            parties: list[tuple[str, str | None]], refs: list[str], lines: list[dict] = (),
            actions: list[str] = (), entities: dict | None = None,
            conflicts: list[dict] = ()) -> dict[str, Any]:
    lines = [{**line, "amount_brl": _money(line["amount_brl"])} for line in lines]
    base = {"order_ids": [], "item_ids": [], "seller_ids": [], "payment_references": [],
            "shipment_ids": []}
    base.update({k: list(dict.fromkeys(v)) for k, v in (entities or {}).items()})
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": ctx.cid,
        "assessment": {"primary_issue": issue, "case_status": status, "confidence": confidence},
        "affected_entities": base,
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": c, "rank": n} for n, c in enumerate(causes, 1)],
            "responsible_parties": [{"party_type": t, "party_id": i} for t, i in parties],
        },
        "evidence_refs": refs,
        "data_conflicts": list(conflicts),
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": _money(sum(line["amount_brl"] for line in lines)),
            "refund_lines": lines,
        },
        "resolution_actions": list(actions),
    }


def insufficient(ctx: Case, cause: str, *keys: str) -> dict[str, Any]:
    return _output(ctx, "insufficient_evidence", "needs_investigation", LOW, causes=[cause],
                   parties=[("unknown", None)], refs=ctx.cite(*keys),
                   actions=["ESCALATE_TO_MANUAL_REVIEW"])


async def decide_refund(ctx: Case, order_id: str, refunds: list[dict]) -> dict[str, Any]:
    failed = [r for r in refunds if r.get("status") == "failed"]
    pending = [r for r in refunds if r.get("status") == "pending"]
    entities = {"order_ids": [order_id],
                "payment_references": [r["payment_reference"] for r in refunds]}
    if failed:
        await policy_agent(ctx, "refund_sla", "REISSUE_FAILED_REFUND")
        lines = [{"reason_code": "REFUND_REISSUE", "amount_brl": r["amount"],
                  "entity_id": r["refund_id"]} for r in failed]
        return _output(ctx, "refund_failed", "action_required", HIGH,
                       causes=["REFUND_FAILED_AT_PAYMENT_PROVIDER"],
                       parties=[("payment_provider", None)],
                       refs=ctx.cite("get_refunds", "policy:refund_sla"), lines=lines,
                       actions=["REISSUE_REFUND"], entities=entities)
    if pending:
        await policy_agent(ctx, "refund_sla", "REFUND_PENDING_WITHIN_SLA")
        received = ctx.case.get("received_at", "").replace("T", " ").rstrip("Z")
        within = all(received <= r["expected_by"] for r in pending)
        return _output(ctx, "refund_pending", "no_action" if within else "needs_investigation",
                       HIGH if within else MEDIUM,
                       causes=["REFUND_WITHIN_SLA" if within else "REFUND_PAST_SLA"],
                       parties=[("platform", None)],
                       refs=ctx.cite("get_refunds", "policy:refund_sla"),
                       actions=["INFORM_CUSTOMER_REFUND_DATE" if within
                                else "ESCALATE_TO_MANUAL_REVIEW"], entities=entities)
    return insufficient(ctx, "REFUND_STATUS_UNKNOWN", "get_refunds")


async def decide_canceled(ctx: Case, order: dict, items: list[dict], pay: dict) -> dict:
    status = order["order_status"]
    issue = "unavailable_order_paid" if status == "unavailable" else "canceled_order_paid"
    if not pay["captured"]:
        return _output(ctx, "unsupported_claim", "no_action", HIGH,
                       causes=["NO_PAYMENT_CAPTURED"], parties=[],
                       refs=ctx.cite("get_order", "get_payments"))
    await policy_agent(ctx, "refund", "REFUND_FULL_CAPTURED_AMOUNT")
    keys = ["get_order", "get_payments", "policy:refund"]
    if issue == "unavailable_order_paid":
        keys.insert(1, "get_order_items")  # items: [] is itself the evidence of unavailability
    return _output(
        ctx, issue, "action_required", HIGH,
        causes=["ITEM_UNAVAILABLE_AFTER_PAYMENT" if status == "unavailable"
                else "ORDER_CANCELED_AFTER_PAYMENT"],
        parties=[("platform", None)], refs=ctx.cite(*keys),
        lines=[{"reason_code": "FULL_REFUND_" + status.upper(), "amount_brl": pay["paid"],
                "entity_id": order["order_id"]}],
        actions=["REFUND_FULL_AMOUNT"],
        entities={"order_ids": [order["order_id"]],
                  "item_ids": [i["item_id"] for i in items],
                  "seller_ids": [i["seller_id"] for i in items],
                  "payment_references": [p["payment_reference"] for p in pay["captured"]]})


async def decide_payment(ctx: Case, order: dict, items: list[dict], pay: dict) -> dict | None:
    finding = pay["finding"]
    entities = {"order_ids": [order["order_id"]],
                "item_ids": [i["item_id"] for i in items],
                "payment_references": [p["payment_reference"] for p in pay["captured"]]}
    if finding == "DUPLICATE_CAPTURE":
        dup = pay["duplicate"]
        await policy_agent(ctx, "payments", "REFUND_DUPLICATE_CAPTURE")
        entities.pop("item_ids")
        return _output(ctx, "duplicate_charge", "action_required", HIGH,
                       causes=["DUPLICATE_CAPTURE"], parties=[("payment_provider", None)],
                       refs=ctx.cite("get_payments", "policy:payments"),
                       lines=[{"reason_code": "DUPLICATE_CAPTURE",
                               "amount_brl": dup["payment_value"],
                               "entity_id": dup["payment_reference"]}],
                       actions=["REFUND_DUPLICATE_CAPTURE"], entities=entities)
    if finding == "OVERCHARGE":
        await policy_agent(ctx, "payments", "REFUND_OVERCHARGE_DIFFERENCE")
        return _output(ctx, "payment_mismatch", "action_required", HIGH,
                       causes=["CAPTURED_ABOVE_ORDER_TOTAL"],
                       parties=[("payment_provider", None)],
                       refs=ctx.cite("get_payments", "get_order_items", "policy:payments"),
                       lines=[{"reason_code": "OVERCHARGE_DIFFERENCE",
                               "amount_brl": pay["paid"] - pay["expected"],
                               "entity_id": pay["captured"][-1]["payment_reference"]}],
                       actions=["REFUND_OVERCHARGE"], entities=entities)
    if finding == "VALID_SPLIT":
        await policy_agent(ctx, "payments", "SPLIT_PAYMENT_VALID")
        return _output(ctx, "valid_split_payment", "no_action", HIGH,
                       causes=["SPLIT_PAYMENT_SUM_MATCHES_ORDER"], parties=[],
                       refs=ctx.cite("get_payments", "get_order_items", "policy:payments"),
                       entities=entities)
    return None  # nothing wrong with the payments: let the coordinator decide


async def decide_delivery(ctx: Case, order: dict, items: list[dict], ship: dict) -> dict:
    shipment = ship["shipment"]
    finding = ship["finding"]
    if finding == "NOT_DELIVERED":
        return insufficient(ctx, "DELIVERY_NOT_CONFIRMED", "get_order", "get_shipment")
    conflicts = []
    if ship["conflict"]:
        await policy_agent(ctx, "data_sources", "CARRIER_TRACKING_AUTHORITATIVE")
        conflicts.append({"field": "delivery_date", "sources": ["order", "shipment"],
                          "selected_source": "shipment",
                          "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE"})
    keys = ["get_order", "get_order_items", "get_shipment"]
    if conflicts:
        keys.append("policy:data_sources")
    entities = {"order_ids": [order["order_id"]], "item_ids": [i["item_id"] for i in items],
                "seller_ids": [i["seller_id"] for i in items],
                "shipment_ids": [shipment["shipment_id"]]}
    if finding == "ON_TIME":
        await policy_agent(ctx, "late_delivery", "DELIVERED_ON_TIME")
        keys.remove("get_order_items")
        entities.pop("item_ids")
        entities.pop("seller_ids")
        return _output(ctx, "unsupported_claim", "no_action", HIGH,
                       causes=["DELIVERED_BY_ESTIMATED_DATE"], parties=[],
                       refs=ctx.cite(*keys, "policy:late_delivery"), entities=entities,
                       conflicts=conflicts)
    seller_late = finding == "SELLER_LATE_HANDOFF"
    await policy_agent(ctx, "late_delivery",
                       "SELLER_RESPONSIBLE" if seller_late else "LOGISTICS_RESPONSIBLE")
    seller_ids = sorted({i["seller_id"] for i in items})
    parties = ([("seller", s) for s in seller_ids] if seller_late
               else [("logistics_provider", shipment.get("carrier_id"))])
    return _output(
        ctx, "late_delivery_seller" if seller_late else "late_delivery_logistics",
        "action_required", HIGH,
        causes=["SELLER_LATE_HANDOFF" if seller_late else "CARRIER_DELAY"], parties=parties,
        refs=ctx.cite(*keys, "policy:late_delivery"),
        lines=[{"reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                "amount_brl": sum(i["freight_value"] for i in items),
                "entity_id": order["order_id"]}],
        actions=["REFUND_FREIGHT"], entities=entities, conflicts=conflicts)


# --- verifier ------------------------------------------------------------------------------

def verifier(ctx: Case, output: dict[str, Any]) -> dict[str, Any]:
    """Cross-checks before finalizing; a failed check downgrades, it never 'fixes' the answer."""
    ctx.assign("verifier", "VERIFY_OUTPUT")
    received = set(ctx.refs.values())
    fin = output["financial_resolution"]
    status = output["assessment"]["case_status"]
    issue = output["assessment"]["primary_issue"]
    problems = []
    if _money(sum(line["amount_brl"] for line in fin["refund_lines"])) != _money(
            fin["recommended_refund_brl"]):
        problems.append("REFUND_TOTAL_MISMATCH")
    if not output["evidence_refs"] or not set(output["evidence_refs"]) <= received:
        problems.append("UNCITED_OR_FOREIGN_EVIDENCE")
    if status == "no_action" and fin["recommended_refund_brl"] > 0:
        problems.append("NO_ACTION_WITH_REFUND")
    if status == "action_required" and not output["resolution_actions"]:
        problems.append("ACTION_REQUIRED_WITHOUT_ACTION")
    if issue == "insufficient_evidence" and (fin["recommended_refund_brl"] > 0
                                             or output["assessment"]["confidence"] > 0.5):
        problems.append("INSUFFICIENT_BUT_CONFIDENT")
    for party in output["root_cause_analysis"]["responsible_parties"]:
        if party["party_type"] == "seller" and party["party_id"] not in (
                output["affected_entities"]["seller_ids"]):
            problems.append("SELLER_NOT_IN_EVIDENCE")
    order_ids = ctx.case.get("referenced_order_ids") or []
    if not set(output["affected_entities"]["order_ids"]) <= set(order_ids):
        problems.append("ENTITY_OUT_OF_SCOPE")
    if problems:
        output = insufficient(ctx, problems[0], *ctx.refs)
    ctx.trace.emit(case_id=ctx.cid, event_type="verification_completed", actor="verifier",
                   decision_code="PASS" if not problems else f"DOWNGRADED_{problems[0]}",
                   evidence_refs=output["evidence_refs"] or None)
    return output


# --- coordinator ---------------------------------------------------------------------------

async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Coordinator: route to specialists by order status and claim type, then verify.

    ``gateway.call`` raises ``GatewayError`` when a source stays unreachable after retries;
    the CLI then writes an ``insufficient_evidence`` fallback instead of a guess.
    """
    ctx = Case(case, gateway, trace)
    order_ids = case.get("referenced_order_ids") or []
    if not order_ids:
        ctx.assign("verifier", "NO_ORDER_REFERENCED")
        ctx.trace.emit(case_id=ctx.cid, event_type="verification_completed", actor="verifier",
                       decision_code="NO_ORDER_REFERENCED")
        return insufficient(ctx, "NO_ORDER_REFERENCED")
    order_id = order_ids[0]
    message = case.get("customer_message", "")

    order, items = await order_agent(ctx, order_id)
    if not order.get("found", True):
        # found=false is evidence of absence: cite it, conclude nothing else
        return verifier(ctx, insufficient(ctx, "ORDER_NOT_FOUND", "get_order"))

    status = order.get("order_status")
    if status in ("canceled", "unavailable"):
        pay = await payment_agent(ctx, order_id, items)
        refunds = await refund_agent(ctx, order_id)
        if refunds:
            output = await decide_refund(ctx, order_id, refunds)
        else:
            output = await decide_canceled(ctx, order, items, pay)
        return verifier(ctx, output)

    # the message only routes the investigation; the conclusion comes from evidence
    if PAYMENT_HINT.search(message) and not DELIVERY_HINT.search(message):
        pay = await payment_agent(ctx, order_id, items)
        output = await decide_payment(ctx, order, items, pay)
        if output is None:  # captures match the order total: the claim is contradicted
            await policy_agent(ctx, "payments", "PAYMENT_MATCHES_ORDER")
            output = _output(ctx, "unsupported_claim", "no_action", HIGH,
                             causes=["CAPTURED_EQUALS_ORDER_TOTAL"], parties=[],
                             refs=ctx.cite("get_payments", "get_order_items", "policy:payments"),
                             entities={"order_ids": [order_id], "payment_references": [
                                 p["payment_reference"] for p in pay["captured"]]})
        return verifier(ctx, output)
    ship = await shipment_agent(ctx, order, items)
    return verifier(ctx, await decide_delivery(ctx, order, items, ship))
