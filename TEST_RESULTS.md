# Validation record

Executed in Python 3.12 with FastAPI 0.141.1, httpx 0.28.1 and Pydantic 2.13.4.

- Automated suite: **16 passed, 1 skipped** (Redis integration requires a live Redis instance).
- Started Uvicorn on loopback and verified actual HTTP responses with scripts/demo.py:
  - general: 200, mock-primary, no fallback.
  - resilient: 200, mock-backup after simulated upstream 503.
  - timeout: 200, mock-backup after enforced timeout.
  - all-down: 503, providers_unavailable.
  - v1/usage: nonzero estimated committed usage.
- Demo and live example configuration validated with Pydantic. Compose, provisioning and CI YAML parsed; dashboard JSON parsed.

Not validated in this environment: Redis Lua runtime, Docker Compose containers, Grafana rendering, OTLP export, and live vendor calls. Mock transport verifies the provider request/response mappings, but not real model behavior or current prices. A GitHub Actions configuration and an optional Redis integration test are included to support follow-up validation. No load/performance benchmark or production certification has been performed.
