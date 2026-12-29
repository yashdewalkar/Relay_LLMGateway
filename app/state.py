"""Quota state; monetary values are integer microdollars (USD × 1,000,000)."""
import asyncio
import time
from collections import defaultdict
from datetime import datetime, timezone

def month_key() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")

class MemoryState:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.buckets = {}
        self.spent = defaultdict(int)

    async def allow(self, team, rpm, burst):
        async with self.lock:
            now = time.monotonic()
            tokens, last = self.buckets.get(team, (float(burst), now))
            tokens = min(burst, tokens + max(0, now-last)*rpm/60)
            allowed = tokens >= 1
            self.buckets[team] = (tokens-int(allowed), now)
            return allowed

    async def reserve(self, team, period, amount, limit):
        async with self.lock:
            key = team, period
            if self.spent[key]+amount > limit:
                return False
            self.spent[key] += amount
            return True

    async def settle(self, team, period, reserved, actual):
        async with self.lock:
            self.spent[team,period] += actual-reserved

    async def usage(self, team, period):
        async with self.lock:
            return self.spent[team,period]

    async def ping(self): return True
    async def close(self): pass

# Redis TIME avoids application-clock skew; evaluation makes refill/debit atomic.
RL_SCRIPT = """
local t=redis.call('TIME')
local now=tonumber(t[1])+tonumber(t[2])/1000000
local v=redis.call('HMGET',KEYS[1],'tokens','last')
local burst=tonumber(ARGV[1])
local rate=tonumber(ARGV[2])/60
local tokens=math.min(burst,(tonumber(v[1]) or burst)+math.max(0,now-(tonumber(v[2]) or now))*rate)
local allowed=0
if tokens>=1 then tokens=tokens-1; allowed=1 end
redis.call('HSET',KEYS[1],'tokens',tostring(tokens),'last',tostring(now))
redis.call('EXPIRE',KEYS[1],math.ceil(burst/rate)+60)
return allowed
"""
RESERVE_SCRIPT = """
local used=tonumber(redis.call('GET',KEYS[1]) or '0')
local amount=tonumber(ARGV[1])
if used+amount>tonumber(ARGV[2]) then return 0 end
redis.call('INCRBY',KEYS[1],amount)
redis.call('EXPIRE',KEYS[1],3888000)
return 1
"""
SETTLE_SCRIPT = """
redis.call('INCRBY',KEYS[1],ARGV[1])
redis.call('EXPIRE',KEYS[1],3888000)
return 1
"""

class RedisState:
    def __init__(self,url):
        from redis.asyncio import Redis
        from redis.retry import Retry
        from redis.backoff import NoBackoff
        # Never blindly retry non-idempotent quota mutations after a lost reply.
        self.redis=Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2, retry=Retry(NoBackoff(),0))

    @staticmethod
    def budget_key(team,period): return f"relayllm:budget:{team}:{period}"
    async def allow(self,team,rpm,burst):
        return bool(await self.redis.eval(RL_SCRIPT,1,f"relayllm:bucket:{team}",burst,rpm))
    async def reserve(self,team,period,amount,limit):
        return bool(await self.redis.eval(RESERVE_SCRIPT,1,self.budget_key(team,period),amount,limit))
    async def settle(self,team,period,reserved,actual):
        await self.redis.eval(SETTLE_SCRIPT,1,self.budget_key(team,period),actual-reserved)
    async def usage(self,team,period):
        return int(await self.redis.get(self.budget_key(team,period)) or 0)
    async def ping(self): return await self.redis.ping()
    async def close(self): await self.redis.aclose()
