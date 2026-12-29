from __future__ import annotations
import asyncio
import math
import time
from collections import defaultdict
from dataclasses import dataclass
import httpx
from .providers import complete, estimate_input, ProviderError
from .state import month_key

@dataclass
class Circuit:
    failures:int=0
    until:float=0
    probing:bool=False

class Circuits:
    """Process-local closed/open/half-open breaker; one probe after cooldown."""
    def __init__(self,threshold,cooldown):
        self.threshold=threshold
        self.cooldown=cooldown
        self.states=defaultdict(Circuit)
    def admit(self,target):
        c=self.states[target]
        if c.until:
            if time.monotonic()<c.until or c.probing: return False
            c.probing=True
        return True
    def release(self,target):
        self.states[target].probing=False
    def success(self,target):
        self.states[target]=Circuit()
    def failure(self,target):
        c=self.states[target]
        c.failures+=1
        if c.probing or c.failures>=self.threshold:
            c.until=time.monotonic()+self.cooldown
        c.probing=False

class GatewayError(Exception):
    def __init__(self,status,code,message):
        self.status=status
        self.code=code
        self.message=message
        super().__init__(message)

def cost(input_tokens,output_tokens,target):
    return math.ceil(input_tokens*target.input_microusd_per_token+output_tokens*target.output_microusd_per_token)

class Router:
    def __init__(self,settings,state,metrics,tracer,client):
        self.settings=settings
        self.state=state
        self.metrics=metrics
        self.tracer=tracer
        self.client=client
        self.breakers=Circuits(settings.circuit_failures,settings.circuit_cooldown_seconds)

    async def state_call(self,method,*args):
        try:
            return await getattr(self.state,method)(*args)
        except Exception as exc:
            raise GatewayError(503,"quota_store_unavailable","Quota service unavailable") from exc

    async def chat(self,team,request,request_id):
        policy=self.settings.teams[team]
        route=request.model
        if route not in policy.allowed_routes:
            raise GatewayError(403,"route_not_allowed","This route is not enabled for your team")
        try:
            with self.tracer.span("gateway.route",{"route":route,"request.id":request_id}):
                result=await self._route(team,policy,request,request_id)
            self.metrics.requests[route,"success"]+=1
            return result
        except GatewayError as exc:
            self.metrics.requests[route,exc.code]+=1
            raise

    async def _route(self,team,policy,request,request_id):
        route=request.model
        if not await self.state_call("allow",team,policy.rpm,policy.burst):
            raise GatewayError(429,"rate_limit","Team request rate limit exceeded")
        period=month_key()
        history=[]
        blocked_by_budget=False
        for position,name in enumerate(self.settings.routes[route]):
            target=self.settings.targets[name]
            if not self.breakers.admit(name):
                history.append({"target":name,"outcome":"circuit_open"})
                continue
            reserved=cost(estimate_input(request),request.max_tokens,target)
            try:
                allowed=await self.state_call("reserve",team,period,reserved,policy.monthly_budget_microusd)
            except BaseException:
                self.breakers.release(name)
                raise
            if not allowed:
                self.breakers.release(name)
                blocked_by_budget=True
                history.append({"target":name,"outcome":"budget_skipped"})
                continue
            started=time.monotonic()
            if position>0: self.metrics.fallbacks[route]+=1
            try:
                with self.tracer.span("provider.attempt",{"target":name,"provider":target.kind}) as span:
                    try:
                        async with asyncio.timeout(self.settings.timeout_seconds):
                            completion=await complete(self.client,target,request)
                    except TimeoutError as exc:
                        raise ProviderError("timeout",True) from exc
                    if span: span.set_attribute("outcome","success")
            except ProviderError as exc:
                self.metrics.attempts[name,exc.kind]+=1
                history.append({"target":name,"outcome":exc.kind})
                if exc.retryable: self.breakers.failure(name)
                else: self.breakers.release(name)
                # Retain pessimistic reservation on ambiguous failures. No blind refund.
                if not exc.uncertain:
                    await self.state_call("settle",team,period,reserved,0)
                else:
                    self.metrics.cost[name]+=reserved
                if not exc.retryable:
                    raise GatewayError(502,"upstream_rejected","Provider rejected the request; fallback not attempted") from exc
                continue
            except BaseException:
                # A cancelled call may still be billed. Keep reservation and release probe.
                self.breakers.release(name)
                self.metrics.cost[name]+=reserved
                raise
            finally:
                self.metrics.observe(name,time.monotonic()-started)
            self.breakers.success(name)
            self.metrics.attempts[name,"success"]+=1
            actual=cost(completion.input_tokens,completion.output_tokens,target)
            await self.state_call("settle",team,period,reserved,actual)
            self.metrics.cost[name]+=actual
            self.metrics.tokens[name,"input"]+=completion.input_tokens
            self.metrics.tokens[name,"output"]+=completion.output_tokens
            history.append({"target":name,"outcome":"success"})
            return {
                "id":request_id,"object":"chat.completion","created":int(time.time()),"model":target.model_id(),
                "choices":[{"index":0,"message":{"role":"assistant","content":completion.text},"finish_reason":completion.finish_reason}],
                "usage":{"prompt_tokens":completion.input_tokens,"completion_tokens":completion.output_tokens,"total_tokens":completion.input_tokens+completion.output_tokens},
                "gateway":{"route":route,"provider":target.kind,"target":name,"fallback_used":position>0,"attempts":history,"estimated_cost_usd":actual/1_000_000,"demo":self.settings.demo}
            }
        if blocked_by_budget:
            raise GatewayError(429,"budget_limit","No reachable target fits the remaining estimated budget")
        raise GatewayError(503,"providers_unavailable","All eligible providers are temporarily unavailable")
