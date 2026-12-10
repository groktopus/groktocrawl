"""Exercise the one-time extension with a disposable, offline campaign ledger."""

import os
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.m13_brave_budget import BraveBudget

old, stopped, dossier, fresh, other = (character * 64 for character in "abcde")
os.umask(0o077)
with TemporaryDirectory() as root:
    ledger = BraveBudget.initialize(Path(root) / "ledger.sqlite3")
    with closing(ledger.connect()) as connection, connection:
        connection.execute(
            "INSERT INTO milestone_launches VALUES ('decision', ?, 315, 0)", (old,)
        )
    for index in range(31):
        assert ledger.reserve(f"older-{index}")
    ledger.admit_decision_retry(stopped, old, other, 270, 31)
    for index in range(83):
        assert ledger.reserve(f"stopped-{index}", decision_retry=stopped)

    def reject(digest, previous):
        try:
            ledger.admit_decision_extension(digest, previous, dossier)
        except ValueError:
            return
        raise AssertionError("Unexpected admission")

    reject(fresh, old)
    ledger.admit_decision_extension(fresh, stopped, dossier)
    reject(other, stopped)
    assert not ledger.reserve("wrong", decision_retry=other)
    assert not ledger.reserve("stopped", decision_retry=stopped)
    with closing(ledger.connect()) as connection, connection:
        try:
            connection.execute(
                "INSERT INTO dispatches (request_id) VALUES ('old-meter')"
            )
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("Legacy writer bypassed the new admission")
    for index in range(265):
        assert ledger.reserve(f"fresh-{index}", decision_retry=fresh)

    with ThreadPoolExecutor(max_workers=8) as pool:
        accepted = list(
            pool.map(
                lambda index: ledger.reserve(
                    f"concurrent-{index}", decision_retry=fresh
                ),
                range(12),
            )
        )
    assert sum(accepted) == 5
    ledger.release_nonbillable("fresh-0")
    assert not ledger.reserve("over", decision_retry=fresh)
    status = ledger.status()
    assert status["request_limit"] == status["attempted_requests"] == 384
    assert status["retained_reservations"] == 383
    assert status["decision_retry"]["attempted_requests"] == 83
    assert status["decision_extension"] == {"ceiling": 270, "attempted_requests": 270}
sys.stdout.write(
    "Passed concurrent cap and rejected stale, legacy and duplicate admissions.\n"
)
