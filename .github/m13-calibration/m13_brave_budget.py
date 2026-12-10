"""Persistent admission for the remaining $1.66 of milestone Brave spend."""

import os
import re
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

REQUEST_LIMIT = 332
APPLICATION_ID = 0x4D313342


class BraveBudget:
    def __init__(self, path: Path):
        meta = path.lstat()
        if (
            not stat.S_ISREG(meta.st_mode)
            or meta.st_uid != os.getuid()
            or meta.st_mode & 0o077
        ):
            raise PermissionError("Brave budget requires an owner-private ledger")
        parent = path.parent.lstat()
        if (
            not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.getuid()
            or parent.st_mode & 0o077
        ):
            raise PermissionError("Brave budget requires an owner-private directory")
        self.path = path.absolute()
        with closing(self.connect()) as connection:
            if connection.execute("PRAGMA application_id").fetchone() != (
                APPLICATION_ID,
            ):
                raise ValueError("Unexpected Brave budget ledger")

    @classmethod
    def initialize(cls, path: Path):
        """Create the campaign ledger once. Use the same path for every run."""
        with os.fdopen(
            os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
        ):
            pass
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(f"PRAGMA application_id = {APPLICATION_ID}")
            connection.execute(
                "CREATE TABLE dispatches ("
                "request_id TEXT PRIMARY KEY, nonbillable INTEGER NOT NULL DEFAULT 0 "
                "CHECK(nonbillable IN (0, 1)))"
            )
            connection.execute(
                "CREATE TABLE milestone_launches ("
                "phase TEXT PRIMARY KEY CHECK(phase IN ('calibration', 'decision')), "
                "manifest_sha256 TEXT NOT NULL UNIQUE, "
                "request_allowance INTEGER NOT NULL CHECK(request_allowance > 0), "
                "qualified INTEGER NOT NULL DEFAULT 0 CHECK(qualified IN (0, 1)))"
            )
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return cls(path)

    def connect(self):
        connection = sqlite3.connect(f"{self.path.as_uri()}?mode=rw", uri=True)
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    def admit_launch(self, phase, digest, projected):
        phase_max = {"calibration": 14, "decision": 315}
        if (
            phase not in phase_max
            or not isinstance(digest, str)
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or type(projected) is not int
            or not 0 < projected <= phase_max[phase]
            or (phase == "decision" and projected != phase_max[phase])
        ):
            raise ValueError("Launch outside the milestone budget")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            reservations = connection.execute(
                "SELECT phase, request_allowance, qualified FROM milestone_launches"
            ).fetchall()
            if any(row[0] == phase for row in reservations):
                raise ValueError("This phase already has an admitted launch")
            if phase == "decision" and not any(
                row[0] == "calibration" and row[2] for row in reservations
            ):
                raise ValueError("Development qualification has not passed")
            if sum(row[1] for row in reservations) + projected > REQUEST_LIMIT:
                raise ValueError("Milestone allowance exhausted")
            connection.execute(
                "INSERT INTO milestone_launches (phase, manifest_sha256, request_allowance) "
                "VALUES (?, ?, ?)",
                (phase, digest, projected),
            )

    def mark_calibration_qualified(self, digest):
        with closing(self.connect()) as connection, connection:
            changed = connection.execute(
                "UPDATE milestone_launches SET qualified = 1 "
                "WHERE phase = 'calibration' AND manifest_sha256 = ? AND qualified = 0",
                (digest,),
            ).rowcount
            if changed != 1:
                raise ValueError("No matching pending calibration")

    def status(self):
        with closing(self.connect()) as connection:
            retained, attempted = connection.execute(
                "SELECT COALESCE(SUM(1 - nonbillable), 0), COUNT(*) FROM dispatches"
            ).fetchone()
            launches = connection.execute(
                "SELECT phase, request_allowance, qualified FROM milestone_launches ORDER BY phase"
            ).fetchall()
        return {
            "request_limit": REQUEST_LIMIT,
            "retained_reservations": retained,
            "attempted_requests": attempted,
            "phase_allocations": {
                phase: {"ceiling": ceiling, "qualified": bool(ready)}
                for phase, ceiling, ready in launches
            },
        }

    def reserve(self, identity):
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            used = connection.execute(
                "SELECT count(*) FROM dispatches WHERE nonbillable = 0"
            ).fetchone()[0]
            if used >= REQUEST_LIMIT:
                return False
            connection.execute(
                "INSERT INTO dispatches (request_id) VALUES (?)", (identity,)
            )
            return True

    def release_nonbillable(self, identity):
        with closing(self.connect()) as connection, connection:
            changed = connection.execute(
                "UPDATE dispatches SET nonbillable = 1 WHERE request_id = ? AND nonbillable = 0",
                (identity,),
            ).rowcount
            if changed != 1:
                raise ValueError("Missing or reconciled Brave reservation")
