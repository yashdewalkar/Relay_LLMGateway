"""Optional integration test; point at a disposable Redis database."""
import asyncio
import os
import unittest
import uuid
from app.state import RedisState

@unittest.skipUnless(os.getenv("TEST_REDIS_URL"),"TEST_REDIS_URL unset (Redis integration not run)")
class RedisIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_atomic_quota_across_clients(self):
        first=RedisState(os.environ["TEST_REDIS_URL"])
        second=RedisState(os.environ["TEST_REDIS_URL"])
        team="test-"+uuid.uuid4().hex
        period="test"
        try:
            results=await asyncio.gather(*((first if i%2 else second).reserve(team,period,50,100) for i in range(20)))
            self.assertEqual(sum(results),2)
            self.assertEqual(await second.usage(team,period),100)
            await first.settle(team,period,50,10)
            self.assertEqual(await second.usage(team,period),60)
            grants=await asyncio.gather(*((first if i%2 else second).allow(team,1,3) for i in range(20)))
            self.assertEqual(sum(grants),3)
        finally:
            await first.redis.delete(first.budget_key(team,period),f"relayllm:bucket:{team}")
            await first.close()
            await second.close()
