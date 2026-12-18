"""Bounded Valkey queue with persisted handoff claims and retry timing."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Literal, cast

from redis.asyncio import Redis

from .adapters import Document

_ADMIT = """
if redis.call('EXISTS', KEYS[5]) == 1 or redis.call('HEXISTS', KEYS[1], ARGV[1]) == 1 then return 0 end
local used = tonumber(redis.call('GET', KEYS[3]) or 0)
local size = string.len(ARGV[2])
if used + size > tonumber(ARGV[4]) then return -1 end
redis.call('HSET', KEYS[1], ARGV[1], ARGV[2])
redis.call('ZADD', KEYS[2], ARGV[3], ARGV[1])
redis.call('INCRBY', KEYS[3], size)
redis.call('SET', KEYS[5], '1', 'EX', ARGV[5])
for index = 1, 4 do redis.call('EXPIRE', KEYS[index], ARGV[5] * 2) end
return 1
"""

_CLAIM = """
local due = redis.call('ZRANGEBYSCORE', KEYS[2], '-inf', ARGV[1], 'LIMIT', 0, 1)
if #due == 0 then return nil end
local id = due[1]
local raw = redis.call('HGET', KEYS[1], id)
if not raw then
  redis.call('ZREM', KEYS[2], id)
  redis.call('HDEL', KEYS[4], id)
  return nil
end
local previous = redis.call('HGET', KEYS[4], id)
redis.call('HSET', KEYS[4], id, ARGV[3])
redis.call('EXPIRE', KEYS[4], ARGV[4])
redis.call('ZADD', KEYS[2], ARGV[2], id)
return {id, raw, previous and '1' or '0'}
"""

_SETTLE = """
if redis.call('HGET', KEYS[4], ARGV[1]) ~= ARGV[2] then return 0 end
local raw = redis.call('HGET', KEYS[1], ARGV[1])
if not raw then return 0 end
redis.call('HDEL', KEYS[4], ARGV[1])
if ARGV[3] == '' then
  redis.call('HDEL', KEYS[1], ARGV[1])
  redis.call('ZREM', KEYS[2], ARGV[1])
  redis.call('DECRBY', KEYS[3], string.len(raw))
else
  redis.call('HSET', KEYS[1], ARGV[1], ARGV[3])
  redis.call('ZADD', KEYS[2], ARGV[4], ARGV[1])
  redis.call('INCRBY', KEYS[3], string.len(ARGV[3]) - string.len(raw))
end
return 1
"""


@dataclass(frozen=True)
class Entry:
    document: Document
    revision: str
    created_at: float
    attempts: int = 0

    def encode(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def decode(cls, raw: str) -> Entry:
        data = json.loads(raw)
        data["document"] = Document(**data["document"])
        return cls(**data)


@dataclass(frozen=True)
class Claim:
    id: str
    entry: Entry
    interrupted: bool
    token: str


class OutputQueue:
    def __init__(self, redis: Redis, max_bytes: int, max_age: int) -> None:
        self.redis = redis
        self.max_bytes = max_bytes
        self.max_age = max_age

    @staticmethod
    def _keys(destination: str) -> tuple[str, str, str, str]:
        prefix = "output:{" + destination + "}:"
        return (
            prefix + "records",
            prefix + "due",
            prefix + "bytes",
            prefix + "claims",
        )

    async def admit(
        self, destination: str, entry: Entry
    ) -> Literal["admitted", "duplicate", "failed"]:
        keys = self._keys(destination)
        identity = entry.revision + ":" + entry.document.id
        seen_key = keys[0] + ":seen:" + identity
        result = await self.redis.eval(
            _ADMIT,
            5,
            *keys,
            seen_key,
            identity,
            entry.encode(),
            entry.created_at,
            self.max_bytes,
            self.max_age,
        )
        if result == 1:
            return "admitted"
        return "duplicate" if result == 0 else "failed"

    async def claim(
        self, destination: str, now: float, deadline: float, token: str
    ) -> Claim | None:
        row = await self.redis.eval(
            _CLAIM, 4, *self._keys(destination), now, deadline, token, self.max_age * 2
        )
        if row is None:
            return None
        identity, raw, interrupted = cast(list[str], row)
        return Claim(identity, Entry.decode(raw), interrupted == "1", token)

    async def settle(
        self, destination: str, claim: Claim, retry: Entry | None, retry_at: float = 0
    ) -> bool:
        result = await self.redis.eval(
            _SETTLE,
            4,
            *self._keys(destination),
            claim.id,
            claim.token,
            retry.encode() if retry else "",
            retry_at,
        )
        return result == 1
