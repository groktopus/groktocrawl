"""Verify the hard eight-attempt limit without contacting any provider."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from runpy import run_path
from sqlite3 import IntegrityError
from tempfile import TemporaryDirectory

prior_tests = run_path(str(Path(__file__).with_name("test_bounded_split_budget.py")))
fixture = prior_tests["fixture"]
rejects = prior_tests["rejects"]


def test_followup_limit_preserves_prior_attempts_and_refuses_replay():
    prior, separate, stopped, fresh = (char * 64 for char in "abcd")
    with TemporaryDirectory() as directory:
        budget = fixture(Path(directory) / "offline.sqlite3", prior)
        budget.admit_separate_preparation(separate, prior, 92)
        budget.resume_separate_preparation(separate, "e" * 64, 92)
        for i in range(39):
            assert budget.reserve(f"separate-{i}", decision_retry=separate)
        budget.admit_bounded_split(stopped, separate, 48)
        for i in range(42):
            assert budget.reserve(f"bounded-{i}", decision_retry=stopped)
        with rejects("ledger does not match"):
            budget.admit_followup_split(fresh, stopped, 8)
        assert budget.status()["request_limit"] == 486
        assert budget.reserve("bounded-final", decision_retry=stopped)
        assert budget.status()["attempted_requests"] == 481
        for launch, previous, allowance in (
            (stopped, stopped, 8),
            (fresh, stopped, 10),
            (fresh, separate, 8),
        ):
            with rejects():
                budget.admit_followup_split(launch, previous, allowance)

        budget.admit_followup_split(fresh, stopped, 8)
        assert budget.status()["request_limit"] == 489
        assert not budget.reserve("stale", decision_retry=stopped)
        assert not budget.reserve("unbound")
        with rejects("ledger does not match"):
            budget.admit_followup_split("f" * 64, stopped, 8)
        with ThreadPoolExecutor(max_workers=7) as pool:
            admitted = list(pool.map(
                lambda i: budget.reserve(f"followup-{i}", decision_retry=fresh),
                range(70),
            ))
        assert sum(admitted) == 8
        budget.release_nonbillable(f"followup-{admitted.index(True)}")
        assert not budget.reserve("refunded-is-still-an-attempt", decision_retry=fresh)
        with closing(budget.connect()) as db:
            assert budget.bounded_split_admission(db) == (stopped, 438, 48)
            assert budget.followup_split_admission(db) == (fresh, 481, 8)
            assert db.execute(
                "SELECT COUNT(*) FROM dispatches WHERE split_launch=?", (stopped,)
            ).fetchone() == (43,)
            assert db.execute("SELECT COUNT(*) FROM dispatches").fetchone() == (489,)
            try:
                entry = db.execute(
                    "SELECT extension_launch, continuation_proof FROM dispatches "
                    "WHERE split_launch=? LIMIT 1", (fresh,)
                ).fetchone()
                db.execute(
                    "INSERT INTO dispatches (request_id, extension_launch, continuation_proof, split_launch) VALUES (?,?,?,?)",
                    ("raw-overspend", *entry, fresh),
                )
            except IntegrityError as error:
                assert "Outside the follow-up split allowance" in str(error)
            else:
                raise AssertionError("Direct SQL dispatch bypassed the cap")


if __name__ == "__main__":
    test_followup_limit_preserves_prior_attempts_and_refuses_replay()
    print("The local ledger admitted eight of seventy concurrent reservations, and blocked the next SQL insert.")
