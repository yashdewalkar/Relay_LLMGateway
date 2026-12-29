import asyncio
import unittest
from pathlib import Path
import json
import time
from fastapi.testclient import TestClient
import httpx
from app.config import Settings, Target
from app.main import create_app
from app.providers import complete
from app.schemas import ChatRequest
from app.state import MemoryState
from app.router import Circuits

BASE=Path(__file__).resolve().parents[1]
def config():
    return Settings.model_validate(json.loads((BASE/"config/demo.json").read_text()))
H={"Authorization":"Bearer demo-ai-local"}
R={"Authorization":"Bearer demo-research-local"}
def payload(model="general",max_tokens=128):
    return {"model":model,"messages":[{"role":"user","content":"Explain fallbacks."}],"max_tokens":max_tokens}

class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.settings=config()
    def client(self):
        return TestClient(create_app(self.settings))
    def test_primary_and_usage(self):
        with self.client() as c:
            res=c.post("/v1/chat/completions",json=payload(),headers=H)
            self.assertEqual(res.status_code,200)
            self.assertEqual(res.json()["gateway"]["target"],"mock-primary")
            self.assertFalse(res.json()["gateway"]["fallback_used"])
            self.assertEqual(res.headers["x-request-id"],res.json()["id"])
            self.assertGreater(c.get("/v1/usage",headers=H).json()["estimated_committed_usd"],0)
            self.assertEqual(c.get("/v1/usage",headers=R).json()["estimated_committed_usd"],0)
    def test_fallback(self):
        with self.client() as c:
            res=c.post("/v1/chat/completions",json=payload("resilient"),headers=H)
            self.assertEqual(res.status_code,200)
            g=res.json()["gateway"]
            self.assertTrue(g["fallback_used"])
            self.assertEqual(g["target"],"mock-backup")
            self.assertEqual(g["attempts"][0]["outcome"],"upstream_503")
    def test_all_down(self):
        with self.client() as c:
            res=c.post("/v1/chat/completions",json=payload("all-down"),headers=H)
            self.assertEqual(res.status_code,503)
            self.assertEqual(res.json()["error"]["code"],"providers_unavailable")
    def test_timeout_fallback(self):
        self.settings.timeout_seconds=0.02
        with self.client() as c:
            res=c.post("/v1/chat/completions",json=payload("timeout"),headers=H)
            self.assertEqual(res.status_code,200)
            self.assertEqual(res.json()["gateway"]["attempts"][0]["outcome"],"timeout")
    def test_rate_limit_isolated(self):
        self.settings.teams["engineering"].rpm=1
        self.settings.teams["engineering"].burst=1
        with self.client() as c:
            self.assertEqual(c.post("/v1/chat/completions",json=payload(),headers=H).status_code,200)
            self.assertEqual(c.post("/v1/chat/completions",json=payload(),headers=H).json()["error"]["code"],"rate_limit")
            self.assertEqual(c.post("/v1/chat/completions",json=payload(),headers=R).status_code,200)
    def test_budget_rejects_before_call(self):
        self.settings.teams["engineering"].monthly_budget_microusd=1
        with self.client() as c:
            res=c.post("/v1/chat/completions",json=payload(),headers=H)
            self.assertEqual(res.json()["error"]["code"],"budget_limit")
            self.assertNotIn('relay_provider_attempts_total{',c.get("/metrics").text)
    def test_budget_skips_to_cheaper_target(self):
        self.settings.targets["mock-backup"].input_microusd_per_token=0
        self.settings.targets["mock-backup"].output_microusd_per_token=0
        self.settings.teams["engineering"].monthly_budget_microusd=0
        with self.client() as c:
            res=c.post("/v1/chat/completions",json=payload(),headers=H)
            self.assertEqual(res.status_code,200)
            self.assertEqual(res.json()["gateway"]["attempts"][0]["outcome"],"budget_skipped")
    def test_unauthorized_and_route_permission(self):
        with self.client() as c:
            self.assertEqual(c.post("/v1/chat/completions",json=payload()).status_code,401)
            self.assertEqual(c.post("/v1/chat/completions",json=payload("all-down"),headers=R).status_code,403)
    def test_circuit_open(self):
        with self.client() as c:
            for _ in range(2):
                self.assertEqual(c.post("/v1/chat/completions",json=payload("resilient"),headers=H).status_code,200)
            third=c.post("/v1/chat/completions",json=payload("resilient"),headers=H).json()
            self.assertEqual(third["gateway"]["attempts"][0]["outcome"],"circuit_open")
    def test_bad_request_no_fallback(self):
        self.settings.targets["mock-primary"].mock_mode="bad_request"
        with self.client() as c:
            res=c.post("/v1/chat/completions",json=payload(),headers=H)
            self.assertEqual(res.status_code,502)
            self.assertNotIn('target="mock-backup"',c.get("/metrics").text)
            self.assertEqual(c.get("/v1/usage",headers=H).json()["estimated_committed_usd"],0)
    def test_uncertain_failure_keeps_reservation(self):
        with self.client() as c:
            res=c.post("/v1/chat/completions",json=payload("all-down"),headers=H)
            self.assertEqual(res.status_code,503)
            self.assertGreater(c.get("/v1/usage",headers=H).json()["estimated_committed_usd"],0)
    def test_metrics_and_validation(self):
        with self.client() as c:
            self.assertEqual(c.get("/ready").status_code,200)
            c.post("/v1/chat/completions",json=payload("resilient"),headers=H)
            self.assertIn('relay_fallbacks_total{route="resilient"} 1',c.get("/metrics").text)
            self.assertIn('relay_provider_latency_seconds_bucket',c.get("/metrics").text)
            invalid=payload()|{"stream":True}
            self.assertEqual(c.post("/v1/chat/completions",json=invalid,headers=H).status_code,422)
    def test_state_outage_fails_closed(self):
        class Broken(MemoryState):
            async def allow(self,*args): raise ConnectionError()
        with TestClient(create_app(self.settings,state=Broken())) as c:
            self.assertEqual(c.post("/v1/chat/completions",json=payload(),headers=H).json()["error"]["code"],"quota_store_unavailable")
            self.assertNotIn('relay_provider_attempts_total{',c.get("/metrics").text)

class StateTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_reservation(self):
        state=MemoryState()
        results=await asyncio.gather(*(state.reserve("a","2026-12",50,100) for _ in range(20)))
        self.assertEqual(sum(results),2)
        self.assertEqual(await state.usage("a","2026-12"),100)
        self.assertEqual(await state.usage("b","2026-12"),0)
        await state.settle("a","2026-12",50,20)
        self.assertEqual(await state.usage("a","2026-12"),70)
    async def test_circuit_half_open_single_probe(self):
        c=Circuits(1,0.01)
        c.failure("a")
        self.assertFalse(c.admit("a"))
        await asyncio.sleep(0.03)
        self.assertTrue(c.admit("a"))
        self.assertFalse(c.admit("a"))
        c.success("a")
        self.assertTrue(c.admit("a"))

class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_provider_normalization(self):
        import os
        from unittest.mock import patch
        for kind in ("openai","anthropic","ollama"):
            def handler(request):
                body=json.loads(request.content)
                self.assertEqual(body["model"],"test-model")
                if kind=="openai":
                    self.assertEqual(request.url.path,"/v1/chat/completions")
                    self.assertEqual(body["max_completion_tokens"],128)
                    return httpx.Response(200,json={"choices":[{"message":{"content":"hello"},"finish_reason":"stop"}],"usage":{"prompt_tokens":10,"completion_tokens":3}})
                if kind=="anthropic":
                    self.assertEqual(body["system"],"Be concise.")
                    self.assertEqual(request.headers["x-api-key"],"test-key")
                    return httpx.Response(200,json={"content":[{"type":"text","text":"hello"}],"usage":{"input_tokens":10,"output_tokens":3},"stop_reason":"end_turn"})
                self.assertFalse(body["stream"])
                self.assertEqual(body["options"]["num_predict"],128)
                return httpx.Response(200,json={"done":True,"message":{"content":"hello"},"prompt_eval_count":10,"eval_count":3,"done_reason":"stop"})
            target=Target(kind=kind,model="test-model",key_env="TEST_PROVIDER_KEY",input_microusd_per_token=1,output_microusd_per_token=2)
            request=ChatRequest(messages=[{"role":"system","content":"Be concise."},{"role":"user","content":"Hello"}])
            with patch.dict(os.environ,{"TEST_PROVIDER_KEY":"test-key"}):
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                    result=await complete(client,target,request)
                    self.assertEqual((result.text,result.input_tokens,result.output_tokens),("hello",10,3))
if __name__=="__main__": unittest.main()
