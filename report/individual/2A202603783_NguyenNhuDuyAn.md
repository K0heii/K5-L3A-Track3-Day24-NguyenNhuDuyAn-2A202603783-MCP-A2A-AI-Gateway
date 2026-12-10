# Báo cáo Day 24 · Track 3 · Nguyễn Như Duy An · 2A202603783

Fork: https://github.com/K0heii/K5-L3A-Track3-Day24-NguyenNhuDuyAn-2A202603783-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit>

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

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

<điền>

## 6. Bonus (nếu làm)

<điền>
