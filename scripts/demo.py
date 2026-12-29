"""Send a few requests to a running demo gateway; no paid API calls."""
import os
import json
import httpx
BASE=os.getenv("GATEWAY_URL","http://127.0.0.1:8000")
KEY=os.getenv("DEMO_AI_KEY","demo-ai-local")
with httpx.Client(base_url=BASE,headers={"Authorization":f"Bearer {KEY}"},trust_env=False,timeout=10) as client:
    for route in ("general","resilient","timeout","all-down"):
        res=client.post("/v1/chat/completions",json={"model":route,"messages":[{"role":"user","content":"Explain what an LLM gateway does."}]})
        print(f"\n{route}: HTTP {res.status_code}")
        print(json.dumps(res.json().get("gateway",res.json().get("error")),indent=2))
    print("\nEstimated monthly usage:")
    print(json.dumps(client.get("/v1/usage").json(),indent=2))
