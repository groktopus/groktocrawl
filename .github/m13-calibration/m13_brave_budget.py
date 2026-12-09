"""Persistent admission for the remaining $1.66 of milestone Brave spend."""

import os
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

REQUEST_LIMIT = 332
APPLICATION_ID = 0x4D313342


class BraveBudget:
    def __init__(self, path: Path):
        meta = path.lstat()
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
            raise PermissionError("Brave budget requires an owner-private ledger")
        parent = path.parent.lstat()
        if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or parent.st_mode & 0o077:
            raise PermissionError("Brave budget requires an owner-private directory")
        self.path = path.absolute()
        with closing(self.connect()) as connection:
            if connection.execute("PRAGMA application_id").fetchone() != (APPLICATION_ID,):
                raise ValueError("Unexpected Brave budget ledger")

    @classmethod
    def initialize(cls, path: Path):
        """Create the campaign ledger once. Use the same path for every run."""
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"):
            pass
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(f"PRAGMA application_id = {APPLICATION_ID}")
            connection.execute(
                "CREATE TABLE dispatches ("
                "request_id TEXT PRIMARY KEY, nonbillable INTEGER NOT NULL DEFAULT 0 "
                "CHECK(nonbillable IN (0, 1)))"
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

    def reserve(self, identity):
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            used = connection.execute(
                "SELECT count(*) FROM dispatches WHERE nonbillable = 0"
            ).fetchone()[0]
            if used >= REQUEST_LIMIT:
                return False
            connection.execute("INSERT INTO dispatches (request_id) VALUES (?)", (identity,))
            return True

    def release_nonbillable(self, identity):
        with closing(self.connect()) as connection, connection:
            changed = connection.execute(
                "UPDATE dispatches SET nonbillable = 1 WHERE request_id = ? AND nonbillable = 0",
                (identity,),
            ).rowcount
            if changed != 1:
                raise ValueError("Missing or reconciled Brave reservation")
