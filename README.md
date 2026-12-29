# RelayLLM — Resilient Multi-Provider LLM Gateway

A FastAPI gateway for centralized LLM routing, provider failover, team-level quotas, estimated cost tracking and observability. RelayLLM exposes one text-chat API over cloud and self-hosted LLMs, and includes a deterministic, credential-free demo for reproducible failure and quota tests.

**Portfolio MVP:** implemented and validated locally on Windows with Docker Desktop. The gateway is a learning/reference implementation, not an enterprise-certified or publicly deployed service.

## Why RelayLLM?

Applications that call LLM providers directly must each handle authentication, rate limits, failures, timeouts, usage and vendor-specific responses. RelayLLM centralizes these concerns so clients request a logical route rather than managing individual providers.

- Ordered primary/backup routing with automatic failover on eligible failures.
- Process-local circuit breaker: closed, open and half-open states.
- Per-team API keys, route authorization, Redis token-bucket request limits and atomic estimated budget reservations.
- Normalized non-streaming text responses with target, attempt history, token counts and estimated cost.
- Real Groq and Ollama integration; OpenAI and Anthropic adapters covered by offline HTTP contract tests.
- Prometheus counters and latency histograms, provisioned Grafana dashboards and OpenTelemetry traces in Jaeger.
- Dockerized mock environment, automated tests, Redis integration test and benchmark reports.

## Architecture

```mermaid
flowchart TD
    C[Client application] --> A[FastAPI gateway]
    A --> T[Team authentication and route policy]
    T --> Q[Redis quota and budget guard]
    Q --> R[Ordered routing and circuit breaker]
    R -->|Reserve before attempt| P[Primary provider]
    P -->|Retryable failure| F[Next eligible provider]
    F -->|Success| S[Settle token-based estimate]
    P -->|Success| S
    S --> O[Normalized chat response and attempt history]
    Q -.-> D[(Redis)]
    S -.-> D
    A --> M[Prometheus metrics]
    M --> G[Grafana dashboards]
    R --> E[OpenTelemetry spans]
    E --> J[Jaeger traces]
```

The mock gateway runs in Docker on port 8000. The live gateway runs on the Windows host on port 8001, allowing direct access to local Ollama on loopback. Docker Prometheus scrapes both gateways as separate jobs. Jaeger receives spans over OTLP HTTP from the container and host.
## Live Provider Failover

![Live Failover](docs/screenshots/Screenshot%202026-12-30%20022433.png)

## Distributed Tracing

![Jaeger Trace](docs/screenshots/Screenshot%202026-12-30%20022339.png)
## Providers and routing

| Provider | Adapter | Validation |
|---|---|---|
| Groq Cloud | OpenAI-shaped chat completion API, separately identified as Groq | Live GPT-OSS 20B inference and backup routing |
| Ollama | Native chat API | Live Qwen 2.5 1.5B inference and primary recovery |
| OpenAI | Chat Completions | Offline HTTP contract tests; no live API validation |
| Anthropic | Messages | Offline HTTP contract tests; no live API validation |
| Mock | Deterministic in-process responses | Automated failure, quota and benchmark scenarios |

### Live routes

| Logical route | Primary | Fallback |
|---|---|---|
| `general` | Groq | Ollama |
| `cloud-only` | Groq | None |
| `local-only` | Ollama | None |
| `local-first` | Ollama | Groq |

`local-only` is the local-inference route. A route with a cloud fallback may send the same prompt to a third-party provider. Use only approved providers and nonsensitive prompts. Free-plan availability, model identifiers and usage quotas may change; check the Groq account before use. Configured zero pricing is not an enforceable external billing cap.

## Quick start — zero-credential mock demo

Prerequisites: Python 3.11+ (3.12 recommended), Docker Desktop with Linux containers for the full observability stack. Commands below use Windows PowerShell from the project root.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
docker compose up --build -d
python scripts/demo.py
```

The mock gateway can also run without Docker, using in-memory quota state:

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Do not run that command while the Docker gateway already occupies port 8000. In a second activated terminal, run `python scripts/demo.py`.

### Local endpoints

| Endpoint | Purpose |
|---|---|
| http://localhost:8000/docs | Mock gateway Swagger UI |
| http://localhost:8001/docs | Live gateway Swagger UI |
| http://localhost:9090/targets | Prometheus target health |
| http://localhost:3000/d/relayllm-ops | Overall gateway Grafana dashboard |
| http://localhost:3000/d/relayllm-live | Live-only Grafana dashboard |
| http://localhost:16686 | Jaeger trace search |

The local Grafana demo uses admin / local-demo-only unless overridden. These demo credentials are not suitable for deployment.

### Mock scenarios

| Route | Expected behavior |
|---|---|
| `general` | Mock primary succeeds |
| `resilient` | Mock upstream 503; backup succeeds |
| `timeout` | Primary times out; backup succeeds |
| `all-down` | All eligible providers fail; HTTP 503 |

The default engineering demo policy is 30 requests/minute with burst capacity 5 and a synthetic monthly budget of $5. A separate research team has independent quotas and a restricted route allowlist.

## Live provider setup

Use the included `config/free.example.json` and `scripts/live_demo.py`. No new provider SDKs are required; the adapters use httpx.

1. Start Ollama locally and run `ollama list`. If needed, run `ollama pull qwen2.5:1.5b`.
2. Obtain a Groq API key on the Free plan; do not paste it into the repository or an issue.
3. Start Redis with a host-loopback port. The Compose Redis is internal, so the host gateway uses a separate local Redis instance:

```powershell
docker run -d --name relayllm-redis -p 127.0.0.1:6379:6379 redis:7.4-alpine
```

If that named container already exists, use `docker start relayllm-redis` instead. Use an available local Redis port if 6379 is already occupied.

4. Confirm `compose.yaml` publishes Jaeger's HTTP collector as `127.0.0.1:4318:4318`. Confirm `monitoring/prometheus.yml` defines the separate live scrape job:

```yaml
  - job_name: relayllm-live
    static_configs:
      - targets: ["host.docker.internal:8001"]
```

The live gateway must be reachable from the Docker Prometheus container. This worked with the loopback-host binding on the tested Windows Docker Desktop setup; verify connectivity on other platforms before changing any bind address.

5. Install the tracing dependencies and configure the host gateway in the same shell:

```powershell
python -m pip install -r requirements-tracing.txt
$env:GROQ_API_KEY = [System.Net.NetworkCredential]::new("", (Read-Host "Groq API key" -AsSecureString)).Password
$env:FREE_GATEWAY_KEY = python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:GATEWAY_CONFIG = "config/free.example.json"
$env:REDIS_URL = "redis://127.0.0.1:6379/1"
$env:OTEL_EXPORTER_OTLP_ENDPOINT = "http://127.0.0.1:4318"
$env:OTEL_EXPORTER_OTLP_TRACES_ENDPOINT = "http://127.0.0.1:4318/v1/traces"
$gateway = Start-Process -FilePath (Get-Command python).Source -ArgumentList "-m","uvicorn","app.main:app","--host","127.0.0.1","--port","8001" -WorkingDirectory (Get-Location).Path -PassThru
```

6. After application startup:

```powershell
Invoke-RestMethod http://127.0.0.1:8001/ready
python scripts/live_demo.py --route cloud-only
Start-Sleep -Seconds 15
python scripts/live_demo.py --route local-only
```

The live profile has a conservative 5 RPM team limit, burst capacity 2, a 90-second per-attempt timeout and zero *configured* API unit costs. Use small nonsensitive prompts and respect the provider's own limits.

### Reproduce the live outage test

- With Ollama running, request `local-first`.
- Quit Ollama and verify port 11434 is not accepting TCP connections.
- Wait at least 15 seconds between calls. Request `local-first` again; a network error on Ollama should be followed by Groq success.
- Restart Ollama, wait at least 35 seconds and repeat `local-first`; it should use Ollama again if healthy.

Do not intentionally exhaust the cloud free tier. The controlled local outage demonstrates a real retryable network failure without cloud flooding.

## API

| Method and path | Purpose |
|---|---|
| GET `/health` | Process liveness and demo flag |
| GET `/ready` | Quota store readiness, not upstream model health |
| GET `/v1/models` | Authorized logical aliases |
| POST `/v1/chat/completions` | Non-streaming text chat |
| GET `/v1/usage` | UTC monthly estimated team commitments and remaining budget |
| GET `/metrics` | Prometheus exposition |
| GET `/docs` | Interactive API documentation |

Use `Authorization: Bearer <gateway-key>` for authenticated routes. For the mock demonstration, enter `demo-ai-local` in Swagger's Authorize dialog. The live gateway uses the generated `FREE_GATEWAY_KEY`, **not** the Groq API key.

Example mock request:

```json
{
  "model": "resilient",
  "messages": [
    {"role": "user", "content": "Explain fallback routing."}
  ],
  "max_tokens": 128,
  "stream": false
}
```

The response contains normalized completion data and a `gateway` object with selected provider, target, fallback flag, ordered attempt outcomes, estimated successful-attempt cost and demo flag.

### Routing and quota decisions

- Authenticate the team and reject unauthorized routes before execution.
- Charge one request against the team's token bucket.
- Skip targets with open circuits or insufficient estimated budget; reserve cost atomically before each attempted target.
- Fail over on retryable network failures, timeouts, HTTP 408/429/5xx and eligible malformed responses. Ordinary nonretryable 4xx errors and explicit refusals do not trigger fallback.
- Retain reservations for ambiguous failures that may incur upstream charges; release clearly rejected attempts. Settle successful attempts using provider token counts and configured rates.
- Open a circuit after configured consecutive retryable failures, then allow a single half-open probe after cooldown.
- If quota state is unavailable, fail closed. Return 503 when all eligible upstreams are unavailable; return 429 for an applicable quota rejection.

Estimated budgets use integer micro-USD and heuristic prompt token estimates. They are not exact provider invoices or hard external spend guarantees.

## Validation and measured results

### Mock benchmark — December 23, 2026

Local Docker Compose, Redis-backed quotas, deterministic mock providers, 15 requests per paced scenario with the benchmark script's default 2.1-second scheduled interval.

| Scenario | HTTP 200 | Successful fallbacks | P50 end-to-end | P95 end-to-end |
|---|---:|---:|---:|---:|
| Healthy primary | 15/15 | 0/15 | 9.893 ms | 14.952 ms |
| Simulated 503 outage | 15/15 | 15/15 | 7.106 ms | 9.173 ms |
| Simulated timeout | 15/15 | 15/15 | 9.056 ms | 1,018.850 ms |

A separate unpaced burst of 20 requests at concurrency 10 returned **5 HTTP 200 and 15 expected HTTP 429** responses, consistent with the configured burst capacity. The burst completed in 0.074 s; the completion rate includes rejected requests and is not a sustainable inference throughput estimate.

The results cover a small, local synthetic workload. P95 uses nearest rank; timings include gateway/network overhead and exclude time waiting for the concurrency semaphore. They are not real LLM latency measurements or production load-test results. Prior breaker/quota state can change repeated results.

Reproduce against the mock-only stack:

```powershell
python scripts/benchmark.py --route general --requests 15
python scripts/benchmark.py --route resilient --requests 15
python scripts/benchmark.py --route timeout --requests 15
python scripts/benchmark.py --route general --requests 20 --concurrency 10 --interval 0
```

Allow the team bucket to refill before the burst test. JSON reports are written to `benchmarks/`.

### Live provider validation

| Scenario | Selected provider | Status | Observed end-to-end latency |
|---|---|---|---:|
| Groq cloud-only | GPT-OSS 20B (Groq) | HTTP 200 | 422 ms |
| Ollama local-only | Qwen 2.5 1.5B (Ollama) | HTTP 200 | 6,219 ms |
| Local provider unavailable | Ollama network error → Groq | HTTP 200, fallback true | 2,578 ms |
| Local provider restored | Ollama | HTTP 200, fallback false | 3,313 ms |

These are individual observed requests, not apples-to-apples model performance tests. Free-profile estimated API cost was $0 for the recorded calls. Local compute and electricity are excluded.

**Automated tests:** the original 17-test suite passed on the Windows machine, including the optional Redis integration. Six additional free-provider tests were added; the extended suite passed 22 offline tests in the build environment with the Redis integration test skipped there. Run the full 23-test suite with Redis enabled before publishing the latest revision.

### Observability

- Prometheus scrapes mock and live gateway metrics separately (5-second interval in the demo).
- Grafana live dashboard filters `job="relayllm-live"` and shows requests, failures, provider attempts, fallback activity, estimated cost, token throughput and histogram-derived P95 latency.
- Jaeger receives OpenTelemetry traces with a `gateway.route` parent and one `provider.attempt` child for each attempted upstream. A trace viewed on December 30, 2026 showed two spans with a 184.71 ms overall duration. Provider identity must be checked in span tags; failure reasons are also available through response attempt history and metrics.
- Rate panels may return to zero when idle, and never-created outcome series can show No data. Trace history is transient with the demo's in-memory Jaeger storage.

Screenshots of the live Grafana dashboard, Jaeger trace and failover response are useful portfolio evidence. Include sanitized copies in a `docs/screenshots/` folder if available.

## Tests

Run in a fresh activated terminal, so live configuration and tracing variables do not affect the test app:

```powershell
Remove-Item Env:GATEWAY_CONFIG,Env:REDIS_URL,Env:OTEL_EXPORTER_OTLP_ENDPOINT,Env:OTEL_EXPORTER_OTLP_TRACES_ENDPOINT -ErrorAction SilentlyContinue
$env:TEST_REDIS_URL = "redis://127.0.0.1:6379/15"
python -m unittest discover -s tests -v
```

Use a disposable Redis database for integration tests. The tests cover deterministic failure scenarios, quota isolation, atomic reservations, circuit behavior, validation and provider HTTP contracts without invoking live vendors. GitHub Actions configuration includes a disposable Redis service.

## Repository structure

```text
RelayLLM/
├── app/                    # FastAPI app, routing, adapters, quotas, metrics, tracing
├── config/                 # Demo, free-provider and generic live example policies
├── monitoring/             # Prometheus and Grafana provisioning
├── scripts/                # demo.py, benchmark.py, live_demo.py
├── tests/                  # Gateway, quota, adapters, free-provider and Redis tests
├── benchmarks/             # Generated synthetic benchmark JSON reports
├── .github/workflows/      # CI definition
├── compose.yaml
├── Dockerfile
├── requirements.txt
└── requirements-tracing.txt
```

## Limitations and next steps

The MVP deliberately supports a restricted text-only, non-streaming chat interface, not a transparent fully OpenAI-compatible proxy. Circuit state is process-local and a multi-replica deployment needs distributed coordination. Secrets are supplied via local shell variables; production requires managed secrets, TLS, restricted metrics ingress, hardened images, Redis ACL/TLS, upstream data policies and audit logging. Budget limits are estimates based on configured prices and token counts, with no durable per-attempt reconciliation ledger. Add end-to-end deadlines, concurrency controls, persistent traces, richer error-span attributes, integration tests against approved live vendors and larger realistic load tests before a production deployment.

## Stop the local environment

Use Ctrl+C in the live Uvicorn window for graceful shutdown (or stop its tracked process), then:

```powershell
docker compose stop
docker stop relayllm-redis
```

Close Ollama and the shell containing credentials when finished. Avoid `docker compose down -v` unless intentionally deleting local Docker volumes.

---

