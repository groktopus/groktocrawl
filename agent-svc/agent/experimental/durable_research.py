"""Valkey-backed ownership ledger for the bounded W5 recovery adapter.

This module persists admission, ownership, fencing, cancellation, terminal
receipt state, and bounded fixture terminal payloads. It does not claim to be a
general artifact store: production-sized bytes and provider payloads remain
outside this experimental adapter.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from redis import Redis

MAX_OPERATION_RECEIPT_BYTES = 512_000
MAX_ASK_HANDOFF_BYTES = 128_000
MAX_PENDING_ASK_SAVES = 32
_ASK_EXCLUSION_POLICY = "durable-ask/2"
_CAPTURE_EXCLUSION_REASONS = frozenset({"unconfirmed", "skipped"})


class DurableResearchError(RuntimeError):
    """Base error for a rejected durable transition."""


class DurableConflictError(DurableResearchError):
    """The requested transition conflicts with retained state."""


class LeaseLostError(DurableConflictError):
    """The caller no longer owns the fencing generation."""


class OutcomeUnknownError(DurableResearchError):
    """An external dispatch has no durable receipt and must not be replayed."""


@dataclass(frozen=True)
class DurableRun:
    """The persisted projection needed to recover one admitted run."""

    run_id: str
    scope_id: str
    request_digest: str
    state: str
    owner_id: str | None
    owner_generation: int
    attempt_id: str | None
    result_digest: str | None
    checkpoint_name: str | None
    checkpoint_digest: str | None
    terminal_payload: dict[str, Any] | None
    retry_deadline_ms: int
    created_at_ms: int
    payload: dict[str, Any]
    notification: dict[str, Any] | None = None
    ask_handoff: str | None = None

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> DurableRun:
        return cls(
            run_id=str(record["run_id"]),
            scope_id=str(record["scope_id"]),
            request_digest=str(record["request_digest"]),
            state=str(record["state"]),
            owner_id=record.get("owner_id"),
            owner_generation=int(record["owner_generation"]),
            attempt_id=record.get("attempt_id"),
            result_digest=record.get("result_digest"),
            checkpoint_name=record.get("checkpoint_name"),
            checkpoint_digest=record.get("checkpoint_digest"),
            terminal_payload=record.get("terminal_payload"),
            retry_deadline_ms=int(record["retry_deadline_ms"]),
            created_at_ms=int(record["created_at_ms"]),
            payload=dict(record.get("payload") or {}),
            notification=record.get("notification"),
            ask_handoff=record.get("ask_handoff"),
        )


_ADMIT_SCRIPT = """
local existing = redis.call('GET', KEYS[1])
if existing then
  local prior = cjson.decode(existing)
  if prior.request_digest ~= ARGV[2] then return {2, prior.run_id} end
  return {1, prior.run_id}
end
redis.call('SET', KEYS[1], cjson.encode({run_id=ARGV[1], request_digest=ARGV[2]}), 'PX', ARGV[4])
redis.call('SET', KEYS[2], ARGV[3], 'PX', ARGV[4])
redis.call('SADD', KEYS[3], ARGV[1])
local admitted = cjson.decode(ARGV[3])
if type(admitted.payload.webhook) == 'string' and string.len(admitted.payload.webhook)>0 then redis.call('SADD', KEYS[4], ARGV[1]) end
return {0, ARGV[1]}
"""

_CLAIM_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
if not raw then return {-1, 'missing'} end
local record = cjson.decode(raw)
if record.state == 'cancelled' or record.state == 'completed' or record.state == 'failed' or record.state == 'deleted' then
  return {-2, record.state}
end
local now = redis.call('TIME')
local now_ms = tonumber(now[1]) * 1000 + math.floor(tonumber(now[2]) / 1000)
if now_ms >= tonumber(record.retry_deadline_ms) and not record.ask_handoff then
  return {-3, 'expired'}
end
local lease = redis.call('GET', KEYS[2])
if lease then return {0, lease} end
local generation = tonumber(record.owner_generation or 0) + 1
record.owner_generation = generation
record.owner_id = ARGV[1]
record.attempt_id = ARGV[2]
record.state = 'running'
record.lease_expires_at_ms = now_ms + tonumber(ARGV[3])
redis.call('SET', KEYS[1], cjson.encode(record), 'PX', ARGV[4])
redis.call('SET', KEYS[2], ARGV[1] .. ':' .. generation, 'PX', ARGV[3])
return {1, generation, cjson.encode(record)}
"""

_HEARTBEAT_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
local lease = redis.call('GET', KEYS[2])
if not raw or lease ~= ARGV[1] then return 0 end
local record = cjson.decode(raw)
if record.state ~= 'running' or record.owner_id .. ':' .. record.owner_generation ~= ARGV[1] then return 0 end
local now = redis.call('TIME')
local now_ms = tonumber(now[1]) * 1000 + math.floor(tonumber(now[2]) / 1000)
record.lease_expires_at_ms = now_ms + tonumber(ARGV[2])
redis.call('SET', KEYS[1], cjson.encode(record), 'PX', ARGV[3])
redis.call('PEXPIRE', KEYS[2], ARGV[2])
return 1
"""

_COMMIT_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
local lease = redis.call('GET', KEYS[2])
if not raw then return {-1, 'missing'} end
local record = cjson.decode(raw)
if record.state == 'completed' and record.result_digest == ARGV[2] then return {1, 'completed'} end
if record.state == 'cancelled' or record.state == 'deleted' then return {-2, record.state} end
if lease ~= ARGV[1] or record.owner_id .. ':' .. record.owner_generation ~= ARGV[1] then return {0, 'lease_lost'} end
if record.state ~= 'running' then return {-3, record.state} end
record.state = 'completed'
local had_ask_handoff = record.ask_handoff
record.ask_handoff = nil
record.result_digest = ARGV[2]
record.terminal_payload = cjson.decode(ARGV[3])
record.owner_id = false
record.lease_expires_at_ms = false
redis.call('SET', KEYS[1], cjson.encode(record), 'PX', ARGV[4])
redis.call('DEL', KEYS[2])
if had_ask_handoff then redis.call('ZREM', KEYS[3], record.run_id) end
return {1, 'completed'}
"""

_CHECKPOINT_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
local lease = redis.call('GET', KEYS[2])
if not raw or lease ~= ARGV[1] then return 0 end
local record = cjson.decode(raw)
if record.state ~= 'running' or record.owner_id .. ':' .. record.owner_generation ~= ARGV[1] then return 0 end
record.checkpoint_name = ARGV[2]
record.checkpoint_digest = ARGV[3]
redis.call('SET', KEYS[1], cjson.encode(record), 'PX', ARGV[4])
return 1
"""

_CANCEL_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
if not raw then return {-1, 'missing'} end
local record = cjson.decode(raw)
if record.state == 'completed' or record.state == 'cancelled' or record.state == 'failed' or record.state == 'deleted' then return {1, record.state} end
record.state = 'cancelled'
local had_ask_handoff = record.ask_handoff
record.ask_handoff = nil
record.terminal_payload = cjson.decode(ARGV[2])
record.owner_id = false
record.lease_expires_at_ms = false
record.cancel_requested = true
redis.call('SET', KEYS[1], cjson.encode(record), 'PX', ARGV[1])
redis.call('DEL', KEYS[2])
if had_ask_handoff then redis.call('ZREM', KEYS[3], record.run_id) end
return {1, 'cancelled'}
"""

_DELETE_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
if not raw then return {-1, 'missing'} end
local record = cjson.decode(raw)
if record.state == 'deleted' then return {1, 'deleted'} end
record.state = 'deleted'
local had_ask_handoff = record.ask_handoff
record.ask_handoff = nil
record.terminal_payload = cjson.decode(ARGV[2])
record.owner_id = false
record.lease_expires_at_ms = false
redis.call('SET', KEYS[1], cjson.encode(record), 'PX', ARGV[1])
redis.call('DEL', KEYS[2])
if had_ask_handoff then redis.call('ZREM', KEYS[3], record.run_id) end
return {1, 'deleted'}
"""

_CAPTURE_EXCLUSION_LUA = """
local function ask_capture(record, identity, policy)
  return record.payload.profile == 'ask' and record.payload.policy_version == policy
    and string.sub(identity, 1, 11) == 'ask:scrape:'
end
local function capture_exclusion(record, identity, operation, policy)
  local exclusion = (record.capture_exclusions or {})[identity]
  if operation.state ~= 'dispatch_intent' or not ask_capture(record, identity, policy)
    or type(operation.input_digest) ~= 'string'
    or type(exclusion) ~= 'table' or exclusion.input_digest ~= operation.input_digest then
    return nil
  end
  if exclusion.reason == 'unconfirmed' or exclusion.reason == 'skipped' then
    return exclusion.reason
  end
end
"""

_ASK_HANDOFF_SCRIPT = (
    _CAPTURE_EXCLUSION_LUA
    + """
local raw = redis.call('GET', KEYS[1])
if not raw or redis.call('GET', KEYS[2]) ~= ARGV[1] then return -1 end
local record = cjson.decode(raw)
if record.state ~= 'running' or record.scope_id ~= ARGV[2] or record.payload.profile ~= 'ask' then
  return -1
end
if record.ask_handoff then
  if record.ask_handoff == ARGV[3] then return 1 end
  return -2
end
for identity, operation in pairs(record.operations or {}) do
  if operation.state ~= 'receipt' and not capture_exclusion(record, identity, operation, ARGV[6]) then
    return -2
  end
end
local now = redis.call('TIME')
local now_ms = tonumber(now[1]) * 1000 + math.floor(tonumber(now[2]) / 1000)
if now_ms >= tonumber(record.retry_deadline_ms) then return -2 end
redis.call('ZREMRANGEBYSCORE', KEYS[3], '-inf', now_ms)
if redis.call('ZCARD', KEYS[3]) >= tonumber(ARGV[4]) then return -2 end
record.ask_handoff = ARGV[3]
-- Reserve before the write, with expiry even if Valkey exhausts memory.
redis.call('ZADD', KEYS[3], record.retry_deadline_ms, record.run_id)
redis.call('PEXPIRE', KEYS[3], ARGV[5])
local result = redis.pcall('SET', KEYS[1], cjson.encode(record), 'KEEPTTL')
if result.err then
  redis.call('ZREM', KEYS[3], record.run_id)
  return result
end
return 1
"""
)

_STEP_SCRIPT = (
    _CAPTURE_EXCLUSION_LUA
    + """
local function save_exclusion(record, key, identity, digest, reason)
  record.capture_exclusions = record.capture_exclusions or {}
  record.capture_exclusions[identity] = {input_digest=digest, reason=reason}
  local encoded = cjson.encode(record)
  if string.len(encoded) > 1048576 then return false end
  redis.call('SET', key, encoded, 'KEEPTTL')
  return true
end

local raw = redis.call('GET', KEYS[1])
if not raw or redis.call('GET', KEYS[2]) ~= ARGV[1] then return {-1} end
local record = cjson.decode(raw)
if record.state ~= 'running' or record.owner_id .. ':' .. record.owner_generation ~= ARGV[1] then
  return {-1}
end
local identity, digest, action, policy = ARGV[2], ARGV[3], ARGV[4], ARGV[7]
local capture = ask_capture(record, identity, policy)
local skip = action == 'skip_browser'
local url_key = capture and string.match(identity, '^ask:scrape:([0-9a-f]+):browser$')
local browser_capture = url_key and string.len(url_key) == 64
if skip then
  if not browser_capture then return {-2} end
  action = 'begin'
end
if action == 'exclude' and not capture then return {-2} end
record.operations = record.operations or {}
local prior = record.operations[identity]
local retained_exclusion = (record.capture_exclusions or {})[identity]
if prior then
  if prior.input_digest ~= digest then return {-2} end
  if prior.state == 'receipt' then
    if action == 'complete' then return {-2} end
    return {1, cjson.encode(prior.output)}
  end
  if prior.state ~= 'dispatch_intent' then return {-2} end
  local exclusion = capture_exclusion(record, identity, prior, policy)
  if retained_exclusion then
    if not exclusion or action == 'complete' then return {-2} end
    if action == 'exclude' then return {0} end
    return {1, cjson.encode({ask_excluded=exclusion})}
  end
  local dispatched = tonumber(prior.owner_generation)
  if action == 'complete' and capture and dispatched ~= record.owner_generation then
    return {-2}
  end
  local recovering = action == 'begin' and capture
    and dispatched and dispatched < record.owner_generation
  if recovering or action == 'exclude' then
    local reason = recovering and 'unconfirmed' or ARGV[5]
    if reason ~= 'unconfirmed' and reason ~= 'skipped' then return {-2} end
    if not save_exclusion(record, KEYS[1], identity, digest, reason) then return {-2} end
    if recovering then return {1, cjson.encode({ask_excluded=reason})} end
    return {0}
  end
  if action == 'begin' then return {2} end
elseif action ~= 'begin' then return {-2}
elseif retained_exclusion then
  if not browser_capture or type(retained_exclusion) ~= 'table'
    or retained_exclusion.input_digest ~= digest or retained_exclusion.reason ~= 'skipped' then
    return {-2}
  end
  return {1, cjson.encode({ask_excluded='skipped'})}
end
if action == 'begin' then
  local count = 0
  for _ in pairs(record.operations) do count = count + 1 end
  for skipped_identity in pairs(record.capture_exclusions or {}) do
    if not record.operations[skipped_identity] then count = count + 1 end
  end
  if count >= 72 then return {-2} end
  if skip then
    if not save_exclusion(record, KEYS[1], identity, digest, 'skipped') then return {-2} end
    return {1, cjson.encode({ask_excluded='skipped'})}
  end
  local intent = {input_digest=digest, state='dispatch_intent'}
  if capture then intent.owner_generation = record.owner_generation end
  record.operations[identity] = intent
else
  record.operations[identity] = {input_digest=digest, state='receipt', output=cjson.decode(ARGV[5])}
end
local encoded = cjson.encode(record)
if string.len(encoded) > 1048576 then return {-2} end
redis.call('SET', KEYS[1], encoded, 'PX', ARGV[6])
return {0}
"""
)

_FAIL_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
if not raw or redis.call('GET', KEYS[2]) ~= ARGV[1] then return 0 end
local record = cjson.decode(raw)
if record.state ~= 'running' then return 0 end
record.state = 'failed'
local had_ask_handoff = record.ask_handoff
record.ask_handoff = nil
record.terminal_payload = cjson.decode(ARGV[2])
record.owner_id = false
record.lease_expires_at_ms = false
redis.call('SET', KEYS[1], cjson.encode(record), 'PX', ARGV[3])
redis.call('DEL', KEYS[2])
if had_ask_handoff then redis.call('ZREM', KEYS[3], record.run_id) end
return 1
"""

_NOTIFICATION_CLAIM_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
if not raw then redis.call('SREM', KEYS[2], ARGV[1]); return {0} end
local record = cjson.decode(raw)
if record.state == 'deleted' or type(record.payload.webhook) ~= 'string' then
  redis.call('SREM', KEYS[2], ARGV[1]); return {0}
end
if record.state ~= 'completed' and record.state ~= 'failed' and record.state ~= 'cancelled' then return {0} end
local now = redis.call('TIME')
local now_ms = tonumber(now[1])*1000 + math.floor(tonumber(now[2])/1000)
local note = record.notification
if not note then
  local terminal = record.terminal_payload or {}
  local payload = {type='research.'..record.state, id=record.run_id,
    webhookId=record.run_id, success=record.state == 'completed',
    error=terminal.error or cjson.null,
    data={run_id=record.run_id, research_id=record.payload.research_id,
      state=record.state, result=terminal.result or cjson.null}}
  note = {state='pending', attempts=0, body=cjson.encode(payload)}
end
if note.state == 'delivered' or note.state == 'rejected' or note.state == 'unconfirmed' then
  redis.call('SREM', KEYS[2], ARGV[1]); return {0}
end
if tonumber(note.lease_until or 0)>now_ms or tonumber(note.available_at or 0)>now_ms then return {0} end
if note.attempts >= 3 then
  note.state='unconfirmed'; note.owner=cjson.null; record.notification=note
  redis.call('SET', KEYS[1], cjson.encode(record), 'PX', ARGV[3])
  redis.call('SREM', KEYS[2], ARGV[1]); return {0}
end
note.attempts=note.attempts+1; note.state='sending'; note.owner=ARGV[2]; note.lease_until=now_ms+45000
record.notification=note
redis.call('SET', KEYS[1], cjson.encode(record), 'PX', ARGV[3])
return {1, record.payload.webhook, note.body}
"""

_NOTIFICATION_FINISH_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
if not raw then redis.call('SREM', KEYS[2], ARGV[1]); return 0 end
local record = cjson.decode(raw)
local note = record.notification
if record.state == 'deleted' then redis.call('SREM', KEYS[2], ARGV[1]); return 0 end
if not note or note.owner ~= ARGV[2] or note.state ~= 'sending' then return 0 end
local outcome = ARGV[3]
if outcome == 'retry' and note.attempts < 3 then
  local now = redis.call('TIME')
  note.state='pending'; note.available_at=tonumber(now[1])*1000+math.floor(tonumber(now[2])/1000)+(2^note.attempts)*1000
else
  note.state=outcome == 'retry' and 'unconfirmed' or outcome
  redis.call('SREM', KEYS[2], ARGV[1])
end
note.owner=cjson.null; note.lease_until=0
record.notification=note
redis.call('SET', KEYS[1], cjson.encode(record), 'PX', ARGV[4])
return 1
"""


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class DurableResearchLedger:
    """Small Valkey-native owner/lease ledger for the W5 fixture adapter."""

    def __init__(
        self,
        redis_url: str,
        *,
        namespace: str = "groktocrawl:experimental-research:v1",
        lease_ms: int = 2_000,
        retention_ms: int = 86_400_000,
        retry_window_ms: int = 3_600_000,
        redis: Redis | None = None,
    ) -> None:
        if lease_ms <= 0 or retention_ms <= 0 or retry_window_ms <= 0:
            raise ValueError("durable recovery bounds must be positive")
        if retry_window_ms > retention_ms:
            raise ValueError("retry window cannot exceed retention")
        self.redis = redis or Redis.from_url(redis_url, decode_responses=True)
        self.namespace = namespace
        self.lease_ms = lease_ms
        self.retention_ms = retention_ms
        self.retry_window_ms = retry_window_ms

    def _key(self, kind: str, value: str) -> str:
        return f"{self.namespace}:{kind}:{value}"

    def _run_key(self, run_id: str) -> str:
        return self._key("run", run_id)

    def _lease_key(self, run_id: str) -> str:
        return self._key("lease", run_id)

    def _idempotency_key(self, scope_id: str, key: str) -> str:
        return self._key("idempotency", f"{_digest(scope_id)}:{_digest(key)}")

    def _index_key(self) -> str:
        return self._key("index", "runs")

    def _notification_index_key(self) -> str:
        return self._key("index", "notifications")

    def admit(
        self,
        scope_id: str,
        idempotency_key: str,
        request_digest: str,
        *,
        payload: dict[str, Any] | None = None,
        run_id: str | None = None,
        now_ms: int | None = None,
    ) -> DurableRun:
        """Durably admit once, returning the same run for identical retries."""
        selected_run_id = run_id or str(uuid4())
        created_at = int(time.time() * 1000) if now_ms is None else now_ms
        record = {
            "schema_version": "durable-research/1",
            "run_id": selected_run_id,
            "scope_id": scope_id,
            "request_digest": request_digest,
            "state": "admitted",
            "owner_id": None,
            "owner_generation": 0,
            "attempt_id": None,
            "result_digest": None,
            "checkpoint_name": None,
            "checkpoint_digest": None,
            "terminal_payload": None,
            "retry_deadline_ms": created_at + self.retry_window_ms,
            "created_at_ms": created_at,
            "payload": payload or {},
        }
        result = self.redis.eval(
            _ADMIT_SCRIPT,
            4,
            self._idempotency_key(scope_id, idempotency_key),
            self._run_key(selected_run_id),
            self._index_key(),
            self._notification_index_key(),
            selected_run_id,
            request_digest,
            json.dumps(record, separators=(",", ":")),
            str(self.retention_ms),
        )
        code, returned_id = int(result[0]), str(result[1])
        if code == 2:
            raise DurableConflictError("idempotency key conflicts with retained input")
        raw = self.redis.get(self._run_key(returned_id))
        if raw is None:
            raise DurableResearchError("admitted run disappeared before read")
        return DurableRun.from_record(json.loads(raw))

    def read_admission(
        self, scope_id: str, idempotency_key: str, request_digest: str
    ) -> DurableRun | None:
        """Read a retained key from a previous execution namespace without admitting."""
        raw = self.redis.get(self._idempotency_key(scope_id, idempotency_key))
        if raw is None:
            return None
        binding = json.loads(raw)
        if binding["request_digest"] != request_digest:
            raise DurableConflictError("idempotency key conflicts with retained input")
        run = self.get(binding["run_id"])
        if run is None:
            raise DurableResearchError("retained admission is unavailable")
        return run

    def get(self, run_id: str) -> DurableRun | None:
        raw = self.redis.get(self._run_key(run_id))
        return None if raw is None else DurableRun.from_record(json.loads(raw))

    def claim(
        self, run_id: str, owner_id: str, *, attempt_id: str | None = None
    ) -> DurableRun:
        """Claim or reclaim work with a monotonic fencing generation."""
        result = self.redis.eval(
            _CLAIM_SCRIPT,
            2,
            self._run_key(run_id),
            self._lease_key(run_id),
            owner_id,
            attempt_id or str(uuid4()),
            str(self.lease_ms),
            str(self.retention_ms),
        )
        code = int(result[0])
        if code == 0:
            raise DurableConflictError("run is owned by another live lease")
        if code == -1:
            raise DurableResearchError("run is missing")
        if code == -2:
            raise DurableConflictError(f"run is already terminal: {result[1]}")
        if code == -3:
            raise DurableConflictError("run recovery window has expired")
        return DurableRun.from_record(json.loads(str(result[2])))

    def heartbeat(self, run_id: str, owner_id: str, generation: int) -> None:
        token = f"{owner_id}:{generation}"
        result = self.redis.eval(
            _HEARTBEAT_SCRIPT,
            2,
            self._run_key(run_id),
            self._lease_key(run_id),
            token,
            str(self.lease_ms),
            str(self.retention_ms),
        )
        if int(result) != 1:
            raise LeaseLostError("heartbeat rejected by the fencing authority")

    def save_ask_handoff(self, admitted: DurableRun, handoff: str) -> None:
        """Atomically record bounded publication input under the current owner."""
        if len(handoff.encode("utf-8")) > MAX_ASK_HANDOFF_BYTES:
            raise DurableResearchError("Ask handoff exceeds the byte budget")
        code = int(
            self.redis.eval(
                _ASK_HANDOFF_SCRIPT,
                3,
                self._run_key(admitted.run_id),
                self._lease_key(admitted.run_id),
                self._index_key() + ":ask-saves",
                f"{admitted.owner_id}:{admitted.owner_generation}",
                admitted.scope_id,
                handoff,
                MAX_PENDING_ASK_SAVES,
                self.retention_ms,
                _ASK_EXCLUSION_POLICY,
            )
        )
        if code == -1:
            raise LeaseLostError("Ask handoff rejected by the fencing authority")
        if code != 1:
            raise DurableConflictError("Ask handoff cannot be retained")

    def ask_acquisition_receipts(self, admitted: DurableRun) -> dict[str, Any]:
        """Load recorded scrape outputs for this fenced Ask, never dispatch."""
        raw = self.redis.get(self._run_key(admitted.run_id))
        record = json.loads(raw) if raw is not None else {}
        if (
            record.get("state") != "running"
            or record.get("scope_id") != admitted.scope_id
            or record.get("owner_id") != admitted.owner_id
            or record.get("owner_generation") != admitted.owner_generation
        ):
            raise LeaseLostError("Ask acquisition receipts are no longer owned")
        return {
            identity: operation["output"]
            for identity, operation in record.get("operations", {}).items()
            if identity.startswith("ask:scrape:") and operation["state"] == "receipt"
        }

    def step(
        self,
        run_id: str,
        owner_id: str,
        generation: int,
        operation_id: str,
        input_digest: str,
        *,
        output: Any = None,
        complete: bool = False,
        skip_browser: bool = False,
    ) -> tuple[bool, Any]:
        """Record intent or an optional skip, or reuse an existing decision."""
        if not operation_id or len(operation_id) > 200:
            raise DurableResearchError("invalid operation identity")
        if complete and skip_browser:
            raise DurableResearchError("capture completion cannot skip dispatch")
        encoded = json.dumps(output, separators=(",", ":"), allow_nan=False)
        if len(encoded.encode()) > MAX_OPERATION_RECEIPT_BYTES:
            raise DurableResearchError("operation receipt exceeds byte budget")
        return self._operation(
            run_id,
            owner_id,
            generation,
            operation_id,
            input_digest,
            "complete" if complete else "skip_browser" if skip_browser else "begin",
            encoded,
        )

    def exclude_capture(
        self,
        run_id: str,
        owner_id: str,
        generation: int,
        identity: str,
        digest: str,
        reason: str,
    ) -> dict[str, Any] | None:
        """Exclude an unresolved Ask capture or return the receipt that won."""
        if (
            not identity
            or len(identity) > 200
            or reason not in _CAPTURE_EXCLUSION_REASONS
        ):
            raise DurableResearchError("invalid capture exclusion")
        completed, receipt = self._operation(
            run_id,
            owner_id,
            generation,
            identity,
            digest,
            "exclude",
            reason,
        )
        if not completed:
            return None
        if not isinstance(receipt, dict):
            raise DurableResearchError("invalid capture receipt")
        return receipt

    def _operation(
        self,
        run_id: str,
        owner_id: str,
        generation: int,
        identity: str,
        digest: str,
        action: str,
        value: str,
    ) -> tuple[bool, Any]:
        result = self.redis.eval(
            _STEP_SCRIPT,
            2,
            self._run_key(run_id),
            self._lease_key(run_id),
            f"{owner_id}:{generation}",
            identity,
            digest,
            action,
            value,
            str(self.retention_ms),
            _ASK_EXCLUSION_POLICY,
        )
        code = int(result[0])
        if code == -1:
            raise LeaseLostError("operation rejected for stale owner")
        if code == -2:
            raise DurableConflictError("operation conflicts with retained execution")
        if code == 2:
            raise OutcomeUnknownError("external operation has no retained receipt")
        return code == 1, json.loads(result[1]) if code == 1 else None

    def fail(
        self,
        run_id: str,
        owner_id: str,
        generation: int,
        terminal_payload: dict[str, Any],
    ) -> None:
        """Persist a terminal failure only while this worker still owns the run."""
        result = self.redis.eval(
            _FAIL_SCRIPT,
            3,
            self._run_key(run_id),
            self._lease_key(run_id),
            self._index_key() + ":ask-saves",
            f"{owner_id}:{generation}",
            json.dumps(terminal_payload),
            str(self.retention_ms),
        )
        if int(result) != 1:
            raise LeaseLostError("failure rejected for stale owner")

    def has_pending_dispatch(
        self, run_id: str, *, exclude_ask_captures: bool = False
    ) -> bool:
        """Report raw intents or only those still blocking an Ask handoff."""
        raw = self.redis.get(self._run_key(run_id))
        if raw is None:
            raise DurableResearchError("execution record unavailable")
        record = json.loads(raw)
        payload = record.get("payload", {})
        exclusions = (
            record.get("capture_exclusions", {})
            if exclude_ask_captures
            and payload.get("profile") == "ask"
            and payload.get("policy_version") == _ASK_EXCLUSION_POLICY
            else {}
        )
        for identity, operation in record.get("operations", {}).items():
            if operation.get("state") != "dispatch_intent":
                continue
            decision = exclusions.get(identity)
            reason = decision.get("reason") if isinstance(decision, dict) else None
            digest = operation.get("input_digest")
            if not (
                identity.startswith("ask:scrape:")
                and isinstance(decision, dict)
                and isinstance(digest, str)
                and decision.get("input_digest") == digest
                and isinstance(reason, str)
                and reason in _CAPTURE_EXCLUSION_REASONS
            ):
                return True
        return False

    def notification_candidates(self, cursor: int = 0) -> tuple[int, list[str]]:
        next_cursor, members = self.redis.sscan(
            self._notification_index_key(), cursor=cursor, count=10
        )
        return next_cursor, [
            member.decode() if isinstance(member, bytes) else member
            for member in members
        ]

    def claim_notification(self, run_id: str, owner: str) -> tuple[str, bytes] | None:
        result = self.redis.eval(
            _NOTIFICATION_CLAIM_SCRIPT,
            2,
            self._run_key(run_id),
            self._notification_index_key(),
            run_id,
            owner,
            str(self.retention_ms),
        )
        return (
            (str(result[1]), str(result[2]).encode()) if int(result[0]) == 1 else None
        )

    def finish_notification(self, run_id: str, owner: str, outcome: str) -> None:
        if outcome not in {"delivered", "rejected", "retry"}:
            raise ValueError("invalid notification outcome")
        self.redis.eval(
            _NOTIFICATION_FINISH_SCRIPT,
            2,
            self._run_key(run_id),
            self._notification_index_key(),
            run_id,
            owner,
            outcome,
            str(self.retention_ms),
        )

    def checkpoint(
        self,
        run_id: str,
        owner_id: str,
        generation: int,
        name: str,
        checkpoint_digest: str,
    ) -> DurableRun:
        """Persist the last completed boundary while the owner lease is live."""
        result = self.redis.eval(
            _CHECKPOINT_SCRIPT,
            2,
            self._run_key(run_id),
            self._lease_key(run_id),
            f"{owner_id}:{generation}",
            name,
            checkpoint_digest,
            str(self.retention_ms),
        )
        if int(result) != 1:
            raise LeaseLostError("checkpoint rejected by the fencing authority")
        snapshot = self.get(run_id)
        if snapshot is None:
            raise DurableResearchError("checkpointed run disappeared before read")
        return snapshot

    def commit_result(
        self,
        run_id: str,
        owner_id: str,
        generation: int,
        result_digest: str,
        *,
        terminal_payload: dict[str, Any] | None = None,
    ) -> DurableRun:
        """Commit one terminal receipt, rejecting stale owners and cancellation."""
        token = f"{owner_id}:{generation}"
        result = self.redis.eval(
            _COMMIT_SCRIPT,
            3,
            self._run_key(run_id),
            self._lease_key(run_id),
            self._index_key() + ":ask-saves",
            token,
            result_digest,
            json.dumps(terminal_payload or {}, separators=(",", ":")),
            str(self.retention_ms),
        )
        code, detail = int(result[0]), str(result[1])
        if code == 0:
            raise LeaseLostError("terminal commit rejected for stale owner")
        if code == -1:
            raise DurableResearchError("run is missing")
        if code == -2:
            raise DurableConflictError("cancellation already won the terminal race")
        if code == -3:
            raise DurableConflictError(f"run is not committable: {detail}")
        snapshot = self.get(run_id)
        if snapshot is None:
            raise DurableResearchError("committed run disappeared before read")
        return snapshot

    def cancel(
        self,
        run_id: str,
        *,
        terminal_payload: dict[str, Any] | None = None,
    ) -> DurableRun:
        """Persist cancellation before any worker can publish a result."""
        result = self.redis.eval(
            _CANCEL_SCRIPT,
            3,
            self._run_key(run_id),
            self._lease_key(run_id),
            self._index_key() + ":ask-saves",
            str(self.retention_ms),
            json.dumps(terminal_payload or {}, separators=(",", ":")),
        )
        if int(result[0]) == -1:
            raise DurableResearchError("run is missing")
        snapshot = self.get(run_id)
        if snapshot is None:
            raise DurableResearchError("cancelled run disappeared before read")
        return snapshot

    def delete(
        self,
        run_id: str,
        *,
        terminal_payload: dict[str, Any] | None = None,
    ) -> DurableRun:
        """Persist a minimal deletion tombstone that fences future reads."""
        result = self.redis.eval(
            _DELETE_SCRIPT,
            3,
            self._run_key(run_id),
            self._lease_key(run_id),
            self._index_key() + ":ask-saves",
            str(self.retention_ms),
            json.dumps(terminal_payload or {}, separators=(",", ":")),
        )
        if int(result[0]) == -1:
            raise DurableResearchError("run is missing")
        snapshot = self.get(run_id)
        if snapshot is None:
            raise DurableResearchError("deleted run disappeared before read")
        return snapshot

    def export_snapshot(self) -> dict[str, Any]:
        """Export retained ledger bytes while excluding ephemeral lease keys.

        A restored running record has no lease and is therefore reclaimable. This
        intentionally preserves terminal receipts and deletion tombstones while
        avoiding resurrection of a worker's old lease.
        """
        prefix = f"{self.namespace}:"
        lease_prefix = self._key("lease", "")
        entries: list[dict[str, Any]] = []
        for raw_key in sorted(self.redis.scan_iter(match=f"{prefix}*")):
            key = raw_key.decode() if isinstance(raw_key, bytes) else str(raw_key)
            if key.startswith(lease_prefix):
                continue
            value = self.redis.dump(key)
            if value is None:
                continue
            ttl_ms = int(self.redis.pttl(key))
            if ttl_ms == -2:
                continue
            entries.append(
                {
                    "key": key,
                    "ttl_ms": ttl_ms,
                    "value_b64": base64.b64encode(value).decode("ascii"),
                    "value_digest": hashlib.sha256(value).hexdigest(),
                }
            )
        snapshot: dict[str, Any] = {
            "schema_version": "durable-research-backup/1",
            "namespace": self.namespace,
            "keys": entries,
        }
        snapshot["snapshot_digest"] = hashlib.sha256(
            json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return snapshot

    def restore_snapshot(
        self, snapshot: dict[str, Any], *, replace: bool = False
    ) -> int:
        """Restore a validated snapshot into an empty or explicitly replaced ledger."""
        if not isinstance(snapshot, dict):
            raise DurableResearchError("durable backup payload is invalid")
        if snapshot.get("schema_version") != "durable-research-backup/1":
            raise DurableResearchError("unsupported durable backup schema")
        if snapshot.get("namespace") != self.namespace:
            raise DurableConflictError("durable backup namespace conflicts")
        supplied_digest = snapshot.get("snapshot_digest")
        unsigned = dict(snapshot)
        unsigned.pop("snapshot_digest", None)
        expected_digest = hashlib.sha256(
            json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        if supplied_digest != expected_digest:
            raise DurableResearchError("durable backup digest mismatch")
        raw_entries = snapshot.get("keys")
        if not isinstance(raw_entries, list):
            raise DurableResearchError("durable backup keys are invalid")

        prefix = f"{self.namespace}:"
        lease_prefix = self._key("lease", "")
        entries: list[tuple[str, int, bytes]] = []
        seen: set[str] = set()
        for item in raw_entries:
            if not isinstance(item, dict):
                raise DurableResearchError("durable backup entry is invalid")
            key = item.get("key")
            if (
                not isinstance(key, str)
                or not key.startswith(prefix)
                or key.startswith(lease_prefix)
                or key in seen
            ):
                raise DurableResearchError("durable backup key is invalid")
            seen.add(key)
            try:
                value = base64.b64decode(item["value_b64"], validate=True)
                ttl_ms = int(item["ttl_ms"])
            except (KeyError, TypeError, ValueError) as exc:
                raise DurableResearchError("durable backup entry is invalid") from exc
            if hashlib.sha256(value).hexdigest() != item.get("value_digest"):
                raise DurableResearchError("durable backup value digest mismatch")
            entries.append((key, ttl_ms, value))

        existing = list(self.redis.scan_iter(match=f"{prefix}*"))
        if existing and not replace:
            raise DurableConflictError("durable backup target is not empty")
        with self.redis.pipeline(transaction=True) as pipe:
            if replace and existing:
                pipe.delete(*existing)
            for key, ttl_ms, value in entries:
                pipe.restore(key, max(ttl_ms, 0), value, replace=True)
            pipe.execute()
        return len(entries)

    def reclaimable(self) -> list[DurableRun]:
        """Return admitted/running work whose lease is absent for recovery."""
        runs: list[DurableRun] = []
        for run_id in self.redis.smembers(self._index_key()):
            snapshot = self.get(str(run_id))
            if snapshot is None or snapshot.state not in {"admitted", "running"}:
                continue
            if self.redis.exists(self._lease_key(snapshot.run_id)):
                continue
            runs.append(snapshot)
        return sorted(runs, key=lambda item: item.created_at_ms)

    def retained(self) -> list[DurableRun]:
        """Return retained run projections for bounded terminal read recovery."""
        runs: list[DurableRun] = []
        for run_id in self.redis.smembers(self._index_key()):
            snapshot = self.get(str(run_id))
            if snapshot is not None:
                runs.append(snapshot)
        return sorted(runs, key=lambda item: item.created_at_ms)
