"""Check split-route Brave custody at 180 paid attempts under concurrency."""

import os
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from m13_brave_budget import BraveBudget

initial, retry, dossier, launch, proof, split = (ch * 64 for ch in "abcdef")
os.umask(0o077)
with TemporaryDirectory(dir=sys.argv[1]) as temp:
    ledger = BraveBudget.initialize(Path(temp) / "brave.sqlite3")
    with closing(ledger.connect()) as db, db:
        db.execute(
            "INSERT INTO milestone_launches VALUES('decision', ?, 315, 0)", (initial,)
        )
    for index in range(31):
        assert ledger.reserve(f"initial-{index}")
    ledger.admit_decision_retry(retry, initial, dossier, 270, 31)
    for index in range(83):
        assert ledger.reserve(f"retry-{index}", decision_retry=retry)
    ledger.admit_decision_extension(launch, retry, dossier)
    for index in range(15):
        assert ledger.reserve(f"extension-{index}", decision_retry=launch)
    ledger.admit_decision_continuation(launch, proof, 129, 246)
    for index in range(28):
        assert ledger.reserve(f"continuation-{index}", decision_retry=proof)

    for token, binding, allowance in ((split, retry, 180), (split, proof, 181)):
        try:
            ledger.admit_split_decision(token, binding, allowance)
        except ValueError:
            continue
        raise AssertionError("Invalid split launch admitted")

    ledger.admit_split_decision(split, proof, 180)
    assert not ledger.reserve("prior-launch", decision_retry=proof)
    with closing(ledger.connect()) as db, db:
        try:
            db.execute(
                "INSERT INTO dispatches(request_id, extension_launch, continuation_proof) VALUES (?, ?, ?)",
                ("stale", launch, proof),
            )
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("Stale dispatcher bypassed the split fence")

    with ThreadPoolExecutor(max_workers=8) as pool:
        admitted = list(
            pool.map(
                lambda index: ledger.reserve(f"split-{index}", decision_retry=split),
                range(200),
            )
        )
    assert sum(admitted) == 180
    charged = admitted.index(True)
    ledger.release_nonbillable(f"split-{charged}")
    assert not ledger.reserve("attempt-181", decision_retry=split)
    assert ledger.status()["attempted_requests"] == 337
sys.stdout.write(
    "Exactly 180 additional Brave attempts admitted; stale dispatch and attempt 181 refused.\n"
)
