"""Exercise actual reservations for a fresh 48-attempt split decision."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory

fixture = run_path(str(Path(__file__).with_name("test_separate_budget.py")))["fixture"]


@contextmanager
def rejects(message=""):
    try:
        yield
    except ValueError as error:
        assert message in str(error)
    else:
        raise AssertionError("The meter accepted invalid admission data")


def test_bounded_split_requires_exact_previous_spend_and_caps_all_dispatches():
    retired = "a" * 64
    stopped = "b" * 64
    fresh = "c" * 64
    with TemporaryDirectory() as directory:
        budget = fixture(Path(directory) / "offline.sqlite3", retired)
        budget.admit_separate_preparation(stopped, retired, 92)
        budget.resume_separate_preparation(stopped, "d" * 64, 92)
        with rejects("ledger does not match"):
            budget.admit_bounded_split(fresh, stopped, 48)
        for i in range(39):
            assert budget.reserve(f"prior-{i}", decision_retry=stopped)
        for candidate, previous, allowance in (
            (stopped, stopped, 48),
            (fresh, stopped, 49),
            (fresh, retired, 48),
        ):
            with rejects():
                budget.admit_bounded_split(candidate, previous, allowance)
        budget.admit_bounded_split(fresh, stopped, 48)
        assert budget.status()["request_limit"] == 486
        with rejects("ledger does not match"):
            budget.admit_bounded_split("d" * 64, stopped, 48)
        assert not budget.reserve("stale", decision_retry=stopped)
        assert not budget.reserve("unbound")
        assert budget.reserve("refundable", decision_retry=fresh)
        with ThreadPoolExecutor(max_workers=8) as threads:
            accepted = sum(
                threads.map(
                    lambda i: budget.reserve(f"new-{i}", decision_retry=fresh),
                    range(120),
                )
            )
        assert accepted == 47
        budget.release_nonbillable("refundable")
        assert not budget.reserve("refunded-is-still-an-attempt", decision_retry=fresh)
        with closing(budget.connect()) as db:
            assert db.execute("SELECT COUNT(*) FROM dispatches").fetchone() == (486,)
            assert budget.separate_preparation_admission(db) == (stopped, 399, 92)


if __name__ == "__main__":
    test_bounded_split_requires_exact_previous_spend_and_caps_all_dispatches()
