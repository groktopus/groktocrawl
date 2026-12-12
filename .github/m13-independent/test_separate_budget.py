"""Exercise the new dispatch trigger without using the campaign ledger."""

import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from m13_brave_budget import BraveBudget


def fixture(path, previous):
    budget = BraveBudget.initialize(path)
    with closing(budget.connect()) as db, db:
        db.executescript("""
            ALTER TABLE dispatches ADD COLUMN extension_launch TEXT;
            ALTER TABLE dispatches ADD COLUMN continuation_proof TEXT;
            ALTER TABLE dispatches ADD COLUMN split_launch TEXT;
            CREATE TABLE decision_extension (launch_sha256, prior_attempts, allowance);
            CREATE TABLE decision_continuation (proof_sha256, prior_attempts, allowance);
            CREATE TABLE successor46_decision (singleton, launch_sha256, prior_attempts, allowance);
            CREATE TABLE successor46_resume (singleton, launch_sha256);
            CREATE TRIGGER require_split_launch BEFORE INSERT ON dispatches WHEN 0
                BEGIN SELECT RAISE(ABORT, 'previous fixture trigger'); END;
        """)
        db.execute("INSERT INTO decision_extension VALUES (?,157,227)", ("e" * 64,))
        db.execute("INSERT INTO decision_continuation VALUES (?,166,218)", ("f" * 64,))
        db.execute("INSERT INTO successor46_decision VALUES (1,?,345,148)", (previous,))
        db.execute("INSERT INTO successor46_resume VALUES (1,?)", (previous,))
        db.executemany(
            "INSERT INTO dispatches (request_id, split_launch) VALUES (?,?)",
            [(f"settled-{i}", previous if i >= 345 else None) for i in range(399)],
        )
    return budget


def check():
    previous, fresh = "a" * 64, "b" * 64
    with TemporaryDirectory() as directory:
        budget = fixture(Path(directory) / "offline.sqlite3", previous)
        for launch, old, allowance in ((previous, previous, 92), (fresh, previous, 96)):
            try:
                budget.admit_separate_preparation(launch, old, allowance)
            except ValueError:
                pass
            else:
                raise AssertionError("Invalid new admission")
        budget.admit_separate_preparation(fresh, previous, 92)
        try:
            budget.admit_separate_preparation("c" * 64, previous, 92)
        except ValueError:
            pass
        else:
            raise AssertionError("Second admission accepted")
        assert not budget.reserve("stopped-launch", decision_retry=previous)
        budget.resume_separate_preparation(fresh, "d" * 64, 92)
        try:
            budget.resume_separate_preparation(fresh, "d" * 64, 92)
        except ValueError:
            pass
        else:
            raise AssertionError("separate preparation resumed twice")
        with ThreadPoolExecutor(max_workers=8) as workers:
            accepted = sum(
                workers.map(
                    lambda i: budget.reserve(f"attempt-{i}", decision_retry=fresh),
                    range(100),
                )
            )
        assert accepted == 92
        with closing(budget.connect()) as db:
            assert db.execute("SELECT COUNT(*) FROM dispatches").fetchone() == (491,)
    sys.stdout.write(
        "Concurrent ledger rehearsal admitted exactly 92 attempts, rejected the stopped launch and rejected a second admission."
        + "\n"
    )


if __name__ == "__main__":
    check()
