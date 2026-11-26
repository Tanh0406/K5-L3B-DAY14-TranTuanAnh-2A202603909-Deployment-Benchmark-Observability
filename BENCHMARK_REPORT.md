# Benchmark & Observability Report — Day 14

**Họ tên:** Trần Tuấn Anh
**Ngày chạy:** 2026-11-26
**Môi trường:** Windows 10 Pro, 12 CPU logic. Bước 1 (develop) chạy bằng Python 3.13.1 trên Windows. Bước 2 (production) chạy trên Docker Desktop 4.100.1 (Engine 29.9.3, VM 12 CPU / 8 GB RAM), mỗi agent giới hạn `cpus: 0.5`, `memory: 256M` theo compose.

Nguồn số liệu: [reports/](reports/) (JSON của `load_test.py` và `run_eval.py`), [benchmark-results/](benchmark-results/) (CSV của Locust), ảnh trong [screenshots/](screenshots/). Số trong file này được chép thẳng từ các file đó.

---

## 1. SLO của agent

| SLI | SLO | Lý do chọn ngưỡng này |
|---|---|---|
| p95 latency `/ask` | < 500 ms | Mock LLM mất 120–180 ms + ~0.2 ms/token, cộng retrieval ~20 ms → một request bình thường ~200 ms. 500 ms chừa khoảng 2.5 lần cho jitter và hàng đợi khi có tải, vẫn đủ nhanh cho chat. Đặt theo p95 vì ~3% request bị chậm thêm 1.5 s (tail) là hành vi cố hữu của upstream, p99 sẽ luôn vượt; p95 bắt được khi nhóm chậm lớn dần (xem 2.2). Alert ở production lỏng hơn (p95 > 1 s trong 2 phút) để tránh báo động giả |
| Error rate `/ask` | < 2 % | Upstream mock lỗi ~1% (`MOCK_ERROR_RATE=0.01`); 2% cho error budget gấp đôi mức nền. Alert đặt ở 5% trong 1 phút để chỉ báo khi sự cố rõ rệt và kéo dài |
| Accuracy trên golden dataset | ≥ 85 % (CI), mục tiêu release 100 % | 23 câu → 85% nghĩa là sai tối đa 3 câu. Job CI chặn merge dưới 85% **hoặc** có bất kỳ regression nào so với baseline; bản release hiện tại đạt 23/23 |

---

## 2. Benchmark hiệu năng (develop, `load_test.py`)

### 2.1 Concurrency vs latency (agent v2)

Lệnh: `python load_test.py --url http://localhost:8002 --requests 300 --concurrency $c --out reports/load_v2_c$c.json`

| Concurrency | RPS | p50 (ms) | p95 (ms) | p99 (ms) | Error rate | SLO (p95 ≤ 500, err ≤ 2%) |
|---|---|---|---|---|---|---|
| 1 | 3.87 | 201.0 | 229.7 | 1715.1 | 1.00 % | ✅ PASS |
| 10 | 32.02 | 204.5 | 1667.9 | 1717.9 | 1.33 % | ❌ FAIL (p95) |
| 50 | 97.28 | 204.7 | 540.7 | 1703.2 | 1.33 % | ❌ FAIL (p95) |
| 100 | 63.23 | 640.3 | 3210.0 | 3648.7 | 0.67 % | ❌ FAIL (p95) |

**Nhận xét:** RPS tăng gần tuyến tính từ 1 → 10 (3.87 → 32.02, ×8.3) và vẫn tăng tới 50 (97.28), vì mỗi request chủ yếu là `await asyncio.sleep` (chờ LLM). Một tiến trình asyncio phục vụ được nhiều request chờ cùng lúc, nên RPS ≈ concurrency / latency ≈ 50 / 0.2 s ≈ 250 req/s về lý thuyết. Thực tế chỉ được 97 req/s, và tới 100 thì **RPS giảm xuống 63.23** trong khi p50 tăng từ ~205 lên 640 ms, p95 lên 3.2 s. Lý do: agent chạy 1 process uvicorn (1 core). Ở concurrency cao, phần CPU (parse JSON, Pydantic, Prometheus, log JSON) và cả load generator cùng chạy trên một máy trở thành nút thắt, request phải xếp hàng chờ event loop. Thêm request song song lúc này chỉ làm tăng hàng đợi (latency), không tăng throughput.

Riêng mức 10 có p95 = 1667.9 ms do ngẫu nhiên: với 300 request và `MOCK_SLOW_RATE=0.03`, số request chậm dao động quanh 9; lần chạy này rơi vào trên 5% nên p95 bị kéo lên nhóm chậm (p90 vẫn chỉ 230.6 ms). Điều này cho thấy với mẫu nhỏ, p95 nằm sát ranh giới tail rất nhạy, cần chạy nhiều lần hoặc nhiều request hơn trước khi kết luận.

### 2.2 Tail latency

Lệnh: bật lại v2 với từng `MOCK_SLOW_RATE`, `python load_test.py --url http://localhost:8002 --requests 300 --concurrency 20 --out reports/load_v2_slow_<rate>.json`

| `MOCK_SLOW_RATE` | avg (ms) | p95 (ms) | p99 (ms) |
|---|---|---|---|
| 0 | 215.1 | 448.5 | 483.8 |
| 0.03 (mặc định) | 254.2 | 474.9 | 1698.7 |
| 0.1 | 360.8 | 1708.1 | 1725.6 |

**Nhận xét:**
- Từ 0 → 0.03: avg chỉ tăng **+39 ms** (+18%), p95 gần như không đổi, nhưng **p99 tăng vọt từ 484 lên 1699 ms** (×3.5). 3% request chậm nằm hoàn toàn trên ngưỡng p97, nên chỉ p99 thấy chúng.
- Từ 0.03 → 0.1: khi >5% request chậm thì **p95 cũng nhảy lên 1708 ms**, trong khi avg mới lên 361 ms, vẫn trông "ổn" so với SLO 500 ms.
- Chỉ số nhạy nhất với request chậm là **p99** (rồi tới p95 khi tỉ lệ chậm vượt 5%). Average pha loãng 1.5 s của số ít request chậm vào hàng trăm request nhanh, nên che giấu đúng nhóm người dùng đang chịu trải nghiệm tệ nhất. SLO theo average sẽ báo "đạt" ngay cả khi 10% người dùng chờ gần 2 giây; SLO theo p95/p99 thì không.

---

## 3. Benchmark chất lượng (develop, `eval/run_eval.py`)

Lệnh: `run_eval.py --url :8001 --out reports/eval_v1.json`; `run_eval.py --url :8002 --out reports/eval_v2.json --baseline reports/eval_v1.json`; sau khi sửa KB: `run_eval.py --url :8002 --min-accuracy 1.0 --baseline reports/eval_v2.json --out reports/eval_v2_fixed.json`

| Chỉ số | Agent v1 | Agent v2 | Agent v2 (sau khi sửa KB) |
|---|---|---|---|
| Accuracy | 4.3 % (1/23) | 91.3 % (21/23) | **100 % (23/23)** |
| Avg tokens / câu | 57.2 | 109.3 | 116.4 |
| Tổng cost (USD) | 0.000405 | 0.000764 | 0.000814 |
| Cost / câu đúng (USD) | 0.00040515 | 0.00003639 | 0.00003540 |
| Quality gate | FAIL (accuracy < 80%) | PASS (≥ 80%, 0 regression so với v1) | PASS (≥ 100%, 0 regression so với v2) |

**Những câu v2 trả lời sai ban đầu và cách bạn sửa:**

| ID | Keyword bị thiếu | Bạn đã sửa gì |
|---|---|---|
| scaling-03 | `cpu`, `memory`, `custom metrics` | Câu hỏi về Kubernetes HPA không khớp từ khoá nào trong KB → v2 trả câu generic. Thêm entry `(["hpa", "kubernetes", "autoscal"], "Kubernetes HPA ... dựa trên mức dùng CPU, memory hoặc custom metrics ...")` vào cuối `KNOWLEDGE_BASE` |
| security-02 | `token`, `hết hạn`, `chữ ký` | Không có tài liệu nào về JWT. Thêm entry `(["jwt"], "API key là chuỗi bí mật cố định, không tự hết hạn ... JWT là token có chữ ký số ... thời điểm hết hạn (exp) ...")` |

Trước khi thêm, tôi kiểm tra các từ khoá mới (`hpa`, `kubernetes`, `autoscal`, `jwt`) chỉ xuất hiện trong đúng 2 câu này của golden dataset, nên không câu nào khác bị "cướp" tài liệu. Kết quả: `Câu được cải thiện: 2`, `Câu bị regression: 0`. Không sửa `golden_dataset.jsonl`. Bản sửa được chép sang cả `production/utils/mock_llm.py`.

Quality gate trong CI: [.github/workflows/eval.yml](.github/workflows/eval.yml). Mỗi PR đụng vào `benchmark-observability/**` sẽ bật agent v2 (`MOCK_ERROR_RATE=0`) rồi chạy `run_eval.py --min-accuracy 0.85 --baseline reports/eval_v2_fixed.json`. `run_eval.py` gọi `SystemExit(1)` khi accuracy dưới ngưỡng hoặc có regression → step fail → job fail. Đặt job `quality-gate / eval` làm *required status check* trong branch protection của `main` thì PR không merge được. Đã kiểm chứng exit code: chạy eval v1 với `--baseline reports/eval_v2.json` → `Câu bị regression: 20`, `Quality gate ... ❌ FAIL`, **exit=1**; eval v2 sau khi sửa → **exit=0**.

**Nhận xét về trade-off chất lượng / chi phí / latency giữa v1 và v2:** v2 thêm bước retrieval nên prompt dài gần gấp đôi (109.3 so với 57.2 token/câu) và tổng cost gấp ~1.9 lần (0.000764 so với 0.000405 USD). Đổi lại accuracy tăng từ 4.3% lên 91.3%, nên **cost trên mỗi câu đúng rẻ hơn ~11 lần** (0.0000364 so với 0.000405 USD). So "cost/câu" thì v1 rẻ hơn, nhưng gần như mọi câu của v1 là vô dụng; "cost/câu đúng" mới phản ánh tiền bỏ ra cho giá trị thật. Về latency, retrieval chỉ thêm ~20 ms (p50 eval 180 → 215 ms) cộng ~0.2 ms/token prompt, nhỏ so với latency LLM. Sửa KB tăng thêm 7 token/câu (+6.5% cost) để lấy 2 câu đúng, cost/câu đúng vẫn giảm. (p95 của eval nhảy giữa các lần chạy, 1706.8 rồi 244.6 ms, chỉ là do có hay không trúng request chậm ngẫu nhiên; 23 câu quá ít để đo latency.)

---

## 4. Observability stack (production)

Bật bằng `docker compose -p k5-day14-observability up -d --build`, tạo tải bằng Locust headless 30 user (ramp 5/s).

> Lưu ý sửa lỗi: lần đầu bật stack, agent restart liên tục với `ModuleNotFoundError: No module named 'uvicorn'`. Nguyên nhân: `production/Dockerfile` cài `pip install --user` rồi copy sang `/home/agent/.local`, nhưng user `agent` có home là `/app` nên Python tìm package ở `/app/.local`. Tôi thêm `ENV PYTHONUSERBASE=/home/agent/.local` (đúng như cảnh báo ở CODE_LAB Part 6 Step 8) rồi build lại.

### 4.1 Screenshot

- [x] Dashboard Grafana khi đang có tải: [screenshots/grafana-dashboard.png](screenshots/grafana-dashboard.png). Lúc chụp: Traffic 15.8 req/s, Error rate 1.64%, Latency p95 291.75 ms, Saturation 3, Instances up 2, LLM cost (1h) $0.0589
- [x] Một trace chậm trong Jaeger: [screenshots/jaeger-slow-trace.png](screenshots/jaeger-slow-trace.png)
- [x] Một trace lỗi trong Jaeger (có event `exception`): [screenshots/jaeger-error-trace.png](screenshots/jaeger-error-trace.png)
- [x] Trang Alerts của Prometheus với **2 alert cùng firing** (`AgentHighErrorRate` + `LLMCostBurnRateHigh`): [screenshots/prometheus-alert-firing.png](screenshots/prometheus-alert-firing.png)
- Thêm: dashboard lúc thí nghiệm A+C đang chạy: [screenshots/grafana-chaos-AC.png](screenshots/grafana-chaos-AC.png)

**Trả lời Exercise 7.4** (query Prometheus lúc 16:11:14, sau ~1.5 phút tải 30 user, 2 instance):

```text
p50 /ask (s)           0.1725
avg /ask (s)           0.2216
p95 /ask (s)           0.2907
p99 /ask (s)           1.7846
req/s theo instance    [('172.18.0.7:8000', 9.4182), ('172.18.0.6:8000', 9.3818)]
error rate             0.0126
tokens/s theo type     [('input', 1464.0909), ('output', 778.4727)]
cost USD/giờ           0.6171
```

1. **p95 ≈ 291 ms, avg ≈ 222 ms.** Khoảng cách avg ↔ p95 nhỏ (~70 ms) cho thấy 95% request khá đồng đều quanh 170–290 ms. Nhưng p99 = 1.78 s: ~3% request chậm bất thường nằm trên p95 nên avg và p95 đều không thấy rõ, chỉ p99 lộ ra. Avg cao hơn p50 (222 so với 173 ms) chính là do nhóm chậm đó kéo lên.
2. **Nginx chia đều:** panel "Requests/s theo instance" cho 9.42 và 9.38 req/s (lệch < 0.5%), đúng kiểu round-robin.
3. **Input tokens/s (1464) > output tokens/s (778):** input = system prompt + **tài liệu retrieve được (context RAG)** + câu hỏi, dài hơn nhiều so với câu trả lời. Mock trả lời bằng đúng một đoạn tài liệu nên output ngắn hơn prompt. Vì vậy với RAG, chi phí input thường chiếm phần lớn token (dù giá/token output cao gấp 4 lần).
4. `curl http://localhost:8080/metrics` → **404**. Nginx có `location = /metrics { return 404; }`: metric chỉ dành cho Prometheus scrape trực tiếp agent trong mạng nội bộ Docker. Public `/metrics` sẽ lộ thông tin nội bộ (route, lưu lượng, model, chi phí, version) và cho phép bất kỳ ai scrape liên tục làm tốn tài nguyên.

### 4.2 Thí nghiệm "phá hệ thống"

Cách đo: Locust 30 user chạy suốt; đổi `.env` rồi `docker compose -p k5-day14-observability up -d agent`; một script poll `GET /api/v1/alerts` mỗi 5 giây, ghi thời điểm alert chuyển `pending`/`firing` tính từ lúc chạy lệnh (T0). Prometheus scrape/evaluate mỗi 5s nên sai số khoảng ±5–10s.

| # | Thay đổi | Alert nào firing | Thời gian từ lúc đổi → firing | Panel nào phản ánh rõ nhất |
|---|---|---|---|---|
| A | `MOCK_ERROR_RATE=0.2` | `AgentHighErrorRate` (giá trị ~0.20–0.215) | pending +31s, **firing +91s** | Error rate (stat chuyển đỏ), Requests/s theo status code (503 tăng), LLM calls theo kết quả (error) |
| B | `MOCK_SLOW_RATE=0.3` | `AgentHighLatencyP95` | pending +22s, **firing +142s** | Latency p50/p95/p99: lúc firing p50 = 197 ms nhưng p95 = 1.91 s, p99 = 1.98 s, avg = 607 ms |
| C | `LLM_MODEL=mock-llm-large` (làm khi A vẫn đang bật) | `LLMCostBurnRateHigh` (giá trị ~$17.6–18.5/giờ) | pending +28s, **firing +148s** | Cost burn rate tăng từ ~$0.62 lên ~$14.3/giờ (×23, gồm cả việc model large tốn ~16 lần/token và prompt dài); LLM latency p95 theo model; p95 /ask lên 651 ms |
| D | `docker pause k5-day14-observability-agent-1` | `AgentInstanceDown` (`up{instance="172.18.0.6:8000"} == 0`) | pending +15s, **firing +45s** | Instances up 2 → 1; Requests/s theo instance (instance bị pause rơi về 0, instance kia gánh ~11 req/s). Error rate của agent vẫn xanh (0.93%) dù Nginx trả **26 lần 504** trong 2 phút |
| E | `AGENT_VERSION=v1` | **Không có** (theo dõi 200s, cuối cùng `alerts = {}`) | — | Bảng "Phiên bản đang chạy" đổi sang v1; Tokens/s giảm 1464/778 → 674/369; Retrieval hit ratio mất dữ liệu; p95 thậm chí còn tốt hơn (198 ms) |

Ảnh [prometheus-alert-firing.png](screenshots/prometheus-alert-firing.png) chụp lúc A và C cùng firing (LLMCostBurnRateHigh active 2m55s, AgentHighErrorRate active 4m30s).

Vì sao lỗi 504 ở D không hiện trên metric agent: request bị Nginx giữ chờ instance đang pause tới `proxy_read_timeout 10s` rồi trả 504; agent bị pause không xử lý xong request nào nên không đếm được. Metric chỉ phản ánh những gì chính service đó thấy → cần thêm metric ở tầng LB hoặc synthetic check từ ngoài. Dùng `pause` thay vì `stop` vì container bị stop biến mất khỏi DNS, Prometheus coi như target không còn (không phải "down") nên không có alert.

**Thí nghiệm E không làm alert nào firing. Bạn sẽ phát hiện loại sự cố này trong production bằng cách nào?**

Đây là lỗi **chất lượng**, không phải lỗi hạ tầng: request vẫn 200, nhanh, rẻ hơn, nên 4 Golden Signals đều xanh. Cách phát hiện:
1. **Chặn trước khi deploy:** quality gate trong CI ([eval.yml](.github/workflows/eval.yml)). Bản v1 cho accuracy 4.3%, 20 regression, exit 1 → không merge được.
2. **Giám sát chất lượng sau deploy:** chạy eval golden dataset định kỳ (synthetic) vào production và xuất metric `eval_accuracy`, alert khi giảm; lấy mẫu traffic thật chấm bằng LLM-as-judge; theo dõi tín hiệu từ người dùng (thumbs down, hỏi lại, tỉ lệ "không biết").
3. **Metric proxy cho chất lượng:** alert trên `agent_info{version}` khác version mong đợi, retrieval hit ratio giảm đột ngột, hoặc tokens/câu giảm bất thường. Ở thí nghiệm E, cả ba đều đổi rõ rệt.

### 4.3 Debug bằng trace

Chọn trace chậm nhất trong 30 phút (Jaeger API v3, lọc `duration_min=1500ms`, 64 trace thoả):

- `trace_id`: `65c06a18d73ca7a72e8cd2e80979edbc`
- Tổng thời gian: 1766.8 ms
- Span chiếm nhiều thời gian nhất: `chat mock-llm-small` (1744.7 ms, 98.7%, `gen_ai.request.model=mock-llm-small`, `input_tokens=76`, `output_tokens=39`). Các span khác: `agent.run` 1763.5 ms (bao ngoài), `agent.retrieve_context` 18.6 ms (1.1%). → Chậm nằm ở upstream LLM, không phải code agent hay retrieval.
- Dòng log tương ứng (`docker compose -p k5-day14-observability logs agent | grep 65c06a18d73ca7a72e8cd2e80979edbc`):

```json
{"ts": "2026-11-26T09:10:33.937162+00:00", "level": "INFO", "service": "observable-agent", "instance": "7f13c1215b21", "event": "llm_call", "trace_id": "65c06a18d73ca7a72e8cd2e80979edbc", "span_id": "b32ffa8cb73079cb", "request_id": "0d18198cf04c", "model": "mock-llm-small", "agent_version": "v2", "input_tokens": 76, "output_tokens": 39, "cost_usd": 3.5e-05, "llm_ms": 1677.6}
{"ts": "2026-11-26T09:10:33.938256+00:00", "level": "INFO", "service": "observable-agent", "instance": "7f13c1215b21", "event": "http_request", "trace_id": "65c06a18d73ca7a72e8cd2e80979edbc", "span_id": "b32ffa8cb73079cb", "request_id": "0d18198cf04c", "method": "POST", "route": "/ask", "status": 200, "ms": 1765.3}
```

Trace lỗi (tag `error=true`, 28 trace): `trace_id` `87fd5f5f7999a2e7579e4a2dd1d280c4`, 106.0 ms, `POST /ask` 503. Span `chat mock-llm-small` 85.9 ms có `error.type=upstream_unavailable` và event `exception` (`exception.message: Upstream LLM error: 503 Service Unavailable (mock)`). Log tương ứng:

```json
{"ts": "2026-11-26T09:12:02.617290+00:00", "level": "INFO", "service": "observable-agent", "instance": "0438ee484da3", "event": "llm_error", "trace_id": "87fd5f5f7999a2e7579e4a2dd1d280c4", "span_id": "d4a8f002a9db321b", "request_id": "8043f73784a6", "error": "Upstream LLM error: 503 Service Unavailable (mock)"}
```

---

## 5. Benchmark scaling (production, Locust headless, 100 users, 2 phút)

Lệnh: `docker compose -p k5-day14-observability up -d --scale agent=N agent`, kiểm tra Nginx chia đều bằng 30 request (`X-Served-By`), rồi `docker compose -p k5-day14-observability run --rm --no-deps locust -f /mnt/locust/locustfile.py --host http://nginx --headless -u 100 -r 10 -t 2m --csv /mnt/results/scale_N`. Số liệu là dòng `/ask` trong `benchmark-results/scale_N_stats.csv`.

| Số instance | RPS | p50 (ms) | p95 (ms) | p99 (ms) | Failures |
|---|---|---|---|---|---|
| 1 | 59.74 | 190 | 240 | 1700 | 72 / 7140 (1.01 %) |
| 3 | 60.30 | 190 | 220 | 1700 | 78 / 7206 (1.08 %) |

(Dòng Aggregated, gồm cả `/health`: 65.71 so với 66.08 req/s, p95 230 so với 220 ms.)

> Ghi chú quy trình: lần chạy đầu, `docker compose run locust` (không có `--no-deps`) tự bật lại agent theo `replicas: 2` của compose, nên lần "1 instance" thực ra có 2 instance; ở lần "3 instance", Prometheus cho thấy instance thứ ba không nhận request nào. Tôi bỏ kết quả đó, chạy lại với `--no-deps` và xác nhận bằng Prometheus: scale 1 chỉ có `172.18.0.6` nhận ~62 req/s; scale 3 có 3 instance mỗi cái ~20.4–21.3 req/s.

**Giải thích kết quả:** Scale từ 1 lên 3 instance **gần như không đổi** RPS (59.74 so với 60.30) và p95 chỉ nhích từ 240 xuống 220 ms; p99 vẫn 1700 ms. Lý do:
1. **Tải bị giới hạn bởi người dùng, không phải bởi agent.** Locust là mô hình "đóng": 100 user, mỗi user nghỉ 0.5–2 s (trung bình 1.25 s) giữa các request. Thông lượng tối đa ≈ 100 / (1.25 + 0.21) ≈ 68 req/s, đúng bằng mức đo được ở cả hai cấu hình. Một instance đã phục vụ đủ 60 req/s mà chưa bão hoà (agent async, chủ yếu chờ LLM).
2. **Nút thắt latency là LLM upstream.** Panel LLM latency p95 giữ nguyên ~0.197–0.199 s trong suốt lần chạy 3 instance, và 3% request chậm 1.5 s nằm ở mock LLM nên p99 = 1700 ms bất kể bao nhiêu instance. Thêm instance agent không làm LLM nhanh hơn.

Muốn thấy lợi ích của scale ngang thì phải đẩy 1 instance tới bão hoà (nhiều user hơn, `wait_time` ngắn hơn, hoặc agent tốn CPU hơn). Khi đó instance đơn lẻ sẽ tăng p95/hàng đợi còn 3 instance thì không. Với agent gọi LLM, muốn giảm p95/p99 thì phải xử lý ở tầng LLM: timeout + retry/hedging cho request chậm, cache, model nhanh hơn.

---

## 6. Kết luận

- 3 điều bạn học được về benchmark & observability:
  1. **Average nói dối:** 3% request chậm làm p99 tăng ×3.5 trong khi avg chỉ +18%. SLO và alert phải đặt theo percentile, và cần mẫu đủ lớn vì p95 sát ranh giới tail rất dao động (mức concurrency 10).
  2. **Nhanh và đúng là hai câu hỏi khác nhau:** chuyển sang v1 làm dashboard toàn xanh, thậm chí nhanh hơn, nhưng accuracy rơi từ 100% xuống 4.3%. Eval + quality gate trong CI mới bắt được, và "cost / câu đúng" mới là thước đo đúng để so phiên bản.
  3. **Metric, trace, log phải nối với nhau:** dashboard báo p95/error tăng → Jaeger chỉ ra span `chat mock-llm-*` chiếm 98.7% thời gian → `trace_id` trong log JSON cho chi tiết token/cost của đúng request đó. Ngoài ra metric chỉ thấy những gì service đó thấy (504 ở Nginx vô hình với agent), và benchmark phải kiểm lại cấu hình thật đang chạy (lỗi `compose run` bật lại agent suýt cho ra kết luận sai về scaling).
- Nếu đưa agent này lên production thật, bạn sẽ thêm metric / alert nào nữa?
  - Metric tầng Nginx/LB (tỉ lệ 5xx/504 do LB trả, upstream response time) và synthetic check từ bên ngoài → alert khi người dùng thấy lỗi mà agent không thấy (thí nghiệm D).
  - Job eval định kỳ trên production xuất `eval_accuracy` + alert khi giảm; alert khi `agent_info{version}` khác version mong đợi hoặc retrieval hit ratio giảm (thí nghiệm E).
  - Alert error budget theo burn rate nhiều cửa sổ (1h/6h) thay cho ngưỡng cứng; alert p99 riêng cho tail.
  - Cost: budget theo ngày/tháng (như cost guard Part 6) + alert dự báo vượt budget; metric cost theo API key/tenant nhưng dùng exemplar/log thay vì label để tránh cardinality cao.
  - Saturation thật: CPU/RAM container, event-loop lag, độ dài hàng đợi; số lần retry và timeout tới LLM upstream; tỉ lệ 429 từ provider.
