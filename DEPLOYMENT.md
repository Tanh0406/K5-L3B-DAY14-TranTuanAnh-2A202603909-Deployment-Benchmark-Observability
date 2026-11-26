# Deployment Information

## Public URL

https://agent-production-eb1548b1.up.railway.app

## Platform

**Railway** — project `k5-day14-agent`, environment `production`, region `sfo`.

| Service | Nguồn | Trạng thái |
|---|---|---|
| `agent` | Thư mục [06-lab-complete/](06-lab-complete/), build bằng [Dockerfile](06-lab-complete/Dockerfile) theo [railway.toml](06-lab-complete/railway.toml) (`builder = "DOCKERFILE"`, `healthcheckPath = "/health"`) | ● Online |
| `Redis` | Railway Redis database (có volume `redis-volume`) | ● Online |

Cách deploy (chạy trong `06-lab-complete/`):

```bash
railway login
railway init -n k5-day14-agent
railway add -d redis                 # service Redis
railway add -s agent                 # service trống cho agent
printf '%s' "<secret>" | railway variable set AGENT_API_KEY --stdin -s agent   # key không nằm trong code/lịch sử shell
railway variable set 'REDIS_URL=${{Redis.REDIS_URL}}' PORT=8000 ENVIRONMENT=production LOG_LEVEL=INFO \
  RATE_LIMIT_PER_MINUTE=10 DAILY_BUDGET_USD=1.0 MONTHLY_BUDGET_USD=10.0 -s agent
railway up -s agent --ci
railway domain -s agent -p 8000
```

## Test Commands

Đặt biến trước khi chạy (key lấy trong Railway Dashboard → service `agent` → Variables):

```bash
export BASE=https://agent-production-eb1548b1.up.railway.app
export AGENT_API_KEY=<key đặt trên Railway>
```

### 4 lệnh tự kiểm (CP6)

```bash
curl -sS -o /dev/null -w '%{http_code}\n' "$BASE/health"     # 200
curl -sS -o /dev/null -w '%{http_code}\n' "$BASE/ready"      # 200
curl -sS -o /dev/null -w '%{http_code}\n' -X POST "$BASE/ask" -H 'Content-Type: application/json' -d '{"question":"Hello"}'   # 401
curl -sS -o /dev/null -w '%{http_code}\n' -X POST "$BASE/ask" -H 'Content-Type: application/json' -H "X-API-Key: $AGENT_API_KEY" -d '{"question":"Hello"}'   # 200
```

Kết quả chạy ngày 2026-11-26: `200`, `200`, `401`, `200`.

### Health Check

```bash
curl https://agent-production-eb1548b1.up.railway.app/health
# {"status":"ok","uptime_seconds":27.4,"environment":"production","timestamp":"2026-11-26T10:01:08.105216+00:00"}
```

### API Test (with authentication)

```bash
curl -X POST https://agent-production-eb1548b1.up.railway.app/ask \
  -H "X-API-Key: $AGENT_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"user_id": "test", "question": "What is deployment?"}'
# {"question":"What is deployment?","answer":"Deployment là quá trình đưa code từ máy bạn lên server để người khác dùng được.","usage":{"input_tokens":4,"output_tokens":19,"cost_usd":1.2e-05}}
```

### Rate limit (RATE_LIMIT_PER_MINUTE=10, state trong Redis)

```bash
for i in {1..15}; do
  curl -s -o /dev/null -w '%{http_code} ' -X POST "$BASE/ask" -H 'Content-Type: application/json' \
    -H "X-API-Key: $AGENT_API_KEY" -d "{\"user_id\":\"test\",\"question\":\"test $i\"}"
done
# 200 200 200 200 200 200 200 200 429 429 429 429 429 429 429
# (2 request trước đó trong cùng cửa sổ 60s + 8 request = 10 → từ request thứ 9 của vòng lặp là 429)
```

Input sai (`{"question": ""}`) → `422` với thông báo validation, không lộ stack trace. Header `X-API-Key` chứa ký tự non-ASCII → `401`.

### Script chấm với URL public

```bash
cd 06-lab-complete
python check_production_ready.py --public-url https://agent-production-eb1548b1.up.railway.app
#  ✅ Public URL: GET https://agent-production-eb1548b1.up.railway.app/health → 200
#  Result: 12/12 tiêu chí đạt · 44/44 checks passed
#  🎉 PASS 12/12 — PRODUCTION READY! Deploy nào!
```

## Environment Variables Set

Đặt trên Railway cho service `agent` (không có giá trị nào nằm trong code hay repo):

| Biến | Giá trị | Ghi chú |
|---|---|---|
| `PORT` | `8000` | `CMD` trong Dockerfile đọc `${PORT:-8000}`; domain public trỏ vào cổng này |
| `REDIS_URL` | `${{Redis.REDIS_URL}}` | Biến tham chiếu tới service Redis của project (private network) |
| `AGENT_API_KEY` | _(secret, 54 ký tự ngẫu nhiên)_ | Đặt qua `--stdin`, không ghi vào file nào |
| `ENVIRONMENT` | `production` | Tắt `/docs` |
| `LOG_LEVEL` | `INFO` | |
| `RATE_LIMIT_PER_MINUTE` | `10` | |
| `DAILY_BUDGET_USD` | `1.0` | Cost guard theo ngày |
| `MONTHLY_BUDGET_USD` | `10.0` | Cost guard theo tháng ($10/tháng) |

## Sự cố khi deploy và cách sửa

Lần deploy đầu, `/ask` có key đúng trả **500**. Log Railway: `TypeError: comparing strings with non-ASCII characters is not supported` tại `hmac.compare_digest` trong `app/auth.py`. Nguyên nhân: PowerShell chèn BOM (`U+FEFF`) vào đầu giá trị khi pipe key sang `railway variable set --stdin`. Đã sửa hai chỗ:
1. Đặt lại key bằng `printf '%s' ... |` (Git Bash), kiểm tra giá trị trên Railway dài 54 ký tự, toàn ASCII, khớp với key gốc.
2. Sửa code: so sánh key dạng bytes (`compare_digest(api_key.encode(), expected.encode())`). Trước đó bất kỳ client nào gửi header non-ASCII cũng làm server trả 500; giờ trả 401. Đã chạy lại `check_production_ready.py` bản đầy đủ: vẫn `PASS 12/12`.

## Screenshots

- [Deployment dashboard](screenshots/dashboard.png)
- [Service running](screenshots/running.png) — `railway status` (agent + Redis Online), `/health`, `/ready`, log JSON của app trên Railway
- [Test results](screenshots/test.png) — 4 lệnh CP6 (200/200/401/200), rate limit 429, script chấm với `--public-url`
