"""One live, non-streaming request to the free-provider gateway."""
import argparse
import json
import os
import time
import httpx

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--route", default="general", choices=("general", "cloud-only", "local-only", "local-first"))
    parser.add_argument("--url", default="http://127.0.0.1:8001")
    args = parser.parse_args()
    key = os.environ.get("FREE_GATEWAY_KEY")
    if not key:
        parser.error("Set FREE_GATEWAY_KEY in this terminal.")
    payload = {
        "model": args.route,
        "messages": [{"role": "user", "content": "In one sentence, explain why an LLM gateway uses fallback routing."}],
        "max_tokens": 512,
        "stream": False
    }
    try:
        with httpx.Client(base_url=args.url, headers={"Authorization": f"Bearer {key}"}, trust_env=False, timeout=200) as client:
            started = time.monotonic()
            response = client.post("/v1/chat/completions", json=payload)
            elapsed_ms = round((time.monotonic() - started) * 1000, 3)
            print(f"{args.route}: HTTP {response.status_code} ({elapsed_ms} ms)")
            data = response.json()
            if response.is_error:
                print(json.dumps(data.get("error", {}), indent=2))
                return 1
            answer = data["choices"][0]["message"]["content"]
            result = {**data["gateway"], "model": data["model"], "usage": data["usage"], "finish_reason": data["choices"][0]["finish_reason"], "answer": answer}
            print(json.dumps(result, indent=2, ensure_ascii=True))
            if not answer or not answer.strip():
                print("No answer text was returned; inspect finish_reason before claiming success.")
                return 1
            return 0
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        print(f"Request failed: {type(exc).__name__}")
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
