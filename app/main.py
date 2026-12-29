from contextlib import asynccontextmanager
import hmac
import logging
import json
import os
import uuid
import httpx
from fastapi import FastAPI, Depends, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from .config import load_settings
from .metrics import Metrics
from .state import MemoryState, RedisState, month_key
from .tracing import Tracer
from .router import GatewayError, Router
from .schemas import ChatRequest

log=logging.getLogger("uvicorn.error")
bearer=HTTPBearer(auto_error=False)

def create_app(settings=None, state=None, transport=None):
    settings=settings or load_settings()
    keys={}
    for name,policy in settings.teams.items():
        key=os.getenv(policy.key_env) or (policy.demo_key if settings.demo else None)
        if not key or (not settings.demo and len(key)<24):
            raise RuntimeError(f"Set a strong key in {policy.key_env}")
        if key in keys.values():
            raise RuntimeError("Team keys must be unique")
        keys[name]=key
    if not settings.demo and state is None and not os.getenv("REDIS_URL"):
        raise RuntimeError("Live configuration requires REDIS_URL")
    @asynccontextmanager
    async def lifespan(app):
        quota=state or (RedisState(os.environ["REDIS_URL"]) if os.getenv("REDIS_URL") else MemoryState())
        metrics=Metrics()
        tracer=Tracer()
        async with httpx.AsyncClient(transport=transport,follow_redirects=False,trust_env=False,timeout=None) as client:
            app.state.router=Router(settings,quota,metrics,tracer,client)
            app.state.quota=quota
            app.state.metrics=metrics
            try:
                yield
            finally:
                await quota.close()
                tracer.close()
    app=FastAPI(title="RelayLLM",version="0.1.0",description="Text-only, non-streaming multi-provider gateway. Demo requests do not call real providers.",lifespan=lifespan)

    async def auth(credentials:HTTPAuthorizationCredentials|None=Depends(bearer)):
        if credentials:
            for name,key in keys.items():
                if hmac.compare_digest(credentials.credentials.encode("utf-8"),key.encode("utf-8")): return name
        raise GatewayError(401,"unauthorized","Valid gateway API key required")

    @app.middleware("http")
    async def request_id(request,call_next):
        request.state.request_id="chatcmpl-"+uuid.uuid4().hex
        response=await call_next(request)
        response.headers["X-Request-ID"]=request.state.request_id
        return response

    @app.exception_handler(GatewayError)
    async def errors(request:Request,exc:GatewayError):
        headers={"WWW-Authenticate":"Bearer"} if exc.status==401 else {}
        return JSONResponse(status_code=exc.status,headers=headers,content={"error":{"code":exc.code,"message":exc.message,"request_id":request.state.request_id}})

    @app.exception_handler(RequestValidationError)
    async def validation(request,exc):
        # Never echo raw prompts/keys from validation errors.
        return JSONResponse(status_code=422,content={"error":{"code":"invalid_request","message":"Use a valid text-only chat request (see /docs).","request_id":request.state.request_id}})

    @app.get("/health")
    async def health():
        return {"status":"ok","demo":settings.demo}

    @app.get("/ready")
    async def ready():
        try: await app.state.router.state_call("ping")
        except GatewayError: return JSONResponse({"status":"unavailable"},status_code=503)
        return {"status":"ready"}

    @app.get("/v1/models")
    async def models(team=Depends(auth)):
        return {"object":"list","data":[{"id":r,"object":"model","owned_by":"relayllm"} for r in settings.teams[team].allowed_routes]}

    @app.get("/v1/usage")
    async def usage(team=Depends(auth)):
        period=month_key()
        amount=await app.state.router.state_call("usage",team,period)
        limit=settings.teams[team].monthly_budget_microusd
        return {"team":team,"period_utc":period,"estimated_committed_usd":amount/1_000_000,"monthly_budget_usd":limit/1_000_000,"remaining_estimated_usd":max(0,limit-amount)/1_000_000}

    @app.get("/metrics",include_in_schema=False)
    async def metrics():
        return PlainTextResponse(app.state.metrics.render(),media_type="text/plain; version=0.0.4")

    @app.post("/v1/chat/completions")
    async def chat(body:ChatRequest,request:Request,team=Depends(auth)):
        rid=request.state.request_id
        try:
            result=await app.state.router.chat(team,body,rid)
            log.info(json.dumps({"event":"completion","request_id":rid,"team":team,"route":body.model,"target":result["gateway"]["target"],"fallback":result["gateway"]["fallback_used"]}))
            return result
        except GatewayError as exc:
            log.info(json.dumps({"event":"gateway_error","request_id":rid,"team":team,"code":exc.code}))
            raise
    return app

app=create_app()
