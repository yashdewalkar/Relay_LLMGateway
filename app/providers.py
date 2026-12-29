from dataclasses import dataclass
import asyncio
import os
import httpx
from .config import Target
from .schemas import ChatRequest

@dataclass
class Completion:
    text: str
    input_tokens: int
    output_tokens: int
    finish_reason: str = "stop"

    def __post_init__(self):
        if not isinstance(self.text,str) or self.input_tokens < 0 or self.output_tokens < 0:
            raise ValueError("Malformed provider response")

class ProviderError(Exception):
    def __init__(self,kind,retryable,uncertain=True):
        self.kind=kind
        self.retryable=retryable
        self.uncertain=uncertain
        super().__init__(kind)

def estimate_input(request:ChatRequest) -> int:
    # Heuristic, not a model tokenizer or guaranteed upper bound.
    return sum(len(m.content.encode("utf-8"))+12 for m in request.messages)+16

def normalize_finish(reason):
    return "length" if reason in ("length","max_tokens") else "stop" if reason in ("stop","end_turn","stop_sequence") else "content_filter" if reason in ("content_filter","refusal") else "stop"

async def complete(client:httpx.AsyncClient,target:Target,request:ChatRequest) -> Completion:
    if target.kind=="mock":
        mode=target.mock_mode
        if mode=="timeout":
            await asyncio.sleep(600)
        if mode=="unavailable": raise ProviderError("upstream_503",True)
        if mode=="rate_limit": raise ProviderError("upstream_429",True,False)
        if mode=="bad_request": raise ProviderError("upstream_400",False,False)
        return Completion("Demo response from "+target.model_id()+". No real LLM was called.",estimate_input(request)//2,max(1,min(16,request.max_tokens)))
    model=target.model_id()
    key=os.getenv(target.key_env or "")
    if target.kind in ("openai","anthropic","groq") and not key:
        raise ProviderError("missing_credentials",False,False)
    messages=[m.model_dump() for m in request.messages]
    headers={}
    if target.kind in ("openai","groq"):
        url=target.url or ("https://api.groq.com/openai/v1/chat/completions" if target.kind=="groq" else "https://api.openai.com/v1/chat/completions")
        headers={"Authorization":f"Bearer {key}"}
        body={"model":model,"messages":messages,"max_completion_tokens":request.max_tokens,"stream":False}
        if target.kind=="groq" and model.startswith("openai/gpt-oss-"):
            body["reasoning_effort"]="low"
    elif target.kind=="anthropic":
        url=target.url or "https://api.anthropic.com/v1/messages"
        headers={"x-api-key":key,"anthropic-version":"2023-06-01"}
        body={"model":model,"messages":[m for m in messages if m["role"]!="system"],"max_tokens":request.max_tokens}
        if messages[0]["role"]=="system": body["system"]=messages[0]["content"]
    else:
        url=target.url or "http://localhost:11434/api/chat"
        body={"model":model,"messages":messages,"stream":False,"options":{"num_predict":request.max_tokens}}
        if key: headers["Authorization"]=f"Bearer {key}"
    try:
        response=await client.post(url,headers=headers,json=body)
    except httpx.TimeoutException as exc:
        raise ProviderError("timeout",True) from exc
    except httpx.RequestError as exc:
        raise ProviderError("network_error",True) from exc
    status=response.status_code
    if status>=400:
        retryable=status in (408,429) or 500<=status<=599
        raise ProviderError(f"upstream_{status}",retryable, status==408 or status>=500)
    if status>=300: raise ProviderError("unexpected_status",False)
    explicit_refusal=False
    try:
        data=response.json()
        if target.kind in ("openai","groq"):
            choice=data["choices"][0]
            message=choice["message"]
            explicit_refusal=bool(message.get("refusal") or choice.get("finish_reason")=="content_filter")
            if message.get("refusal"):
                return Completion(message["refusal"],int(data["usage"]["prompt_tokens"]),int(data["usage"]["completion_tokens"]),"content_filter")
            usage=data["usage"]
            return Completion(message["content"] or "",int(usage["prompt_tokens"]),int(usage["completion_tokens"]),normalize_finish(choice.get("finish_reason")))
        if target.kind=="anthropic":
            explicit_refusal=data.get("stop_reason")=="refusal"
            usage=data["usage"]
            # Cache-related input counts are included conservatively at full configured rate.
            n=int(usage["input_tokens"])+int(usage.get("cache_read_input_tokens",0))+int(usage.get("cache_creation_input_tokens",0))
            return Completion("".join(x["text"] for x in data["content"] if x["type"]=="text"),n,int(usage["output_tokens"]),normalize_finish(data.get("stop_reason")))
        if data.get("done") is not True: raise ValueError("Partial Ollama response")
        return Completion(data["message"]["content"],int(data["prompt_eval_count"]),int(data["eval_count"]),normalize_finish(data.get("done_reason")))
    except (KeyError,ValueError,TypeError,IndexError) as exc:
        raise ProviderError("invalid_response",not explicit_refusal) from exc
