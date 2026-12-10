"""Verify exact one-time suffix admission on an offline ledger."""

import os
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.m13_brave_budget import BraveBudget

initial, retry, dossier, launch, proof, stale = (ch * 64 for ch in "abcdef")

os.umask(0o077)
with TemporaryDirectory() as temp:
    ledger = BraveBudget.initialize(Path(temp) / "brave.sqlite3")
    with closing(ledger.connect()) as db, db:
        db.execute(
            "INSERT INTO milestone_launches VALUES('decision', ?, 315, 0)", (initial,)
        )
    for i in range(31):
        assert ledger.reserve(f"initial-{i}")
    ledger.admit_decision_retry(retry, initial, dossier, 270, 31)
    for i in range(83):
        assert ledger.reserve(f"retry-{i}", decision_retry=retry)
    ledger.admit_decision_extension(launch, retry, dossier)
    for i in range(15):
        assert ledger.reserve(f"extension-{i}", decision_retry=launch)

    def denied(digest, binding, attempted, allowance):
        try:
            ledger.admit_decision_continuation(digest, binding, attempted, allowance)
        except ValueError:
            return
        raise AssertionError("Invalid continuation admitted")

    denied(retry, proof, 129, 246)
    denied(launch, proof, 128, 246)
    denied(launch, proof, 129, 247)
    ledger.admit_decision_continuation(launch, proof, 129, 246)
    denied(launch, stale, 129, 246)
    assert not ledger.reserve("obsolete", decision_retry=launch)
    assert not ledger.reserve("wrong-proof", decision_retry=stale)
    with closing(ledger.connect()) as db, db:
        try:
            db.execute(
                "INSERT INTO dispatches(request_id, extension_launch) VALUES(?, ?)",
                ("old-meter", launch),
            )
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("Legacy meter bypassed the continuation fence")
    for i in range(244):
        assert ledger.reserve(f"suffix-{i}", decision_retry=proof)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(
                lambda i: ledger.reserve(f"race-{i}", decision_retry=proof), range(8)
            )
        )
    assert sum(results) == 2
    ledger.release_nonbillable("suffix-0")
    assert not ledger.reserve("overflow", decision_retry=proof)
    status = ledger.status()
    assert status["attempted_requests"] == 375
    assert status["decision_extension"]["attempted_requests"] == 261
    assert status["request_limit"] == 384
sys.stdout.write(
    "Accepted exactly 246 suffix attempts, including concurrent reservations, and fenced stale and legacy dispatchers.\n"
)
