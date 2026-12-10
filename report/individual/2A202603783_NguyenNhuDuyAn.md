# Báo cáo Day 24 · Track 3 · Nguyễn Như Duy An · 2A202603783

Fork: https://github.com/K0heii/K5-L3A-Track3-Day24-NguyenNhuDuyAn-2A202603783-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `3cac347` (2026-12-10 20:43 +07, tức 13:43:18Z), trước lần chạy `fault=0` đầu tiên lúc 13:43:39Z trong `results/runs.csv`.

Cơ sở: lần chạy `dev` ở `fault=0` cho `requests = 416` lời gọi logic cho 100 case (4,16 lời
gọi/case). `RetryPolicy` cho tối đa 3 lần thử mỗi lời gọi. Với xác suất lỗi tiêm `p` độc lập mỗi
lần gọi server: số retry kỳ vọng mỗi lời gọi ≈ `p + p²`, xác suất một lời gọi hỏng cả 3 lần = `p³`,
và một lời gọi hỏng làm cả case rơi về fallback (vì `solve_case` dùng `gateway.call`).

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm: `server_calls = requests = 416`, không retry, không fallback. |
| `fault=0.05` | ≈ 22 (khoảng 10–35) | 0 | 416 × (0,05 + 0,0025) ≈ 22 retry. Xác suất hỏng cả 3 lần = 0,05³ = 0,000125, × 416 ≈ 0,05 lời gọi → gần như chắc chắn 0 fallback: retry che hết lỗi. |
| `fault=0.2` | ≈ 100 (khoảng 80–120) | ≈ 3 (khoảng 1–6) | 416 × (0,2 + 0,04) ≈ 100 retry. 0,2³ = 0,008, × 416 ≈ 3,3 lời gọi hỏng hẳn → khoảng 3 case fallback. `requests` sẽ nhỏ hơn 416 một chút vì case hỏng giữa chừng không gọi các tool sau; `server_calls ≈ requests + retries`. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- `fault=0`: đúng (0 retry, 0 fallback, `server_calls = requests = 416`).
- `fault=0.05`: khớp: dự đoán ≈ 22 retry, đo được 22 retry; dự đoán 0 fallback, đo được 0. Mức này là trung bình 0,053 retry cho mỗi lời gọi logic.
- `fault=0.2`: retry đo được 90, thấp hơn dự đoán ≈ 100 khoảng 10 % nhưng vẫn trong khoảng
  80–120. 90/416 = 0,216 retry mỗi lời gọi so với kỳ vọng 0,24: chênh lệch này là dao động ngẫu
  nhiên của lỗi tiêm (độ lệch chuẩn của số retry ở 416 lời gọi vào khoảng ±10). Fallback đo được 2,
  dự đoán ≈ 3,3: cũng nằm trong khoảng 1–6 đã ghi.
- Chỗ sai: tôi dự đoán `requests` ở `fault=0.2` sẽ nhỏ hơn 416, nhưng đo được đúng 416. Lý
  do: cả 2 lời gọi hỏng hẳn đều là `get_policy`, mà trong luồng của tôi policy-agent là agent gọi
  tool **cuối cùng** của case. Khi nó hỏng thì case không còn lời gọi nào phía sau để bị bỏ, nên số
  lời gọi logic không giảm. Nếu lời gọi hỏng là `get_order` (lời gọi đầu tiên) thì case đó sẽ mất
  3–4 lời gọi và `requests` sẽ < 416.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`). Cả 3 lần chạy và lần `final` cùng `workflow_sha = 9d61b0efa075`.

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | 9d61b0efa075 | 416 | 416 | 0 | 0 | 0 |
| `fault=0.05` | 9d61b0efa075 | 416 | 438 | 22 | 0 | 0 |
| `fault=0.2` | 9d61b0efa075 | 416 | 506 | 90 | 2 | 2 |

Lần chạy được chấm là `final` (server không lỗi): 416 requests, 416 server_calls, 0 retry, 0
fallback.

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? Ở `fault=0.05`, retry che hết: 22 lần gọi server bị lỗi
  503 thì cả 22 đều được retry thành công, `failures = 0`, `fallback_cases = 0`. Ở `fault=0.2`,
  retry che được 90 trên 92 lần gọi lỗi (97,8 %): 2 lời gọi `get_policy` lỗi cả 3 lần liên tiếp
  (xác suất 0,2³ = 0,8 % mỗi lời gọi), nên bắt đầu có fallback (2 case). Với 3 lần thử, retry đủ cho
  `fault=0.05` (số lời gọi hỏng hẳn kỳ vọng 416 × 0,000125 ≈ 0,05) nhưng không đủ cho `fault=0.2`
  (kỳ vọng ≈ 3,3).
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? `requests` đếm lời gọi
  logic của agent; `server_calls` đếm mọi lần thử thực sự tới server, kể cả lần retry. Vì vậy
  `server_calls = requests + retries`: ở `fault=0.05` là 416 + 22 = 438 (lớn hơn 5,3 %), ở
  `fault=0.2` là 416 + 90 = 506 (lớn hơn 21,6 %). Số lần gọi server bị lỗi ở `fault=0.2` là
  90 retry + 2 lần thử cuối hỏng = 92 trên 506 lần gọi = 18,2 %, khớp `fault-rate` 0,2. Ở
  `fault=0`, `server_calls = requests = 416` vì không có retry; `cache_hits = 0` vì mỗi agent gọi
  mỗi `(case_id, tool, args)` đúng một lần.
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case?
  `L3A_MOCK_056` và `L3A_MOCK_090`, cả hai hỏng ở `get_policy(topic="refund_sla")` sau 3 lần thử.
  Ở lần `final` (`fault=0`) hai case này là `refund_pending`, `no_action`, confidence 0,95. Ở
  `fault=0.2` chúng thành `insufficient_evidence`, `needs_investigation`, confidence 0,2, không
  trích `evidence_ref` nào, hành động `ESCALATE_TO_MANUAL_REVIEW`. Tiền hoàn trùng hợp vẫn là 0 BRL,
  nhưng `primary_issue` sai và thiếu evidence bắt buộc, nên nếu nộp lần chạy đó thì 2 case này gần
  như mất điểm. Vì vậy bài nộp dùng lần chạy `final` ở `fault=0`.

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Trên 11 kịch bản: naive crash 8, OK 3; resilient OK 7, fallback an toàn 4, crash 0.

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- `server_503_twice`: naive crash ngay ở lời gọi đầu (1 call) vì lỗi
  `503 service unavailable` đi thẳng lên. Resilient hoàn tất với 4 call, 2 retry: `classify()` thấy
  marker `"503"`/`"unavailable"` trong `TRANSIENT_MARKERS` nên xếp `ErrorKind.TRANSIENT`, và
  `_call_with_retry` thử lại tối đa `RetryPolicy.max_attempts = 3` lần với backoff mũ có jitter
  (`delay()`: 0,5 s rồi 1 s, ±25 %). Đây cũng là cơ chế đã che 22/22 lỗi ở `fault=0.05` mục 1.
- `duplicate_calls`: naive gửi 5 call lên server cho cùng một yêu cầu logic (mỗi call tạo thêm một
  dòng audit và một `evidence_ref` mới). Resilient chỉ gửi 2 call, 3 lời gọi được khử trùng:
  `idempotency_key(case_id, tool, args)` trả lại kết quả đã cache (`_results`) hoặc nhập vào lời gọi
  đang chạy (`_inflight`, `inflight_joins`), nên cùng `(case_id, tool, args)` nhận cùng evidence.

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence. Ref
lấy từ lần chạy `final` (có trong `submission/submission.zip`).

### 3.1 Một case `insufficient_evidence`

`L3A_MOCK_007`. Khách nói: "I paid for order 17730abf... and never heard back. What happened?"

- Coordinator giao `LOOKUP_ORDER` cho order-agent. Order-agent gọi `get_order` và nhận evidence
  `ev_MOCK_z-IVhsk7pEJBIr4-ZDDaUnlcvIx2J1SV` với `data.found = false` (warning
  "entity not found in source system"). Handoff `ORDER_NOT_FOUND`.
- Coordinator dừng ở đây, không gọi `get_payments`: không có đơn thì không có căn cứ nào để kiểm lời
  "I paid". Kết luận `insufficient_evidence`, `needs_investigation`, confidence 0,4, 0 BRL, bên chịu
  trách nhiệm `unknown`, hành động `ESCALATE_TO_MANUAL_REVIEW`. Verifier `PASS`.
- Vì sao không phải `unsupported_claim`: `unsupported_claim` cần evidence **có dữ liệu** nói ngược
  lời khách (ví dụ tracking cho thấy đã giao đúng hạn). Ở đây evidence duy nhất là bằng chứng của
  sự vắng mặt: hệ thống không có đơn này, nên không khẳng định được khách đúng hay sai. Ref
  `found=false` vẫn được trích vì chính nó chứng minh việc thiếu dữ liệu. 9 case "I paid / payment
  is wrong" cùng mẫu (007, 019, 027, 028, 031, 036, 042, 061, 079) đều đi đúng nhánh này.

### 3.2 Một case có `data_conflicts`

`L3A_MOCK_021`. Khách nói: "arrived 22 days late. I want compensation."

- Order-agent: `get_order` (`ev_MOCK_ooT7z_VSLTe4CnawUnM9TwHYP1vGWL7_`) cho
  `order_delivered_customer_date = 2018-01-08 17:35`, hẹn `2017-12-18`; `get_order_items`
  (`ev_MOCK_0XARnQD-N8m-sCxgQeuB8WcZTs7_0VOV`) cho `shipping_limit_date = 2017-12-04 03:31:44`,
  phí ship 14,10.
- Shipment-agent: `get_shipment` (`ev_MOCK_JiaUBMR--2gJujurIPR5Q5kjR8H97rdA`) cho
  `delivered_at = 2018-01-09 19:35:24`, khác ngày giao trong order → xung đột nguồn.
- Policy-agent: `get_policy("data_sources")` (`ev_MOCK_7p3F97_FHkOW6fZplZFMrHosdubc1KfR`): "Carrier
  tracking (shipment) is authoritative". Ghi `data_conflicts`: field `delivery_date`, sources
  `order`/`shipment`, `selected_source = shipment`, `CARRIER_TRACKING_AUTHORITATIVE`.
- Theo shipment, giao ngày 2018-01-09, sau ngày hẹn 2017-12-18 là 22 ngày lịch (khớp lời khách,
  nhưng kết luận dựa vào tracking chứ không vào lời khách). Bàn giao cho hãng lúc
  `2017-11-29 18:59:01`, trước `shipping_limit_date` → không phải lỗi seller.
- `get_policy("late_delivery")` (`ev_MOCK_rWzXR_9_EJD_R8wHI3fOJczS74CUalEv`) → hoàn toàn bộ phí ship.
  Kết luận `late_delivery_logistics`, `action_required`, confidence 0,95, hoàn 14,10 BRL trên
  `order_id`, bên chịu trách nhiệm `logistics_provider` `carrier_loggi`. Verifier `PASS`.
- Ở case này hai nguồn cho cùng kết luận "trễ", nên xung đột không đổi `primary_issue`; nó chỉ đổi
  số ngày trễ (21 so với 22). Tổng cộng 6 case có xung đột (021, 022, 046, 063, 092, 094), cả 6 đều
  lấy shipment.

### 3.3 Một case bạn làm sai hoặc không chắc

`L3A_MOCK_005`. Khách nói: "item out of stock and I was charged anyway."

- `get_order` (`ev_MOCK_ILb8DJkAvC_JzPMFJCIvutR0oAqyL1xh`): `order_status = unavailable`;
  `get_order_items` (`ev_MOCK_YmOTyNhvZk5uHzIRIG8SHVRyoBvKCqMh`): `items: []`; `get_payments`
  (`ev_MOCK_WgzJbNOftEKcFfTb0F5OpLMNhEMYA06J`): một capture 245,66; `get_refunds`: rỗng (dùng để loại
  trừ nhánh refund, không trích); `get_policy("refund")` (`ev_MOCK_0p9mgMo-ZBBtu5aIe5oYUdyUZMo0cYCe`):
  hoàn toàn bộ số đã capture, dòng hoàn trên `order_id`.
- Kết luận `unavailable_order_paid`, `action_required`, confidence 0,95, hoàn 245,66 BRL.
- Phần **không chắc**: bên chịu trách nhiệm. Policy không nói ai chịu trách nhiệm khi hàng hết.
  Về nghiệp vụ có thể là seller (không giữ được tồn kho), nhưng `items: []` nên không có
  `seller_id`, và gắn `seller` với `party_id = null` sẽ vi phạm invariant của verifier "bên seller phải
  nằm trong `seller_ids`". Tôi chọn `platform` (bên giữ tiền và phải hoàn). Cùng lựa chọn này áp cho 9
  case `unavailable_order_paid` và 10 case `canceled_order_paid`, nên nếu đáp án là `seller` thì
  phần trách nhiệm của 19 case bị trừ. Tương tự, `refund_pending` tôi chọn `platform` và
  `no_action` kèm hành động `INFORM_CUSTOMER_REFUND_DATE`; `valid_split_payment` và
  `unsupported_claim` tôi để `responsible_parties` rỗng.
- Sẽ sửa thế nào: hỏi thêm chính sách trách nhiệm (một topic policy riêng), hoặc gọi `get_seller`
  khi có item. Nếu điểm semantic công khai của scorer thấp bất thường so với các thành phần khác,
  nhóm 19 case này là chỗ đầu tiên tôi sẽ đổi sang `seller` (cho đơn có item) rồi chạy lại.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Mỗi case có đúng một tình huống sạch (100 case chia đều 9–10 case cho 11 loại), nên bộ luật tất định cho confidence 0,95 là hợp lý ở đây. Dữ liệu thật có thể chồng nhiều vấn đề trên một đơn (vừa trễ vừa thu thừa), khi đó luật "một `primary_issue`" của tôi sẽ bỏ sót vấn đề thứ hai. |
| Lời khiếu nại sinh từ mẫu câu | Hai regex (`PAYMENT_HINT`, `DELIVERY_HINT`) đủ để định tuyến 100/100 case vì 100 lời khiếu nại chỉ dùng 18 mẫu câu tiếng Anh (chỉ khác mã đơn, số tiền, số ngày). Tin nhắn thật (tiếng Bồ Đào Nha, nhiều ý, sai chính tả) sẽ làm định tuyến sai, cần LLM qua `llm_gateway.py` kèm rule fallback. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi là 503 độc lập, đều theo xác suất, nên công thức `p + p²` dự đoán đúng 22 retry ở `fault=0.05`. Lỗi thật thường đến theo cụm (một dịch vụ chết vài phút), khi đó 3 lần thử với tổng backoff ≈ 1,5 s sẽ hỏng hàng loạt case liên tiếp chứ không phải 2/100 như ở `fault=0.2`. |
| Chấm bằng scorer so với đáp án có sẵn | Phần trách nhiệm, mã hành động và tên `field` của xung đột không có trong policy, tôi phải tự chọn (ví dụ `platform` ở mục 3.3), nên điểm semantic phụ thuộc vào việc lựa chọn đó trùng đáp án. Đáp án ẩn cũng không đánh giá được chất lượng trả lời khách như nhân viên chăm sóc khách hàng thật. |

## 5. Ghi nhận hỗ trợ

- AI: Claude Code (model Claude Opus 5.5) để đọc repo, gợi ý viết khung
  `workflow.py` theo đặc tả trong `docs/GUIDE.md`, soạn `ARCHITECTURE.md`, bản nháp báo cáo này và code bonus trong `advanced/`.
  Tôi đã đọc lại, chạy và đối chiếu từng luật với `get_policy` và với số liệu trong
  `results/runs.csv`.
- Tài liệu: `README.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`,
  `RUBRIC.md`, `contracts/schemas/l3a-output-v2.schema.json`, `contracts/scoring/scoring-policy-v2.json`.

## 6. Bonus (nếu làm)

Cả hai bài, code trong `advanced/` (cách chạy: [advanced/README.md](../../advanced/README.md)).
Test: `pytest -q advanced/tests` → 8 passed (4 MCP Apps, 4 AG-UI); cùng với `tests/` là 73 passed.

**Bài 1 · MCP Apps (`advanced/case_review.py`, `review.html`, `review_host.py`).** Server
`case-review` chỉ đọc `outputs/` và `traces/`. Test in-process (`mcp.Client`) kiểm: `review_case` có
`_meta.ui.resourceUri`, `flag_case` có `visibility=["app"]`; resource trả MIME
`text/html;profile=mcp-app`; một ref trong output không có `tool_result_consumed` (hoặc chỉ có ở case
khác) được báo trong `unlinked_refs`; `../secrets`, `..\secrets` bị từ chối; gọi `flag_case` hai lần
cùng `(case_id, reason_code)` chỉ tạo 1 dòng và `outputs/` không đổi. Demo trên host tối giản: duyệt
3 case (007, 021, 094), đánh dấu 1 case (021, `LOW_CONFIDENCE`) qua `tools/call` từ iframe.

![MCP Apps review case 094](../../advanced/screenshots/mcp-apps-review.jpg)

![Đánh dấu case 021](../../advanced/screenshots/mcp-apps-flag.png)

**Bài 2 · AG-UI (`advanced/agui_app.py`, `agui.html`).** Backend chạy chính `solve_case`; mỗi lần thử
tới MCP server là một chuỗi `TOOL_CALL_*`, mỗi `task_assigned`/`handoff` là `STEP_*`, mỗi trace event
là `STATE_DELTA`. Test kiểm: `RUN_STARTED` đầu, đúng một `RUN_FINISHED`/`RUN_ERROR` cuối, mỗi
`toolCallId` đủ 4 event, `STEP_*` khớp tên; replay snapshot + delta cho `status="done"`, đúng
`case_id` và đủ 5 loại event bắt buộc; câu hỏi tiếp trong cùng `threadId` trả "56.47" từ output
(thread khác không có output); solver ném `NotImplementedError` thì kết thúc bằng `RUN_ERROR`. Demo
với `day24 mock-server --fault-rate 0.05`: case 014 có 2 lần `get_order_items` lỗi 503, được retry
và vẫn hoàn tất (`refund_pending`, 7 tool call cho 5 lời gọi logic).

![AG-UI timeline và chat](../../advanced/screenshots/agui-timeline-chat.jpg)
