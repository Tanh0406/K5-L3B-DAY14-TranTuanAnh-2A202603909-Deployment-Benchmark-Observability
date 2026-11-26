# Day 14 — Mission Answers

> Repo: `K5-L3B-DAY14-TranTuanAnh-2A202603909-Deployment-Benchmark-Observability`
> Ngày chạy: 2026-11-26 · Máy: Windows 10 Pro, 12 CPU, Docker Desktop 4.100.1 (Engine 29.9.3, VM 8 GB RAM), Python 3.13 (venv) cho phần chạy local.
> Mọi output dưới đây được copy từ lệnh đã chạy trên máy này. Token/key được che.

---

## Part 1: Localhost vs Production

### Exercise 1.1: Anti-patterns trong `01-localhost-vs-production/develop/app.py`

| # | Anti-pattern | Dòng | Hậu quả |
|---|---|---|---|
| 1 | Hardcode secret: `OPENAI_API_KEY = "sk-hardcoded-..."`, `DATABASE_URL` chứa `admin:password123` | 17–18 | Push lên GitHub là lộ key/mật khẩu; lộ trong cả lịch sử git |
| 2 | **Log ra secret**: `print(f"[DEBUG] Using key: {OPENAI_API_KEY}")` | 34 | Ai đọc được log (Railway logs, Datadog…) là có key. Đã thấy thật trong log khi chạy (xem 1.2) |
| 3 | Dùng `print()` thay vì logging có cấu trúc, không có level | 33–38 | Không lọc/tìm kiếm được trong log aggregator, không tắt được debug ở production |
| 4 | Config cứng `DEBUG = True`, `MAX_TOKENS = 500` trong code | 21–22 | Muốn đổi phải sửa code + build lại, không tách được dev/staging/prod |
| 5 | Không có `/health` (và `/ready`) | — | Platform không biết khi nào restart container; LB không biết instance có sẵn sàng không. Gọi thử trả **404** |
| 6 | `host="localhost"` | 51 | Trong container chỉ nghe loopback → bên ngoài container không gọi được |
| 7 | `port=8000` cố định | 52 | Railway/Render cấp port qua biến `PORT` → app không nhận traffic |
| 8 | `reload=True` ở mọi môi trường | 53 | Reloader tốn CPU, theo dõi file, không dành cho production |
| 9 | Không xử lý shutdown (không lifespan, không SIGTERM) | — | Khi platform tắt container, request đang chạy bị cắt ngang |

### Exercise 1.2: Chạy bản develop

```text
$ curl -i -X POST "http://localhost:8000/ask?question=Hello"
HTTP/1.1 200 OK
{"answer":"Agent đang hoạt động tốt! (mock response) Hỏi thêm câu hỏi đi nhé."}

$ curl -i http://localhost:8000/health
HTTP/1.1 404 Not Found
{"detail":"Not Found"}

$ curl -i -X POST http://localhost:8000/ask -H "Content-Type: application/json" -d '{"question":"Hello"}'
HTTP/1.1 422 Unprocessable Content          # bản develop nhận question qua query, không nhận JSON
```

Log server (secret bị in ra màn hình):

```text
INFO:     Uvicorn running on http://localhost:8000 (Press CTRL+C to quit)
[DEBUG] Got question: Hello
[DEBUG] Using key: sk-hardcoded-fake-key-never-do-this
[DEBUG] Response: Agent đang hoạt động tốt! (mock response) Hỏi thêm câu hỏi đi nhé.
INFO:     127.0.0.1:51773 - "GET /health HTTP/1.1" 404 Not Found
```

**Quan sát:** chạy được, nhưng không production-ready: lộ secret trong log, không có health check, chỉ nghe `localhost`.

Bản production (`01-localhost-vs-production/production`):

```text
$ curl -i http://localhost:8000/health
HTTP/1.1 200 OK
{"status":"ok","uptime_seconds":4.7,"version":"1.0.0","environment":"development","timestamp":"2026-11-26T07:47:12.309148+00:00"}
$ curl -i http://localhost:8000/ready
HTTP/1.1 200 OK
{"ready":true}
$ curl -i -X POST http://localhost:8000/ask -H "Content-Type: application/json" -d '{"question":"Hello"}'
HTTP/1.1 200 OK
{"question":"Hello","answer":"Tôi là AI agent được deploy lên cloud. Câu hỏi của bạn đã được nhận.","model":"gpt-4o-mini"}
```

Log: `Uvicorn running on http://0.0.0.0:8000`, chỉ cảnh báo `OPENAI_API_KEY not set — using mock LLM`, không in secret.

### Exercise 1.3: So sánh develop vs production

| Feature | Develop | Production | Tại sao quan trọng? |
|---|---|---|---|
| Config | Hardcode trong code (`DEBUG=True`, key, DB URL) | `config.py` đọc env (`os.getenv`), `.env.example`, `validate()` fail-fast khi thiếu `AGENT_API_KEY` ở production | Cùng một image chạy dev/staging/prod chỉ bằng đổi env; secret không vào git |
| Secrets | Hardcode + in ra log | Đọc từ env, không log secret (chỉ log `question_length`) | Lộ key = mất tiền + phải revoke; log thường được nhiều người/hệ thống đọc |
| Health check | Không có (404) | `/health` (liveness, uptime, version) + `/ready` (readiness flag) | Platform restart container khi `/health` fail; LB ngừng gửi traffic khi `/ready` fail |
| Logging | `print()` | Log JSON qua `logging` (`{"event": "agent_request", ...}`) | Parse/tìm kiếm/lọc được trong Loki/Datadog, có level để tắt debug |
| Host / Port | `localhost:8000` cố định | `0.0.0.0` + `PORT` từ env | Container nhận kết nối từ ngoài; nền tảng cloud tự cấp port |
| Reload | `reload=True` luôn bật | Chỉ bật khi `DEBUG=true` | Reloader tốn tài nguyên, không dùng ở production |
| Shutdown | Đột ngột | `lifespan` (startup/shutdown) + handler SIGTERM, uvicorn chờ request đang chạy | Không cắt ngang request khi deploy/scale down, đóng kết nối sạch |
| CORS | Không cấu hình | `ALLOWED_ORIGINS` từ env | Chỉ frontend được phép mới gọi được từ browser |

---

## Part 2: Docker

### Exercise 2.1: Câu hỏi về `02-docker/develop/Dockerfile`

1. **Base image:** `python:3.11` — bản Debian đầy đủ (có compiler, header…), nặng nhưng dễ dùng.
2. **Working directory:** `/app` (`WORKDIR /app`) — mọi `COPY`/`RUN`/`CMD` sau đó chạy tương đối trong thư mục này.
3. **Vì sao `COPY requirements.txt` trước:** Docker cache theo layer. Requirements ít thay đổi, code thay đổi liên tục. Copy requirements + `pip install` trước thì khi chỉ sửa `app.py`, layer cài dependencies được dùng lại từ cache, build lại mất vài giây thay vì cài lại toàn bộ package. Nếu `COPY . .` trước thì mỗi lần sửa code là cache bị phá, phải cài lại.
4. **CMD vs ENTRYPOINT:** `CMD` là lệnh/đối số mặc định, bị ghi đè khi `docker run image <lệnh khác>`. `ENTRYPOINT` cố định chương trình chạy, đối số của `docker run` được nối vào sau nó (chỉ đổi bằng `--entrypoint`). Hay dùng kết hợp: `ENTRYPOINT ["uvicorn"]` + `CMD ["app:app", "--port", "8000"]`.

### Exercise 2.2: Build và chạy bản develop

```text
$ docker build -f 02-docker/develop/Dockerfile -t my-agent:develop .
$ docker run -p 8000:8000 my-agent:develop
$ curl -i -X POST "http://localhost:8000/ask?question=What%20is%20Docker%3F"
HTTP/1.1 200 OK
{"answer":"Container là cách đóng gói app để chạy ở mọi nơi. Build once, run anywhere!"}
$ curl http://localhost:8000/health
{"status":"ok","uptime_seconds":4.5,"container":true}
```

### Exercise 2.3: Multi-stage build và kích thước image

- **Stage 1 (`builder`, `python:3.11-slim`):** cài `gcc`, `libpq-dev`, rồi `pip install --user -r requirements.txt` vào `/root/.local`. Stage này chỉ để build, không deploy.
- **Stage 2 (`runtime`, `python:3.11-slim`):** tạo user non-root `appuser`, chỉ `COPY --from=builder /root/.local` (các package đã cài) + `main.py` + `utils/`, có `HEALTHCHECK`, chạy uvicorn 2 worker.
- **Vì sao nhỏ hơn:** image cuối không chứa compiler, apt cache, pip cache, header build; base là `slim` thay vì bản full (bản full có sẵn gcc, git, nhiều thư viện dev).

Đo bằng `docker images` / `docker image inspect --format '{{.Size}}'`:

```text
IMAGE               ID             DISK USAGE   CONTENT SIZE
my-agent:advanced   866b738833f9        240MB         57.4MB
my-agent:develop    d78841573bcf       1.67GB          426MB
[my-agent:develop]  1667775963 bytes
[my-agent:advanced]  239815378 bytes
```

- Develop: **1.67 GB** (1 667 775 963 bytes)
- Production: **240 MB** (239 815 378 bytes)
- Chênh lệch: production nhỏ hơn **85.6 %** (`1 − 239815378 / 1667775963`), tức nhỏ hơn khoảng 7 lần.

### Exercise 2.4: Docker Compose stack

```mermaid
flowchart LR
    C[Client] -->|":80 / :443"| N[nginx:alpine<br/>reverse proxy + LB<br/>rate limit 10r/s]
    N -->|"http://agent:8000"| A[agent<br/>FastAPI, 2 uvicorn workers]
    A -->|"redis://redis:6379/0"| R[(redis:7-alpine<br/>session, rate limit)]
    A -->|"http://qdrant:6333"| Q[(qdrant v1.9.0<br/>vector DB)]
    subgraph internal network (bridge)
      N
      A
      R
      Q
    end
```

- Service được start: `redis`, `qdrant` (đợi healthy) → `agent` (`depends_on: condition: service_healthy`) → `nginx`.
- Giao tiếp: tất cả nằm trong network `internal`, gọi nhau bằng tên service qua Docker DNS. Chỉ `nginx` publish cổng ra ngoài (80/443); agent không expose port trực tiếp.

```text
$ docker compose -p k5-day14-docker up -d --build
SERVICE   STATUS                    PORTS
agent     Up 15 seconds (healthy)   8000/tcp
nginx     Up 15 seconds             0.0.0.0:80->80/tcp, 0.0.0.0:443->443/tcp
qdrant    Up 26 seconds (healthy)   6333-6334/tcp
redis     Up 26 seconds (healthy)   6379/tcp

$ curl -i http://localhost/health
HTTP/1.1 200 OK
Server: nginx
X-Frame-Options: DENY
X-Content-Type-Options: nosniff
{"status":"ok","uptime_seconds":20.2,"version":"2.0.0","timestamp":"2026-11-26T08:51:55.605351"}

$ curl -i -X POST http://localhost/ask -H "Content-Type: application/json" -d '{"question":"Explain microservices"}'
HTTP/1.1 200 OK
Server: nginx
{"answer":"Đây là câu trả lời từ AI agent (mock). Trong production, đây sẽ là response từ OpenAI/Anthropic."}
```

Header `Server: nginx` và các security header chứng tỏ request đi qua Nginx rồi mới tới agent.

---

## Part 3: Cloud Deployment

### Exercise 3.1: Railway — deploy agent Part 6 (`06-lab-complete/`)

- URL: **https://agent-production-eb1548b1.up.railway.app** (project `k5-day14-agent`: service `agent` build từ Dockerfile + service `Redis`)
- Ảnh: [screenshots/dashboard.png](screenshots/dashboard.png), [screenshots/running.png](screenshots/running.png), [screenshots/test.png](screenshots/test.png)
- Chi tiết lệnh, biến môi trường và sự cố khi deploy: [DEPLOYMENT.md](DEPLOYMENT.md)

4 lệnh tự kiểm của CP6 trên URL public:

```text
$ export BASE=https://agent-production-eb1548b1.up.railway.app
$ curl -sS -o /dev/null -w '%{http_code}\n' "$BASE/health"     # 200
200
$ curl -sS -o /dev/null -w '%{http_code}\n' "$BASE/ready"      # 200
200
$ curl -sS -o /dev/null -w '%{http_code}\n' -X POST "$BASE/ask" -H 'Content-Type: application/json' -d '{"question":"Hello"}'   # 401
401
$ curl -sS -o /dev/null -w '%{http_code}\n' -X POST "$BASE/ask" -H 'Content-Type: application/json' -H "X-API-Key: $AGENT_API_KEY" -d '{"question":"Hello"}'   # 200
200
```

`/ready` trả 200 nghĩa là agent kết nối được Redis trên Railway qua `REDIS_URL=${{Redis.REDIS_URL}}`. Gửi liên tiếp có key thì sau 10 request/phút trả 429.

### Exercise 3.2: So sánh `railway.toml` với `render.yaml` (của `06-lab-complete/`)

| | `railway.toml` | `render.yaml` |
|---|---|---|
| Định dạng | TOML, chỉ cấu hình **1 service** (service đang deploy) | YAML Blueprint, khai báo **nhiều resource** một lúc (web + Key Value/Redis) |
| Build | `builder = "DOCKERFILE"` + `dockerfilePath` | `runtime: docker` + `rootDir`, `dockerfilePath`, `dockerContext` |
| Health check | `healthcheckPath = "/health"`, `healthcheckTimeout` | `healthCheckPath: /health` |
| Restart | `restartPolicyType = "ON_FAILURE"`, `restartPolicyMaxRetries` | Render tự restart, không cấu hình trong file |
| Biến môi trường / secret | Không nằm trong file; đặt bằng `railway variables set` hoặc dashboard | Khai báo trong `envVars`; secret dùng `generateValue: true` (Render tự sinh) hoặc `sync: false` (nhập tay trên dashboard), không ghi giá trị |
| Redis | Tạo service Redis riêng trong project, nối bằng biến tham chiếu `${{Redis.REDIS_URL}}` | Khai báo luôn `type: keyvalue` trong blueprint, `REDIS_URL` lấy bằng `fromService ... property: connectionString` |
| Region / plan | Chọn trên dashboard | `region: singapore`, `plan: free` ngay trong file |
| Cách deploy | `railway up` từ CLI (upload thư mục hiện tại) | Push GitHub → New Blueprint → Render đọc file, auto deploy khi push (`autoDeploy: true`) |

Vì sao khác: Railway coi file config là cấu hình build/deploy của **một service**, phần hạ tầng (Redis, biến) quản lý qua project/CLI. Render Blueprint là **Infrastructure as Code** cho cả nhóm resource, nên phải mô tả luôn database và cách nối secret. Cả hai đều để `PORT` do nền tảng cấp; `CMD` trong Dockerfile đọc `${PORT:-8000}`.

### Exercise 3.3: Pipeline Cloud Run (`03-cloud-deployment/production-cloud-run/`)

`cloudbuild.yaml` chạy 4 bước nối tiếp nhau (`waitFor`), khi push lên `main`:
1. **test**: dùng `python:3.11-slim`, cài requirements + pytest, chạy `pytest tests/`. Test fail thì dừng pipeline.
2. **build**: `docker build`, gắn 2 tag `gcr.io/$PROJECT_ID/ai-agent:$COMMIT_SHA` và `:latest`, dùng `--cache-from :latest` để tận dụng layer cache.
3. **push**: đẩy cả hai tag lên Container Registry.
4. **deploy**: `gcloud run deploy` image đúng `$COMMIT_SHA` lên `asia-southeast1`, có `min-instances=1` (tránh cold start), `max-instances=10`, 512Mi/1 CPU, timeout 60s, secret `OPENAI_API_KEY` lấy từ Secret Manager.

`service.yaml` là bản khai báo (Knative) của cùng service: autoscale 1–10 instance, `containerConcurrency: 80`, secret từ Secret Manager, `livenessProbe` gọi `/health` và `startupProbe` gọi `/ready`.

---

## Part 4: API Security

### Exercise 4.1: API key (`04-api-gateway/develop/app.py`)

- **Check ở đâu:** dependency `verify_api_key()` (dòng 39–54), dùng `APIKeyHeader(name="X-API-Key", auto_error=False)`, gắn vào `/ask` qua `Depends(verify_api_key)`. Key đúng đọc từ env `AGENT_API_KEY`.
- **Sai key:** thiếu header → **401**; có header nhưng sai → **403** `Invalid API key.` (Part 6 thì gom cả hai về 401 theo hợp đồng).
- **Rotate key:** đổi biến `AGENT_API_KEY` trên nền tảng rồi restart/redeploy, không cần sửa code. Muốn không downtime thì cho phép tạm 2 key (cũ + mới) trong một khoảng thời gian, báo client chuyển sang key mới rồi bỏ key cũ.

Chạy `AGENT_API_KEY=secret-key-123 python app.py`:

```text
$ curl -i -X POST http://localhost:8000/ask -H "Content-Type: application/json" -d '{"question":"Hello"}'      # không có key
HTTP/1.1 401 Unauthorized
{"detail":"Missing API key. Include header: X-API-Key: <your-key>"}

$ curl -i -X POST http://localhost:8000/ask -H "X-API-Key: wrong-key" -H "Content-Type: application/json" -d '{"question":"Hello"}'
HTTP/1.1 403 Forbidden
{"detail":"Invalid API key."}

$ curl -i -X POST http://localhost:8000/ask -H "X-API-Key: secret-key-123" -H "Content-Type: application/json" -d '{"question":"Hello"}'
HTTP/1.1 200 OK
{"question":"Hello","answer":"Đây là câu trả lời từ AI agent (mock). Trong production, đây sẽ là response từ OpenAI/Anthropic."}
```

### Exercise 4.2: JWT (`04-api-gateway/production/auth.py`)

Flow: `POST /auth/token` với username/password → `authenticate_user()` kiểm tra → `create_token()` ký JWT HS256 chứa `sub`, `role`, `iat`, `exp` (60 phút) bằng `JWT_SECRET` → client gửi `Authorization: Bearer <token>` → `verify_token()` kiểm chữ ký + hạn, trả `{username, role}` mà không cần tra database. Token hết hạn → 401, chữ ký sai → 403.

```text
$ curl -i -X POST http://localhost:8000/auth/token -H "Content-Type: application/json" -d '{"username":"student","password":"demo123"}'
HTTP/1.1 200 OK
{"access_token":"<TOKEN_ĐÃ_CHE>","token_type":"bearer","expires_in_minutes":60,"hint":"Include in header: Authorization: Bearer <TOKEN_ĐÃ_CHE>"}

$ curl -i -X POST http://localhost:8000/ask -H "Content-Type: application/json" -d '{"question":"Explain JWT"}'          # không có token
HTTP/1.1 401 Unauthorized
{"detail":"Authentication required. Include: Authorization: Bearer <token>"}

$ curl -i -X POST http://localhost:8000/ask -H "Authorization: Bearer <TOKEN_ĐÃ_CHE>" -H "Content-Type: application/json" -d '{"question":"Explain JWT"}'
HTTP/1.1 200 OK
{"question":"Explain JWT","answer":"Đây là câu trả lời từ AI agent (mock). ...","usage":{"requests_remaining":9,"budget_remaining_usd":2.1e-05}}
```

### Exercise 4.3: Rate limiting (`rate_limiter.py`)

- **Algorithm:** sliding window log — mỗi user có một `deque` timestamp; mỗi request xoá timestamp cũ hơn 60s rồi đếm.
- **Limit:** user thường (`student`) **10 req/phút**, admin (`teacher`) 100 req/phút.
- **Bypass cho admin:** không bypass hẳn, mà `app.py` chọn `rate_limiter_admin` (100/phút) khi `role == "admin"`. Muốn bypass hoàn toàn thì bỏ qua `limiter.check()` khi role admin.
- Hạn chế: state nằm trong RAM của process → nhiều instance/worker thì mỗi cái đếm riêng, restart là mất. Part 6 đã chuyển sang Redis sorted set.

Vòng lặp 20 request với cùng token (request "Explain JWT" ở trên là request thứ 1 trong cửa sổ):

```text
$ for i in {1..20}; do curl -i -X POST http://localhost:8000/ask -H "Authorization: Bearer <TOKEN_ĐÃ_CHE>" -H "Content-Type: application/json" -d '{"question":"Test '$i'"}'; done
--- request 1 ... request 9: HTTP/1.1 200 OK   (requests_remaining 8 → 0)
--- request 9
HTTP/1.1 200 OK
{"question":"Test 9","answer":"Agent đang hoạt động tốt! (mock response) Hỏi thêm câu hỏi đi nhé.","usage":{"requests_remaining":0,"budget_remaining_usd":0.000191}}
--- request 10
HTTP/1.1 429 Too Many Requests
x-ratelimit-limit: 10
x-ratelimit-remaining: 0
x-ratelimit-reset: 1795683007
retry-after: 56
{"detail":{"error":"Rate limit exceeded","limit":10,"window_seconds":60,"retry_after_seconds":56}}
--- request 11 ... request 20: HTTP/1.1 429 Too Many Requests (retry-after 56 → 54)
```

→ 10 request đầu trong 60 giây được 200, từ request thứ 11 trở đi bị **429** kèm `Retry-After`.

### Exercise 4.4: Cost guard

Cách làm trong agent Part 6 ([06-lab-complete/app/cost_guard.py](06-lab-complete/app/cost_guard.py)):

- **Tính tiền theo token:** `cost = input_tokens/1000 × $0.00015 + output_tokens/1000 × $0.0006` (giá gpt-4o-mini). Token ước lượng ~4 ký tự/token.
- **Lưu trong Redis, không lưu RAM:** 2 key `cost:daily:YYYY-MM-DD` và `cost:monthly:YYYY-MM` (UTC), cộng dồn bằng `INCRBYFLOAT` trong một pipeline, đặt `EXPIRE` 2 ngày / 32 ngày nên tự reset đầu ngày/đầu tháng mà không cần cron. Mọi worker/instance dùng chung tổng.
- **Hai bước:** `check_budget()` gọi **trước** khi gọi LLM: đọc 2 key bằng `MGET`, nếu đã ≥ `DAILY_BUDGET_USD` hoặc ≥ `MONTHLY_BUDGET_USD` → **402 Payment Required** kèm số đã tiêu và thời điểm reset. `record_cost()` gọi **sau** khi LLM trả lời, cộng chi phí thật của request.
- **Ngân sách đọc từ env:** `DAILY_BUDGET_USD` (mặc định 1.0), `MONTHLY_BUDGET_USD` (mặc định 10.0 — đúng yêu cầu $10/tháng).
- **Redis chết:** `check_budget()` trả 503 (fail closed: không kiểm soát được tiền thì không gọi LLM).
- Khác bản mẫu trong CODE_LAB (cộng `estimated_cost` ngay lúc check): tôi tách check/record để cộng **chi phí thật** sau khi có output token. Đánh đổi: nhiều request song song sát ngưỡng có thể vượt budget một chút (tối đa bằng chi phí các request đang chạy).
- Kiểm chứng: script chấm đặt budget `0.000001` → nhận **402** (xem Part 6).

Rate limit bảo vệ **tốc độ** (chặn spam/DoS từ một key), cost guard bảo vệ **tiền** (nhiều key, mỗi key gọi chậm nhưng prompt dài vẫn có thể đốt hết ngân sách). Cần cả hai.

---

## Part 5: Scaling & Reliability

### Exercise 5.1: Health và readiness (`05-scaling-reliability/develop/app.py`)

- `/health` (liveness): trả 200 khi process còn sống, kèm uptime, version, % RAM (psutil). Fail → platform **restart** container.
- `/ready` (readiness): 503 khi `_is_ready=False` (đang startup/shutdown), 200 kèm `in_flight_requests`. Fail → LB **ngừng gửi traffic** nhưng không restart.
- Ở Part 6: `/health` không phụ thuộc Redis (Redis chết mà restart agent cũng không chữa được), còn `/ready` ping Redis và trả 503 khi mất kết nối.

```text
$ curl http://localhost:8000/health
{"status":"ok","uptime_seconds":2.5,"version":"1.0.0","environment":"development","timestamp":"2026-11-26T09:00:27.924420+00:00","checks":{"memory":{"status":"ok","used_percent":11.2}}}
$ curl http://localhost:8000/ready
{"ready":true,"in_flight_requests":1}
```

### Exercise 5.2: Graceful shutdown

Chạy trong container Linux (`python:3.11-slim`, vì Windows không gửi được SIGTERM): `python app.py &`, gửi `POST /ask` rồi `kill -TERM $PID` sau 50 ms.

```text
in-flight request -> 200 {"answer":"Tôi là AI agent được deploy lên cloud. Câu hỏi của bạn đã được nhận."} (3042 ms)
app exit code: 0
--- app log ---
INFO:     Shutting down
INFO:     127.0.0.1:43488 - "POST /ask?question=Long%20task HTTP/1.1" 200 OK
INFO:     Waiting for application shutdown.
2026-11-26 09:00:31,179 INFO 🔄 Graceful shutdown initiated...
2026-11-26 09:00:31,179 INFO ✅ Shutdown complete
INFO:     Application shutdown complete.
INFO:     Finished server process [7]
2026-11-26 09:00:31,179 INFO Received signal 15 — uvicorn will handle graceful shutdown
```

→ Request đang chạy **hoàn thành với 200**, process thoát với **exit code 0**. Thứ tự trong log: uvicorn nhận SIGTERM → `Shutting down` (ngừng nhận kết nối mới) → request đang chạy trả xong → lifespan shutdown → thoát. Handler SIGTERM tự viết chỉ ghi log; uvicorn mới là bên thực hiện shutdown.

### Exercise 5.3: Stateless design

`05-scaling-reliability/production/app.py` lưu session/history trong Redis (`session:<id>`, `SETEX` TTL 1 giờ, tối đa 20 message), không dùng dict trong RAM. Lý do: khi scale nhiều instance sau LB, request kế tiếp của cùng user có thể rơi vào instance khác; nếu history nằm trong RAM của instance trước thì instance mới không thấy → mất ngữ cảnh. Restart/deploy cũng xoá RAM. Agent Part 6 áp dụng cùng nguyên tắc cho rate limit và cost guard (state trong Redis).

### Exercise 5.4: Load balancing (Nginx + 3 agent)

```text
$ docker compose -p k5-day14-scaling up -d --build --scale agent=3
NAME                       STATUS                    PORTS
k5-day14-scaling-agent-1   Up 20 seconds (healthy)   8000/tcp
k5-day14-scaling-agent-2   Up 20 seconds (healthy)   8000/tcp
k5-day14-scaling-agent-3   Up 20 seconds (healthy)   8000/tcp
k5-day14-scaling-nginx-1   Up 20 seconds             0.0.0.0:8080->80/tcp
k5-day14-scaling-redis-1   Up 31 seconds (healthy)   6379/tcp

$ for i in {1..6}; do curl -s -X POST http://localhost:8080/chat -H "Content-Type: application/json" -d '{"question":"Request '$i'"}'; done
Request 1 -> served_by=instance-988594 storage=redis  X-Served-By: 172.18.0.3:8000
Request 2 -> served_by=instance-fbc062 storage=redis  X-Served-By: 172.18.0.5:8000
Request 3 -> served_by=instance-2e254d storage=redis  X-Served-By: 172.18.0.4:8000
Request 4 -> served_by=instance-988594 storage=redis  X-Served-By: 172.18.0.3:8000
Request 5 -> served_by=instance-fbc062 storage=redis  X-Served-By: 172.18.0.5:8000
Request 6 -> served_by=instance-2e254d storage=redis  X-Served-By: 172.18.0.4:8000

$ docker compose -p k5-day14-scaling logs agent | grep "POST /chat" | cut -d"|" -f1 | sort | uniq -c
      5 agent-1
      5 agent-2
      5 agent-3
```

Nginx chia **round-robin** đều cho 3 instance (Docker DNS `agent` trả về 3 IP).

### Exercise 5.5: Test stateless

```text
$ python test_stateless.py
Session ID: 96490219-d29a-494a-9243-887968e2fa4f
Request 1: [instance-988594]  Q: What is Docker?
Request 2: [instance-fbc062]  Q: Why do we need containers?
Request 3: [instance-2e254d]  Q: What is Kubernetes?
Request 4: [instance-988594]  Q: How does load balancing work?
Request 5: [instance-fbc062]  Q: What is Redis used for?
------------------------------------------------------------
Total requests: 5
Instances used: {'instance-988594', 'instance-2e254d', 'instance-fbc062'}
✅ All requests served despite different instances!
--- Conversation History ---
Total messages: 10
✅ Session history preserved across all instances via Redis!
```

**Giải thích:** 5 câu của cùng một `session_id` được 3 instance khác nhau xử lý, nhưng history đọc lại đủ **10 message** (5 user + 5 assistant) đúng thứ tự, vì mọi instance đọc/ghi cùng key `session:<id>` trong Redis.

Thí nghiệm thêm (script không tự tắt instance nên tôi tự tắt): tạo session, gọi 2 turn, `docker stop k5-day14-scaling-agent-2`, gọi tiếp 4 turn:

```text
Turn 1 -> HTTP 200 served_by= instance-fbc062
Turn 2 -> HTTP 200 served_by= instance-988594
$ docker stop k5-day14-scaling-agent-2
Turn 3 -> HTTP 200 served_by= instance-fbc062
Turn 4 -> HTTP 200 served_by= instance-988594
Turn 5 -> HTTP 200 served_by= instance-fbc062
Turn 6 -> HTTP 200 served_by= instance-988594
history count = 12
```

→ Mất 1 instance, không request nào lỗi (Nginx `proxy_next_upstream error timeout http_503` chuyển sang instance còn sống), session vẫn đủ 12 message.
(Ghi chú: trường `turn` trong response của app mẫu đếm lệch +1 vì tính sau khi đã append câu hỏi hiện tại; không ảnh hưởng history.)

---

## Part 6: Final Project — `check_production_ready.py`

Code nằm trong [06-lab-complete/](06-lab-complete/). Script chấm chạy **bản đầy đủ** (không `--skip-docker`/`--static-only`), không sửa script. Vì máy Windows không có WSL distro (tải Ubuntu bị lỗi mạng), tôi chạy script trong một container Linux `python:3.11-slim` có Docker CLI, nối vào Docker Desktop qua `/var/run/docker.sock` và `--network host`, nên `os.name == "posix"` và test SIGTERM chạy được:

```bash
docker run --rm --network host -v /var/run/docker.sock:/var/run/docker.sock \
  -v "D:/AI20K/day14:/work" -w /work/06-lab-complete day14-grader \
  python check_production_ready.py --public-url https://agent-production-eb1548b1.up.railway.app
```

Phần "📋 Checklist Deliverable" của output:

```text
================================================================
  📋 Checklist Deliverable
     ✅ Dockerfile (multi-stage, < 500 MB)
     ✅ docker-compose.yml (agent + redis)
     ✅ .dockerignore
     ✅ Health check endpoint (GET /health)
     ✅ Readiness endpoint (GET /ready)
     ✅ API Key authentication
     ✅ Rate limiting
     ✅ Cost guard
     ✅ Config từ environment variables
     ✅ Structured logging
     ✅ Graceful shutdown
     ✅ Public URL ready (Railway / Render config)
----------------------------------------------------------------
  Result: 12/12 tiêu chí đạt · 44/44 checks passed
  🎉 PASS 12/12 — PRODUCTION READY! Deploy nào!
================================================================
```

(Lần chạy đầu trước khi deploy: `43/43 checks passed`. Lần này có thêm check `Public URL: GET https://agent-production-eb1548b1.up.railway.app/health → 200`, và chạy sau khi sửa `auth.py`, xem [DEPLOYMENT.md](DEPLOYMENT.md#sự-cố-khi-deploy-và-cách-sửa).)

Một số dòng chi tiết đáng chú ý: `Docker: image < 500 MB — 273 MB`, `429 sau 5 request thành công (RATE_LIMIT_PER_MINUTE=5)`, `state nằm trong Redis — restart agent vẫn bị 429`, `Redis mất kết nối → /ready 503 (còn /health vẫn 200)`, `SIGTERM lúc đang có request → request vẫn 200 ... exit code 0`, `docker stop tắt êm — exit code 0, 0.8s`.

Tóm tắt thiết kế:

| File | Làm gì |
|---|---|
| `app/config.py` | Dataclass `Settings`, mọi field đọc từ env (`PORT`, `ENVIRONMENT`, `LOG_LEVEL`, `AGENT_API_KEY`, `REDIS_URL`, `RATE_LIMIT_PER_MINUTE`, `DAILY_BUDGET_USD`, `MONTHLY_BUDGET_USD`); `AGENT_API_KEY` không có mặc định |
| `app/auth.py` | `APIKeyHeader(auto_error=False)` + `hmac.compare_digest`; thiếu/sai → 401 |
| `app/redis_client.py` | `redis.from_url` (lazy, timeout 2s) → app khởi động được khi chưa có Redis; `redis_healthy()` cho `/ready` |
| `app/rate_limiter.py` | Sliding window 60s bằng sorted set theo hash của API key: `ZREMRANGEBYSCORE` → `ZCARD` → 429 + `Retry-After` hoặc `ZADD` + `EXPIRE` |
| `app/cost_guard.py` | Như Exercise 4.4: 402 khi vượt budget ngày/tháng, `INCRBYFLOAT` trong Redis |
| `app/main.py` | `JsonFormatter` (mỗi dòng log 1 JSON), middleware log request, `/health`, `/ready`, `/ask` = auth → rate limit → budget → LLM → record cost; handler lỗi chung trả 500 không lộ stack trace; `lifespan` log startup/shutdown |
| `Dockerfile` | 2 stage (builder tạo venv `/opt/venv`, runtime chỉ copy venv + code), `python:3.11-slim`, user `app` non-root, `HEALTHCHECK`, `CMD sh -c "exec uvicorn ... --port ${PORT:-8000} --workers 2 --timeout-graceful-shutdown 8"` (uvicorn là PID 1) |
| `docker-compose.yml` | `agent` (build, `env_file .env required:false`, `REDIS_URL=redis://redis:6379/0`, `depends_on: service_healthy`) + `redis:7-alpine` có healthcheck, volume |
| `railway.toml` / `render.yaml` | builder DOCKERFILE + `healthcheckPath "/health"` / web docker + Key Value Redis, `AGENT_API_KEY: generateValue` |

---

## AI log

Theo [RULES.md](RULES.md) mục 1. Tôi dùng **Claude Code (Claude Opus 5.5)** trong VS Code cho bài này.

| # | Hỏi / nhờ gì | AI làm gì | Tôi tự kiểm tra thế nào |
|---|---|---|---|
| 1 | Đọc hiểu toàn bộ repo và yêu cầu nộp bài | Tóm tắt RULES/CHECKPOINTS/RUBRIC/README, liệt kê việc cần làm và giới hạn của máy (không có Docker/WSL lúc đầu) | Đối chiếu lại với RUBRIC và CHECKPOINTS |
| 2 | Cài môi trường | Cài Node.js, Railway CLI, WSL, Docker Desktop bằng winget; kéo image qua `mirror.gcr.io` vì Docker Hub trả 429 | `docker version`, `railway --version`, `node --version` |
| 3 | Viết code Part 6 (các file TODO trong `06-lab-complete/`) | Viết `config.py`, `auth.py`, `redis_client.py`, `rate_limiter.py`, `cost_guard.py`, `main.py`, Dockerfile, compose, `.dockerignore`, `.env.example`, `railway.toml`, `render.yaml` | Chạy `check_production_ready.py` (static → skip-docker → đầy đủ) tới `PASS 12/12`; đọc lại từng file để giải thích được khi Lab Coach hỏi |
| 4 | Chạy các ví dụ Part 1, 2, 4, 5 | Chạy app/container, gọi curl, lưu output; che JWT trước khi dán | Output trong file này là output thật của các lệnh đó |
| 5 | Viết câu trả lời Part 1–5 | Soạn bảng so sánh, giải thích Dockerfile, JWT, rate limit, cost guard, stateless | Đối chiếu với code nguồn (số dòng) và output đã chạy |
| 6 | Part 7 Bước 1 | Thêm metric `agent_question_length_chars`; chạy load test 4 mức concurrency + 3 mức `MOCK_SLOW_RATE`; eval v1/v2; thêm 2 tài liệu (HPA, JWT) vào `KNOWLEDGE_BASE`; viết `.github/workflows/eval.yml` | `eval_v2_fixed.json` 23/23, 0 regression, exit 0; eval v1 với baseline v2 trả exit 1 |
| 7 | Part 7 Bước 2 | Sửa `production/Dockerfile` (thiếu `PYTHONUSERBASE` → agent crash); chạy stack, Locust, 5 thí nghiệm chaos có đo thời gian bằng script poll `/api/v1/alerts`; chụp Grafana/Jaeger/Prometheus bằng Chrome headless/Playwright; benchmark scale 1 vs 3 | Phát hiện và chạy lại benchmark scale do `compose run` tự bật thêm agent (kiểm bằng Prometheus `rate(...) by instance`); mọi số trong `BENCHMARK_REPORT.md` đối chiếu lại với JSON/CSV |
| 8 | Deploy Railway (Part 3/6) | Tạo project, Redis, service `agent`, đặt biến môi trường (key qua stdin), `railway up`, tạo domain; phát hiện lỗi 500 do BOM trong key và lỗi `compare_digest` với non-ASCII, sửa `auth.py` và đặt lại key | 4 lệnh CP6 ra 200/200/401/200; chạy lại script chấm đầy đủ + `--public-url` → `PASS 12/12`, 44/44 |

Không có con số nào trong bài được ước lượng: mọi kích thước image, latency, accuracy đều lấy từ lệnh đã chạy và file report đi kèm.
