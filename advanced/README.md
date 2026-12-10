# Bài nâng cao (bonus)

Cài thêm: `python -m pip install -e ".[dev,advanced]"`. Mọi lệnh chạy từ thư mục gốc repo.

```powershell
.\.venv\Scripts\pytest.exe -q advanced/tests      # 8 test: 4 MCP Apps + 4 AG-UI
```

## Bài 1 · MCP Apps: `case-review`

| File | Vai trò |
|---|---|
| `case_review.py` | MCP server `case-review`. `review_case(case_id)` gắn `ui://case-review/review.html`; `flag_case` có `visibility=["app"]`; `list_cases`, `list_flagged` cho model |
| `review.html` | View HTML tự chứa: `ui/initialize` → `ui/notifications/initialized` → nhận `tool-input` / `tool-result` → `tools/call flag_case`; gửi `size-changed`. Chỉ nhận message từ `window.parent`, render bằng `textContent` |
| `review_host.py` | Host demo tối giản: iframe `sandbox="allow-scripts"`, chuyển JSON-RPC `postMessage` sang server qua MCP client in-process; chỉ cho View gọi `review_case` và `flag_case` |
| `tests/test_case_review.py` | Test bằng `mcp.Client` in-process |

- Chỉ **đọc** `outputs/` và `traces/trace.jsonl`; không gọi Evidence Gateway, không tạo ref `ev_...`.
- `case_id` kiểm bằng `CASE_ID_PATTERN` trước khi mở file (chặn `../secrets`); `reason_code` theo
  `^[A-Z][A-Z0-9_]{2,79}$`.
- `review_case` liệt kê mỗi `evidence_ref` cùng agent đã `tool_result_consumed` nó, và trả
  `unlinked_refs` cho ref không có liên kết trong trace của chính case đó.
- `flag_case` ghi `review/flags.jsonl`, idempotent theo `(case_id, reason_code)`, không sửa `outputs/`.

Chạy demo (cần đã có `outputs/` từ `day24 run`):

```powershell
.\.venv\Scripts\python.exe advanced/review_host.py     # mở http://127.0.0.1:8100/?case=L3A_MOCK_021
.\.venv\Scripts\python.exe advanced/case_review.py     # hoặc chạy server qua stdio cho một host MCP Apps khác
```

Ảnh: [mcp-apps-review.jpg](screenshots/mcp-apps-review.jpg) (case 094 có `data_conflicts`),
[mcp-apps-flag.png](screenshots/mcp-apps-flag.png) (đánh dấu case 021 qua `tools/call`).

## Bài 2 · AG-UI: timeline điều tra và chat

| File | Vai trò |
|---|---|
| `agui_app.py` | Backend: `POST /agent` nhận `RunAgentInput`, chạy chính `solve_case` và trả SSE |
| `agui.html` | Frontend hai khung: tự parse SSE từ `fetch` (`ReadableStream`), tự áp JSON Patch |
| `tests/test_agui.py` | Thứ tự sự kiện, replay state, chat tiếp trong cùng `threadId`, solver lỗi → `RUN_ERROR` |

- `ObservingSource` bọc nguồn MCP **bên trong** `ResilientGateway`, nên mỗi lần thử tới server là
  một chuỗi `TOOL_CALL_START → ARGS → END → RESULT`; lần thử bị 503 hiện thành tool call lỗi, rồi
  một tool call mới cho lần retry. `TOOL_CALL_RESULT` chỉ mang `evidence_ref`, `domain`, `found`.
- `ObservingTrace` ghi trace demo ra `traces/agui-trace.jsonl` (không trộn vào trace nộp bài) và đẩy
  `STEP_STARTED` / `STEP_FINISHED` (theo `task_assigned` / `handoff` / `verification_completed`) cùng
  `STATE_DELTA add /timeline/-`.
- Kết thúc: `STATE_DELTA replace /output` và `/status = done`, một tin nhắn tóm tắt, `RUN_FINISHED`.
  Solver lỗi (kể cả `NotImplementedError`) thành `RUN_ERROR`; client ngắt kết nối thì task điều tra
  bị huỷ.
- Chat chỉ trả lời từ output đã có của `threadId` đó (luật từ khoá, không dùng LLM).

Chạy demo:

```powershell
.\.venv\Scripts\day24.exe mock-server --fault-rate 0.05     # terminal 1
.\.venv\Scripts\python.exe advanced/agui_app.py               # terminal 2, mở http://127.0.0.1:8200/
```

Ảnh: [agui-timeline-chat.jpg](screenshots/agui-timeline-chat.jpg): case 014 ở `fault=0.05`, hai lần
`get_order_items` bị 503 được retry rồi hoàn tất; chat hỏi tiếp "hoàn bao nhiêu?", "bằng chứng nào?".
