"""RelayLLM local-demo benchmark. Run against the mock-only Docker Compose stack."""
from __future__ import annotations

import argparse
import asyncio
import collections
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
from statistics import median
from time import perf_counter

import httpx


def percentile(values: list[float], p: float) -> float | None:
    """Nearest-rank percentile; small samples have low precision."""
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(p * len(ordered)) - 1)], 3)


def summarize(records: list[dict], elapsed: float) -> dict:
    successful = [r for r in records if r["status"] == 200]
    statuses = collections.Counter(str(r["status"]) for r in records)
    errors = collections.Counter(r["error"] for r in records if r.get("error"))
    targets = collections.Counter(r["target"] for r in successful if r.get("target"))
    latency = [r["latency_ms"] for r in records]
    success_latency = [r["latency_ms"] for r in successful]
    return {
        "requests": len(records),
        "successful": len(successful),
        "success_pct": round(100 * len(successful) / len(records), 2),
        "http_status_counts": dict(statuses),
        "error_counts": dict(errors),
        "successful_target_counts": dict(targets),
        "successful_fallback_responses": sum(r.get("fallback_used") is True for r in successful),
        "successful_fallback_pct": round(
            100 * sum(r.get("fallback_used") is True for r in successful) / len(successful), 2
        ) if successful else None,
        "elapsed_seconds": round(elapsed, 3),
        "completed_requests_per_second": round(len(records) / elapsed, 3),
        "all_responses_p50_ms": round(median(latency), 3),
        "all_responses_p95_ms": percentile(latency, 0.95),
        "successful_responses_p50_ms": round(median(success_latency), 3) if success_latency else None,
        "successful_responses_p95_ms": percentile(success_latency, 0.95),
    }


async def run(args: argparse.Namespace) -> dict:
    key = os.getenv("DEMO_AI_KEY", "demo-ai-local")
    headers = {"Authorization": f"Bearer {key}"}
    limits = httpx.Limits(max_connections=args.concurrency, max_keepalive_connections=args.concurrency)
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8000",
        headers=headers,
        timeout=15,
        trust_env=False,
        limits=limits,
    ) as client:
        health = await client.get("/health")
        health.raise_for_status()
        if not health.json().get("demo"):
            raise SystemExit("Refusing to benchmark a non-demo gateway.")
        ready = await client.get("/ready")
        ready.raise_for_status()
        models = await client.get("/v1/models")
        models.raise_for_status()
        aliases = {m["id"] for m in models.json()["data"]}
        if not {"general", "resilient", "timeout", "all-down"}.issubset(aliases):
            raise SystemExit("Expected the original mock-only demo routes. Start the original Docker Compose stack.")
        semaphore = asyncio.Semaphore(args.concurrency)
        payload = {
            "model": args.route,
            "messages": [{"role": "user", "content": "Explain an LLM gateway in one sentence."}],
            "max_tokens": 64,
            "stream": False,
        }

        async def request(index: int, start: float) -> dict:
            # Schedule starts, not completions; semaphore bounds simultaneous sends.
            await asyncio.sleep(max(0, start + index * args.interval - perf_counter()))
            async with semaphore:
                then = perf_counter()
                record = {"request": index + 1}
                try:
                    response = await client.post("/v1/chat/completions", json=payload)
                    record["latency_ms"] = round((perf_counter() - then) * 1000, 3)
                    record["status"] = response.status_code
                    try:
                        body = response.json()
                    except ValueError:
                        body = {}
                    if response.status_code == 200:
                        gateway = body.get("gateway", {})
                        record["target"] = gateway.get("target")
                        record["provider"] = gateway.get("provider")
                        record["fallback_used"] = gateway.get("fallback_used")
                        record["attempts"] = gateway.get("attempts", [])
                    else:
                        record["error"] = body.get("error", {}).get("code", "unknown_http_error")
                except httpx.RequestError as exc:
                    record.update(
                        latency_ms=round((perf_counter() - then) * 1000, 3),
                        status="transport_error",
                        error=type(exc).__name__,
                    )
                print(f'{record["request"]:>3}/{args.requests}  {str(record["status"]):>15}  '
                      f'{record["latency_ms"]:>9.3f} ms  {record.get("target") or record.get("error", "")}',
                      flush=True)
                return record

        started_utc = datetime.now(timezone.utc).isoformat()
        start = perf_counter()
        records = await asyncio.gather(*(request(i, start) for i in range(args.requests)))
        elapsed = perf_counter() - start
        return {
            "started_utc": started_utc,
            "route": args.route,
            "concurrency": args.concurrency,
            "scheduled_interval_seconds": args.interval,
            "notes": [
                "Mock-only local demo; no real LLM performance conclusion is implied.",
                "Per-request latency includes network and gateway processing, but not time waiting for the concurrency semaphore.",
                "P95 uses nearest rank. Small samples are imprecise.",
                "Throughput includes pacing and concurrency limits; HTTP 429 is intentional in burst tests.",
                "Circuit breaker state is shared by requests within this gateway process; prior traffic can change results.",
            ],
            "summary": summarize(records, elapsed),
            "records": records,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--route", choices=["general", "resilient", "timeout", "all-down"], default="general")
    parser.add_argument("--requests", type=int, default=15)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--interval", type=float, default=2.1, help="Scheduled seconds between requests; 0 for burst.")
    args = parser.parse_args()
    if not 1 <= args.requests <= 500 or not 1 <= args.concurrency <= 50 or not math.isfinite(args.interval) or args.interval < 0:
        parser.error("Requests must be 1–500; concurrency 1–50; interval finite and nonnegative.")
    try:
        result = asyncio.run(run(args))
    except httpx.HTTPError as exc:
        raise SystemExit(f"Gateway preflight failed: {exc}") from exc
    summary = result["summary"]
    print("\nSUMMARY\n" + json.dumps(summary, indent=2))
    reports = Path("benchmarks")
    reports.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = reports / f"benchmark_{args.route}_{stamp}.json"
    output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"Report saved: {output}")


if __name__ == "__main__":
    main()
