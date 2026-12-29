"""Offline tests: no upstream API keys or paid calls."""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
import httpx
from fastapi.testclient import TestClient
from app.config import Settings, Target
from app.main import create_app
from app.state import MemoryState

BASE = Path(__file__).resolve().parents[1]
KEY = "test-gateway-key-for-offline-tests"
HEADERS = {"Authorization": f"Bearer {KEY}"}

class FreeProviderTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings.model_validate_json((BASE / "config/free.example.json").read_text())
        self.env = patch.dict(os.environ, {"FREE_GATEWAY_KEY": KEY, "GROQ_API_KEY": "fake-test-key", "GROQ_MODEL": "openai/gpt-oss-20b", "OLLAMA_MODEL": "qwen2.5:1.5b"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def request(self, route, handler):
        with TestClient(create_app(self.settings, state=MemoryState(), transport=httpx.MockTransport(handler))) as client:
            return client.post("/v1/chat/completions", headers=HEADERS, json={"model": route, "messages": [{"role": "user", "content": "Hello"}], "max_tokens": 512})

    def groq_success(self, request):
        self.assertEqual(str(request.url), "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(request.headers["authorization"], "Bearer fake-test-key")
        body = json.loads(request.content)
        self.assertEqual(body["model"], "openai/gpt-oss-20b")
        self.assertEqual(body["max_completion_tokens"], 512)
        self.assertEqual(body["reasoning_effort"], "low")
        self.assertFalse(body["stream"])
        return httpx.Response(200, json={"choices": [{"message": {"content": "Groq answer"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}})

    def ollama_success(self, request):
        self.assertEqual(str(request.url), "http://127.0.0.1:11434/api/chat")
        self.assertNotIn("authorization", request.headers)
        body = json.loads(request.content)
        self.assertEqual(body["model"], "qwen2.5:1.5b")
        self.assertEqual(body["options"]["num_predict"], 512)
        return httpx.Response(200, json={"done": True, "message": {"content": "Ollama answer"}, "prompt_eval_count": 10, "eval_count": 4, "done_reason": "stop"})

    def test_groq_primary(self):
        response = self.request("general", self.groq_success)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["gateway"]["provider"], "groq")
        self.assertFalse(data["gateway"]["fallback_used"])
        self.assertEqual(data["gateway"]["estimated_cost_usd"], 0)
        self.assertEqual(data["usage"]["total_tokens"], 15)

    def test_groq_rate_limit_falls_back_to_ollama(self):
        def handler(request):
            if request.url.host == "api.groq.com":
                return httpx.Response(429)
            return self.ollama_success(request)
        response = self.request("general", handler)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["gateway"]["provider"], "ollama")
        self.assertTrue(data["gateway"]["fallback_used"])
        self.assertEqual(data["gateway"]["attempts"][0], {"target": "groq-cloud", "outcome": "upstream_429"})

    def test_local_connection_failure_falls_back_to_groq(self):
        def handler(request):
            if request.url.host == "127.0.0.1":
                raise httpx.ConnectError("simulated connection refused", request=request)
            return self.groq_success(request)
        response = self.request("local-first", handler)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["gateway"]["provider"], "groq")
        self.assertTrue(response.json()["gateway"]["fallback_used"])
        self.assertEqual(response.json()["gateway"]["attempts"][0]["outcome"], "network_error")

    def test_local_only_never_calls_cloud(self):
        response = self.request("local-only", self.ollama_success)
        self.assertEqual(response.json()["gateway"]["provider"], "ollama")
        self.assertFalse(response.json()["gateway"]["fallback_used"])

    def test_invalid_cloud_credentials_not_retried(self):
        def handler(request):
            self.assertEqual(request.url.host, "api.groq.com")
            return httpx.Response(401)
        response = self.request("general", handler)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["error"]["code"], "upstream_rejected")

    def test_groq_requires_key_env(self):
        with self.assertRaises(ValueError):
            Target(kind="groq", model="openai/gpt-oss-20b", input_microusd_per_token=0, output_microusd_per_token=0)
