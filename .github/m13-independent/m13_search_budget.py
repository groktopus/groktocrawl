"""Keep launch-bound search reservations across relay restarts."""

import os
import re
import sqlite3
import stat
from collections import defaultdict
from contextlib import closing
from pathlib import Path


class SearchBudget:
    """Reserve once before dispatch. An unsettled request stops later work."""

    serving_pairs: int
    total_limit: int

    def __init__(self, path: Path, launch: str):
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise PermissionError("The search ledger must be an owner-private file")
        self.path = path.absolute()
        with closing(self.connect()) as db:
            if db.execute(
                "SELECT launch FROM campaign WHERE singleton=1"
            ).fetchone() != (launch,):
                raise ValueError("The search ledger belongs to a different launch")

    @classmethod
    def initialize(
        cls,
        path: Path,
        launch: str,
        windows: dict[str, int],
        *,
        closed_windows: tuple[str, ...] = (),
    ):
        if not isinstance(launch, str) or re.fullmatch(r"[0-9a-f]{64}", launch) is None:
            raise ValueError("A sealed launch digest is required")
        by_pair = defaultdict(set)
        serving_pairs = 0
        for name, limit in windows.items():
            matched = re.fullmatch(
                r"(m13-[a-f0-9]{12}-0[12]):(control|treatment|components)", name
            )
            if matched is None or type(limit) is not int:
                raise ValueError("Unknown search window")
            pair, arm = matched.groups()
            if limit != (3 if arm == "components" else 2):
                raise ValueError("Wrong allowance for the search window")
            by_pair[pair].add(arm)
        for arms in by_pair.values():
            if arms == {"control", "treatment", "components"}:
                serving_pairs += 1
            elif arms != {"components"}:
                raise ValueError("Both serving arms must share the alternate provider")
        if (len(by_pair), serving_pairs, sum(windows.values())) != (
            46,
            cls.serving_pairs,
            cls.total_limit,
        ):
            raise ValueError("The launch does not match its sealed search profile")
        closed = set(closed_windows)
        if not closed <= windows.keys() or len(closed) != len(closed_windows):
            raise ValueError("Unknown or repeated closed search window")
        parent = path.parent.lstat()
        if (
            not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.getuid()
            or parent.st_mode & 0o077
        ):
            raise PermissionError("The search ledger directory must be owner-private")
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript(
                """
                CREATE TABLE campaign (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    launch TEXT NOT NULL
                );
                CREATE TABLE windows (
                    name TEXT PRIMARY KEY,
                    allowance INTEGER NOT NULL CHECK(allowance IN (2, 3)),
                    closed INTEGER NOT NULL CHECK(closed IN (0, 1))
                );
                CREATE TABLE dispatches (
                    receipt TEXT PRIMARY KEY,
                    window TEXT NOT NULL REFERENCES windows(name),
                    delivered INTEGER CHECK(delivered IN (0, 1))
                );
                """
            )
            db.execute("INSERT INTO campaign VALUES (1,?)", (launch,))
            db.executemany(
                "INSERT INTO windows VALUES (?,?,?)",
                ((name, limit, name in closed) for name, limit in windows.items()),
            )
        return cls(path, launch)

    def connect(self):
        db = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True)
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def check_window(self, window: str) -> None:
        with closing(self.connect()) as db:
            if not db.execute(
                "SELECT 1 FROM windows WHERE name=? AND closed=0", (window,)
            ).fetchone():
                raise ValueError("Unallocated search window")

    def reserve(self, window: str, receipt: str) -> bool:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            allowed = db.execute(
                """
                SELECT w.allowance,
                       (SELECT COUNT(*) FROM dispatches WHERE window=w.name),
                       (SELECT COUNT(*) FROM dispatches),
                       EXISTS(SELECT 1 FROM dispatches d JOIN windows z ON z.name=d.window
                              WHERE d.delivered IS NULL OR (d.delivered=0 AND z.closed=0))
                FROM windows w WHERE w.name=? AND w.closed=0
                """,
                (window,),
            ).fetchone()
            if allowed is None:
                return False
            allowance, used, total, unavailable = allowed
            if used >= allowance or total >= self.total_limit or unavailable:
                return False
            db.execute("INSERT INTO dispatches VALUES (?,?,NULL)", (receipt, window))
            return True

    def close_settled(self, evidence: dict[str, dict[str, bool]]) -> None:
        """Retire a completed pair without clearing unsettled reservations."""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not any(
                delivered is False
                for rows in evidence.values()
                for delivered in rows.values()
            ):
                raise ValueError("A settled unavailable receipt is required")
            for window, expected in evidence.items():
                stored = dict(
                    db.execute(
                        "SELECT receipt, delivered FROM dispatches WHERE window=?",
                        (window,),
                    )
                )
                if (
                    any(value is None for value in stored.values())
                    or stored != expected
                ):
                    raise ValueError("Search ledger differs from settled receipts")
                changed = db.execute(
                    "UPDATE windows SET closed=1 WHERE name=?", (window,)
                ).rowcount
                if changed != 1:
                    raise ValueError("Search window is absent")

    def finish(
        self,
        window: str,
        receipt: str,
        *,
        delivered: bool,
        close_unavailable_window: bool = False,
    ) -> None:
        if delivered and close_unavailable_window:
            raise ValueError("Only a settled unavailable window may be closed")
        with closing(self.connect()) as db, db:
            updated = db.execute(
                "UPDATE dispatches SET delivered=? "
                "WHERE receipt=? AND window=? AND delivered IS NULL",
                (int(delivered), receipt, window),
            ).rowcount
            if updated != 1:
                raise ValueError("Search receipt is absent or already settled")
            if close_unavailable_window:
                closed = db.execute(
                    "UPDATE windows SET closed=1 WHERE name=? AND closed=0",
                    (window,),
                ).rowcount
                if closed != 1:
                    raise ValueError("Search window is absent or already closed")
