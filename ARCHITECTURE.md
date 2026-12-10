# Architecture Record · Day 24 · Track 3

Thiết kế của `solve_case` trong [src/student_agent/workflow.py](src/student_agent/workflow.py).
Chỉ ghi quyết định kiểm chứng được (decision code, evidence ref), không ghi prompt hay suy luận riêng.

## 1. System overview

```text
inputs/<case_id>.json
      │  (CLI ghi case_received)
      ▼
Coordinator (solve_case) ── task_assigned ──► Order/item agent ── get_order, get_order_items
      │                                            │ handoff ORDER_<status> | ORDER_NOT_FOUND
      │  định tuyến theo order_status + loại lời khai
      ├── canceled / unavailable ──► Payment agent (get_payments) + Refund agent (get_refunds)
      ├── delivered + lời khai về tiền ──► Payment agent (get_payments)
      └── delivered + lời khai về giao hàng ──► Shipment agent (get_shipment)
      │
      ▼
Policy agent ── get_policy(topic) theo loại vấn đề (+ data_sources khi lệch nguồn)
      │  policy_decided + handoff
      ▼
Verifier (không gọi tool) ── verification_completed PASS | DOWNGRADED_<lý do>
      │
      ▼
outputs/<case_id>.json, traces/trace.jsonl   (CLI ghi case_finalized)

Mọi lời gọi tool: agent → ResilientGateway (idempotency, retry, timeout) → MCP Evidence Gateway
```

Không dùng LLM: lời khách chỉ dùng để chọn agent (2 regex `PAYMENT_HINT`, `DELIVERY_HINT`); kết
luận luôn lấy từ evidence. Bộ luật đủ cho 11 loại vấn đề và chạy tất định.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | `case` (case_id, referenced_order_ids, customer_message, received_at) | Giao việc theo `order_status` và loại lời khai; ghép kết quả thành output. Không gọi tool | `task_assigned` tới từng agent; output nháp cho verifier |
| Order/item | `order_id` | `get_order`, `get_order_items`: đơn có tồn tại, trạng thái, item, seller, `shipping_limit_date`, tiền hàng + phí ship | `ORDER_NOT_FOUND`, `ORDER_DELIVERED`, `ORDER_CANCELED`, `ORDER_UNAVAILABLE` |
| Payment | `order_id`, item | `get_payments`: các lần capture, tổng đã trả so với tiền hàng + phí ship, trùng `authorization_id` + số tiền | `DUPLICATE_CAPTURE`, `OVERCHARGE`, `VALID_SPLIT`, `PAID_MATCHES_ORDER`, `PAYMENTS_CAPTURED` |
| Refund | `order_id` | `get_refunds`: trạng thái `pending` / `failed`, `expected_by` | `REFUNDS_FOUND`, `NO_REFUND` |
| Shipment | order, item | `get_shipment`: ngày giao (ngày lịch) so với ngày hẹn; thời điểm bàn giao so với `shipping_limit_date` muộn nhất (ngày + giờ); phát hiện lệch ngày giao giữa order và shipment | `ON_TIME`, `SELLER_LATE_HANDOFF`, `CARRIER_DELAY`, `NOT_DELIVERED` |
| Policy | topic | `get_policy(topic)` cho `refund`, `late_delivery`, `refund_sla`, `payments`, `data_sources` | `policy_decided` + handoff với mã luật, ví dụ `REFUND_DUPLICATE_CAPTURE` |
| Verifier | output nháp + tập ref đã nhận trong case | Kiểm invariant ở mục 6, không gọi tool | `verification_completed` `PASS` hoặc `DOWNGRADED_<lý do>` |

Quyền gọi tool: mỗi agent chỉ gọi tool của miền mình như bảng trên (order-agent không gọi
`get_payments`, payment-agent không gọi `get_shipment`...). Coordinator và verifier không gọi tool.
`get_seller`, `get_customer`, `get_product` không được dùng vì không luật nào cần, và trích evidence
không liên quan làm giảm độ chính xác của evidence.

## 3. Giao tiếp giữa các agent

- Envelope: mỗi agent là một hàm `async` nhận `Case` (context của đúng một `case_id`) và tham số
  tối thiểu (`order_id`, item). Agent trả về dict kết quả (ví dụ `{"finding", "captured", "paid",
  "expected", "duplicate"}` của payment-agent) và ghi `handoff` với `decision_code` = finding.
- Correlation: mọi trace event và mọi lời gọi tool mang `case_id` của case. `Case.refs` giữ
  `evidence_ref` theo tên tool, chỉ sống trong một lần gọi `solve_case`; CLI gọi
  `gateway.forget_case` sau mỗi case nên cache cũng không chéo case.
- Điều kiện handoff:
  - order-agent → coordinator: luôn sau `get_order`; nếu `found=false` thì dừng, kết luận
    `insufficient_evidence` và không giao thêm việc.
  - `canceled`/`unavailable` → payment-agent và refund-agent. Có refund → nhánh refund
    (`refund_failed` / `refund_pending`); không có → `canceled_order_paid` / `unavailable_order_paid`.
  - `delivered` + lời khai có từ về tiền và không có từ về giao hàng → payment-agent; còn lại →
    shipment-agent.
  - Policy-agent được gọi sau khi specialist đã có finding, với đúng một topic (thêm
    `data_sources` khi có xung đột nguồn).
- Timeout và vòng lặp: luồng là DAG cố định, mỗi agent chạy tối đa một lần cho một case, không có
  vòng lặp hay gọi lại. Timeout từng lời gọi do `ResilientGateway` (`call_timeout` 60 s, 3 lần thử).

## 4. Evidence lifecycle

1. Agent gọi `Case.fetch(agent, tool, **args)` → `gateway.call(...)`. `EvidenceGateway` đã kiểm
   response theo `mcp-evidence-response-v1` (sai contract → `ContractError` → `invalid_response`).
2. `evidence_ref` được lưu vào `Case.refs[tool]` (với policy: `policy:<topic>`), và agent emit ngay
   `tool_result_consumed` với `tool_name` và ref đó. Agent chỉ đọc `evidence["data"]`.
3. Khi ghép output, `Case.cite(...)` chọn đúng các ref hỗ trợ kết luận theo loại vấn đề, ví dụ
   `duplicate_charge` trích `get_payments` + `policy:payments`; `late_delivery_*` trích
   `get_order`, `get_order_items`, `get_shipment`, `policy:late_delivery` (+ `policy:data_sources`
   khi có xung đột). Ref của evidence chỉ dùng để loại trừ (ví dụ `get_refunds` rỗng ở case
   `canceled_order_paid`) có trong trace nhưng không trích trong output.
4. `found=false` là bằng chứng vắng mặt: case đơn không tồn tại trích đúng ref `get_order` đó.
5. Không bao giờ tạo, sửa hay dùng lại ref; ref không có trong `Case.refs` thì verifier hạ cấp.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Hết lần retry thì `GatewayError(transient)`, case ra `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found | Không: cache âm theo idempotency key | `try_call` để agent hạ cấp kết luận, hoặc fallback của CLI | `FALLBACK_TOOL_NOT_FOUND` |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Rule fallback bắt buộc | Không trace prompt; ghi `provider` vào attributes nếu cần |
| Source conflict | Không (dữ liệu đã nhận, không phải lỗi tạm thời) | Policy-agent gọi `get_policy("data_sources")`; dùng nguồn được tin (shipment), ghi `data_conflicts` với `selected_source="shipment"` | `policy_decided` `CARRIER_TRACKING_AUTHORITATIVE` |
| Invalid specialist result | Không | Verifier hạ cấp thành `insufficient_evidence` / `needs_investigation`, confidence 0.4, không hoàn tiền, trích các ref đã nhận | `verification_completed` `DOWNGRADED_<lý do>` |

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`).

Retry phải có giới hạn và idempotent. Không chuyển missing evidence thành dữ liệu phỏng đoán.
`solve_case` dùng `gateway.call`, nên một nguồn không gọi được sau 3 lần thử làm cả case rơi về
fallback của CLI: case đó không có kết luận đoán mò.

## 6. Verification invariants

Verifier chạy trước khi trả output, mọi vi phạm dẫn tới hạ cấp (không "sửa cho đẹp"):

- Money: tổng `refund_lines[].amount_brl` = `recommended_refund_brl` (làm tròn 2 chữ số).
- Status/refund/action: `no_action` thì tiền hoàn = 0; `action_required` thì có ít nhất một
  `resolution_actions`.
- Evidence ownership: `evidence_refs` không rỗng và là tập con của các ref nhận từ gateway trong
  chính case này (`Case.refs`).
- Claim linkage: mọi ref trong output đã có `tool_result_consumed` (đảm bảo bởi `Case.fetch`).
- Entity scope: `affected_entities.order_ids` ⊆ `referenced_order_ids` của case.
- Responsibility: bên `seller` phải có `party_id` nằm trong `affected_entities.seller_ids`.
- Confidence bounds: `insufficient_evidence` thì confidence ≤ 0.5 và không hoàn tiền. Mức dùng:
  0.95 (luật tất định, evidence đủ), 0.75 (refund pending đã quá hạn, cần người xem), 0.4
  (không đủ evidence).
- Schema: CLI kiểm `l3a-output-v2` sau `solve_case`; `day24 validate` kiểm lại toàn bộ.

## 7. Reproducibility

- Không dùng LLM, không có random trong `workflow.py`: cùng world cho cùng output (chỉ
  `evidence_ref` và thời gian trong trace thay đổi theo lần chạy).
- Python 3.13 trong `.venv`, `pip install -e ".[dev]"` theo `pyproject.toml` (`mcp>=2,<3`,
  `httpx2>=2,<3`, `jsonschema>=4.25,<5`).
- Concurrency: CLI chạy tuần tự 100 case, một lời gọi tool tại một thời điểm.
- `RetryPolicy` mặc định: 3 lần thử, base 0.5 s, max 8 s, jitter ±25 %, timeout 60 s.
- Lệnh: `day24 mock-server [--fault-rate F]`, rồi `day24 run --note "..."`, `day24 validate`,
  `day24 package`, `day24 verify --mssv 2A202603783`.
- Ngân sách: 416 lời gọi logic cho 100 case ở `fault=0` (4,16 lời gọi/case), 5–20 s mỗi lần chạy.
