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

    @staticmethod
    def recovery(connection):
        table = connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'calibration_recovery'"
        ).fetchone()
        if table is None:
            return None
        return connection.execute(
            "SELECT manifest_sha256, settled_original_attempts, request_allowance, qualified "
            "FROM calibration_recovery WHERE singleton = 1"
        ).fetchone()

    def admit_requalification(self, digest, original, settled_attempts, projected):
        if (
            not re.fullmatch(r"[a-f0-9]{64}", digest)
            or not re.fullmatch(r"[a-f0-9]{64}", original)
            or digest == original
            or type(settled_attempts) is not int
            or settled_attempts <= 0
            or type(projected) is not int
            or projected != 7
            or settled_attempts + projected + 315 > REQUEST_LIMIT
        ):
            raise ValueError(
                "Requalification would displace the full held-out allocation"
            )
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            prior = connection.execute(
                "SELECT phase, manifest_sha256, request_allowance, qualified FROM milestone_launches"
            ).fetchall()
            retained, attempted = connection.execute(
                "SELECT COALESCE(SUM(1 - nonbillable), 0), COUNT(*) FROM dispatches"
            ).fetchone()
            if (
                prior != [("calibration", original, 14, 0)]
                or self.recovery(connection) is not None
                or retained != settled_attempts
                or attempted != settled_attempts
            ):
                raise ValueError(
                    "Requalification must follow the exact settled failed calibration"
                )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS calibration_recovery ("
                "singleton INTEGER PRIMARY KEY CHECK(singleton = 1), "
                "manifest_sha256 TEXT NOT NULL UNIQUE, "
                "settled_original_attempts INTEGER NOT NULL CHECK(settled_original_attempts > 0), "
                "request_allowance INTEGER NOT NULL CHECK(request_allowance = 7), "
                "qualified INTEGER NOT NULL DEFAULT 0 CHECK(qualified IN (0, 1)))"
            )
            connection.execute(
                "INSERT INTO calibration_recovery "
                "(singleton, manifest_sha256, settled_original_attempts, request_allowance) "
                "VALUES (1, ?, ?, ?)",
                (digest, settled_attempts, projected),
            )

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
            recovery = self.recovery(connection)
            qualified = any(row[0] == "calibration" and row[2] for row in reservations)
            reserved = sum(row[1] for row in reservations)
            if recovery is not None:
                recovery_digest, settled, allowance, qualified = recovery
                if recovery_digest == digest:
                    raise ValueError("The decision requires a distinct launch")
                reserved = settled + allowance
            if phase == "decision" and not qualified:
                raise ValueError("Development qualification has not passed")
            if reserved + projected > REQUEST_LIMIT:
                raise ValueError("Milestone allowance exhausted")
            connection.execute(
                "INSERT INTO milestone_launches (phase, manifest_sha256, request_allowance) "
                "VALUES (?, ?, ?)",
                (phase, digest, projected),
            )

    def admit_captured_decision(
        self, digest, projected, requalification, replay, revision
    ):
        """Admit the fresh decision after a search-free repair qualification."""
        if (
            any(
                not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value)
                for value in (digest, requalification, replay)
            )
            or len({digest, requalification, replay}) != 3
            or type(projected) is not int
            or projected != 315
            or not isinstance(revision, str)
            or not re.fullmatch(r"[a-f0-9]{40}", revision)
        ):
            raise ValueError("Invalid captured qualification or decision binding")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            prior = connection.execute(
                "SELECT phase, request_allowance, qualified FROM milestone_launches"
            ).fetchall()
            used, attempted = connection.execute(
                "SELECT COALESCE(SUM(1 - nonbillable), 0), COUNT(*) FROM dispatches"
            ).fetchone()
            if (
                prior != [("calibration", 14, 0)]
                or self.recovery(connection) != (requalification, 9, 7, 0)
                or used != 16
                or attempted != 16
                or attempted + projected > REQUEST_LIMIT
            ):
                raise ValueError(
                    "Captured qualification requires the two settled failed live phases"
                )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS captured_qualification ("
                "singleton INTEGER PRIMARY KEY CHECK(singleton = 1), "
                "decision_manifest_sha256 TEXT NOT NULL UNIQUE, "
                "replay_sha256 TEXT NOT NULL UNIQUE, "
                "candidate_revision TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO captured_qualification VALUES (1, ?, ?, ?)",
                (digest, replay, revision),
            )
            connection.execute(
                "INSERT INTO milestone_launches (phase, manifest_sha256, request_allowance) "
                "VALUES ('decision', ?, ?)",
                (digest, projected),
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

    def mark_requalification_qualified(self, digest):
        with closing(self.connect()) as connection, connection:
            changed = connection.execute(
                "UPDATE calibration_recovery SET qualified = 1 "
                "WHERE singleton = 1 AND manifest_sha256 = ? AND qualified = 0",
                (digest,),
            ).rowcount
            if changed != 1:
                raise ValueError("No matching pending requalification")

    def status(self):
        with closing(self.connect()) as connection:
            retained, attempted = connection.execute(
                "SELECT COALESCE(SUM(1 - nonbillable), 0), COUNT(*) FROM dispatches"
            ).fetchone()
            launches = connection.execute(
                "SELECT phase, request_allowance, qualified FROM milestone_launches ORDER BY phase"
            ).fetchall()
            recovery = self.recovery(connection)
            retry = self.retry_admission(connection)
            extension = self.extension_admission(connection)
            authorized_split = (
                self.followup_split_admission(connection)
                or self.bounded_split_admission(connection)
                or self.separate_preparation_admission(connection)
                or self.successor46_admission(connection)
                or self.independent46_admission(connection)
                or self.fresh46_admission(connection)
                or self.split_route46_admission(connection)
                or self.split_post800_admission(connection)
                or self.split_post796_admission(connection)
                or self.split_plan_reuse_admission(connection)
                or self.split_confidence_admission(connection)
            )
        phases = {
            phase: {"ceiling": ceiling, "qualified": bool(ready)}
            for phase, ceiling, ready in launches
        }
        if recovery is not None:
            _, settled, allowance, ready = recovery
            phases["calibration"]["settled_attempts"] = settled
            phases["requalification"] = {"ceiling": allowance, "qualified": bool(ready)}
        return {
            "request_limit": (
                sum(authorized_split[1:])
                if authorized_split is not None
                else REQUEST_LIMIT
                if extension is None
                else sum(extension[1:])
            ),
            "decision_extension": (
                {
                    "ceiling": extension[2],
                    "attempted_requests": attempted - extension[1],
                }
                if extension is not None
                else None
            ),
            "retained_reservations": retained,
            "attempted_requests": attempted,
            "phase_allocations": phases,
            "decision_retry": (
                {
                    "ceiling": retry[2],
                    "attempted_requests": min(
                        attempted, extension[1] if extension else attempted
                    )
                    - retry[1],
                }
                if retry is not None
                else None
            ),
        }

    @staticmethod
    def retry_admission(connection):
        table = connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE name = 'decision_retry'"
        ).fetchone()
        if table is None:
            return None
        return connection.execute(
            "SELECT launch_sha256, prior_attempts, allowance FROM decision_retry"
        ).fetchone()

    def admit_decision_retry(
        self, digest, stopped_digest, stopped_dossier, projected, prior_retained
    ):
        """Record one fresh decision against the existing ledger without deleting history."""
        digests = (digest, stopped_digest, stopped_dossier)
        if (
            any(
                not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value)
                for value in digests
            )
            or len(set(digests)) != len(digests)
            or type(projected) is not int
            or projected != 270
            or type(prior_retained) is not int
            or not 0 <= prior_retained <= REQUEST_LIMIT
        ):
            raise ValueError("Invalid reduced decision binding")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            stopped = connection.execute(
                "SELECT manifest_sha256, request_allowance, qualified "
                "FROM milestone_launches WHERE phase = 'decision'"
            ).fetchone()
            retained, attempted = connection.execute(
                "SELECT COALESCE(SUM(1 - nonbillable), 0), COUNT(*) FROM dispatches"
            ).fetchone()
            if (
                stopped != (stopped_digest, 315, 0)
                or retained != prior_retained
                or self.retry_admission(connection) is not None
                or retained + projected > REQUEST_LIMIT
            ):
                raise ValueError("Reduced decision is outside the remaining campaign")
            connection.execute(
                "CREATE TABLE decision_retry ("
                "singleton INTEGER PRIMARY KEY CHECK(singleton = 1), "
                "launch_sha256 TEXT NOT NULL UNIQUE, stopped_sha256 TEXT NOT NULL, "
                "dossier_sha256 TEXT NOT NULL, prior_attempts INTEGER NOT NULL, "
                "allowance INTEGER NOT NULL CHECK(allowance > 0))"
            )
            connection.execute(
                "INSERT INTO decision_retry VALUES (1, ?, ?, ?, ?, ?)",
                (digest, stopped_digest, stopped_dossier, attempted, projected),
            )

    @staticmethod
    def extension_admission(connection):
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = 'decision_extension'"
            ).fetchone()
            is None
        ):
            return None
        return connection.execute(
            "SELECT launch_sha256, prior_attempts, allowance FROM decision_extension"
        ).fetchone()

    def admit_decision_extension(self, digest, stopped_digest, dossier_digest):
        digests = (digest, stopped_digest, dossier_digest)
        if len(set(digests)) != 3 or any(
            not re.fullmatch(r"[a-f0-9]{64}", value) for value in digests
        ):
            raise ValueError("Invalid fresh decision binding")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            retry = self.retry_admission(connection)
            retained, attempted = connection.execute(
                "SELECT COALESCE(SUM(1 - nonbillable), 0), COUNT(*) FROM dispatches"
            ).fetchone()
            if (
                retry != (stopped_digest, 31, 270)
                or (retained, attempted) != (114, 114)
                or self.extension_admission(connection) is not None
            ):
                raise ValueError("Expected the exact stopped retry and budget balance")
            connection.execute(
                "CREATE TABLE decision_extension ("
                "singleton INTEGER PRIMARY KEY CHECK(singleton = 1), "
                "launch_sha256 TEXT NOT NULL UNIQUE, stopped_sha256 TEXT NOT NULL, "
                "dossier_sha256 TEXT NOT NULL, "
                "prior_attempts INTEGER NOT NULL CHECK(prior_attempts = 114), "
                "allowance INTEGER NOT NULL CHECK(allowance = 270))"
            )
            connection.execute(
                "INSERT INTO decision_extension VALUES (1, ?, ?, ?, ?, 270)",
                (digest, stopped_digest, dossier_digest, attempted),
            )
            connection.execute(
                "ALTER TABLE dispatches ADD COLUMN extension_launch TEXT"
            )
            # Old meters omit this column. Apply the new authorization at the
            # database boundary as well as in the updated meter.
            connection.execute(
                "CREATE TRIGGER require_extension_launch BEFORE INSERT ON dispatches "
                "WHEN NEW.extension_launch IS NOT "
                "(SELECT launch_sha256 FROM decision_extension WHERE singleton = 1) OR "
                "(SELECT COUNT(*) FROM dispatches) >= "
                "(SELECT prior_attempts + allowance FROM decision_extension WHERE singleton = 1) "
                "BEGIN SELECT RAISE(ABORT, 'Outside the approved decision extension'); END"
            )

    @staticmethod
    def continuation_admission(connection):
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = 'decision_continuation'"
            ).fetchone()
            is None
        ):
            return None
        return connection.execute(
            "SELECT proof_sha256, prior_attempts, allowance FROM decision_continuation"
        ).fetchone()

    def admit_decision_continuation(self, digest, proof, previous_attempts, allowance):
        if (
            digest == proof
            or any(
                not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value)
                for value in (digest, proof)
            )
            or type(previous_attempts) is not int
            or previous_attempts != 129
            or type(allowance) is not int
            or allowance != 246
        ):
            raise ValueError("Invalid stopped decision continuation")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if (
                self.extension_admission(connection) != (digest, 114, 270)
                or self.continuation_admission(connection) is not None
                or connection.execute(
                    "SELECT COUNT(*), COALESCE(SUM(1 - nonbillable), 0) FROM dispatches"
                ).fetchone()
                != (previous_attempts, previous_attempts)
            ):
                raise ValueError("The live ledger differs from the sealed stop")
            connection.execute(
                "CREATE TABLE decision_continuation ("
                "singleton INTEGER PRIMARY KEY CHECK(singleton = 1), "
                "proof_sha256 TEXT NOT NULL UNIQUE, "
                "prior_attempts INTEGER NOT NULL CHECK(prior_attempts = 129), "
                "allowance INTEGER NOT NULL CHECK(allowance = 246))"
            )
            connection.execute(
                "INSERT INTO decision_continuation VALUES (1, ?, ?, ?)",
                (proof, previous_attempts, allowance),
            )
            connection.execute(
                "ALTER TABLE dispatches ADD COLUMN continuation_proof TEXT"
            )
            connection.execute(
                "CREATE TRIGGER require_continuation_proof BEFORE INSERT ON dispatches "
                "WHEN NEW.continuation_proof IS NOT "
                "(SELECT proof_sha256 FROM decision_continuation WHERE singleton = 1) OR "
                "(SELECT COUNT(*) FROM dispatches) >= "
                "(SELECT prior_attempts + allowance FROM decision_continuation WHERE singleton = 1) "
                "BEGIN SELECT RAISE(ABORT, 'Outside the sealed decision continuation'); END"
            )

    @staticmethod
    def split_admission(connection):
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = 'split_decision'"
            ).fetchone()
            is None
        ):
            return None
        return connection.execute(
            "SELECT launch_sha256, prior_attempts, allowance FROM split_decision"
        ).fetchone()

    def admit_split_decision(self, launch, continuation_proof, projected):
        if (
            not re.fullmatch(r"[a-f0-9]{64}", launch)
            or not re.fullmatch(r"[a-f0-9]{64}", continuation_proof)
            or launch == continuation_proof
            or projected != 180
        ):
            raise ValueError("Invalid split decision allowance")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            extension = self.extension_admission(connection)
            if (
                extension is None
                or extension[1:] != (114, 270)
                or launch == extension[0]
                or self.continuation_admission(connection)
                != (continuation_proof, 129, 246)
                or self.split_admission(connection) is not None
                or connection.execute(
                    "SELECT COUNT(*), COALESCE(SUM(1 - nonbillable), 0) FROM dispatches"
                ).fetchone()
                != (157, 157)
            ):
                raise ValueError("Split decision requires the settled prior campaign")
            connection.execute(
                "CREATE TABLE split_decision ("
                "singleton INTEGER PRIMARY KEY CHECK(singleton = 1), "
                "launch_sha256 TEXT NOT NULL UNIQUE, "
                "prior_attempts INTEGER NOT NULL CHECK(prior_attempts = 157), "
                "allowance INTEGER NOT NULL CHECK(allowance = 180))"
            )
            connection.execute(
                "INSERT INTO split_decision VALUES (1, ?, 157, 180)", (launch,)
            )
            connection.execute("ALTER TABLE dispatches ADD COLUMN split_launch TEXT")
            connection.execute(
                "CREATE TRIGGER require_split_launch BEFORE INSERT ON dispatches "
                "WHEN NEW.split_launch IS NOT "
                "(SELECT launch_sha256 FROM split_decision WHERE singleton = 1) OR "
                "(SELECT COUNT(*) FROM dispatches) >= "
                "(SELECT prior_attempts + allowance FROM split_decision WHERE singleton = 1) "
                "BEGIN SELECT RAISE(ABORT, 'Outside the split decision allowance'); END"
            )

    @staticmethod
    def split_recovery_admission(connection):
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = 'split_recovery'"
            ).fetchone()
            is None
        ):
            return None
        return connection.execute(
            "SELECT launch_sha256, prior_attempts, allowance FROM split_recovery"
        ).fetchone()

    def admit_split_recovery(
        self, launch, stopped_launch, continuation_proof, projected
    ):
        if (
            not re.fullmatch(r"[a-f0-9]{64}", launch)
            or launch in {stopped_launch, continuation_proof}
            or projected != 180
        ):
            raise ValueError("Invalid replacement split decision allowance")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            extension = self.extension_admission(connection)
            if (
                extension is None
                or extension[1:] != (114, 270)
                or launch == extension[0]
                or self.continuation_admission(connection)
                != (continuation_proof, 129, 246)
                or self.split_admission(connection) != (stopped_launch, 157, 180)
                or self.split_recovery_admission(connection) is not None
                or connection.execute(
                    "SELECT COUNT(*), COALESCE(SUM(1 - nonbillable), 0), "
                    "SUM(CASE WHEN split_launch = ? THEN 1 ELSE 0 END) FROM dispatches",
                    (stopped_launch,),
                ).fetchone()
                != (166, 166, 9)
            ):
                raise ValueError(
                    "Replacement requires the exact stopped split decision"
                )
            connection.execute(
                "CREATE TABLE split_recovery ("
                "singleton INTEGER PRIMARY KEY CHECK(singleton = 1), "
                "launch_sha256 TEXT NOT NULL UNIQUE, "
                "prior_attempts INTEGER NOT NULL CHECK(prior_attempts = 166), "
                "allowance INTEGER NOT NULL CHECK(allowance = 180))"
            )
            connection.execute(
                "INSERT INTO split_recovery VALUES (1, ?, 166, 180)", (launch,)
            )
            connection.execute("DROP TRIGGER require_split_launch")
            connection.execute(
                "CREATE TRIGGER require_split_launch BEFORE INSERT ON dispatches "
                "WHEN NEW.split_launch IS NOT "
                "(SELECT launch_sha256 FROM split_recovery WHERE singleton = 1) OR "
                "(SELECT COUNT(*) FROM dispatches) >= "
                "(SELECT prior_attempts + allowance FROM split_recovery WHERE singleton = 1) "
                "BEGIN SELECT RAISE(ABORT, 'Outside the replacement split allowance'); END"
            )

    @staticmethod
    def split_repair_admission(connection):
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = 'split_repair'"
            ).fetchone()
            is None
        ):
            return None
        return connection.execute(
            "SELECT launch_sha256, prior_attempts, allowance FROM split_repair"
        ).fetchone()

    def admit_split_repair(self, launch, stopped_launch, continuation_proof, projected):
        if (
            not re.fullmatch(r"[a-f0-9]{64}", launch)
            or launch in {stopped_launch, continuation_proof}
            or projected != 180
        ):
            raise ValueError("Invalid repaired candidate allowance")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            extension = self.extension_admission(connection)
            if (
                extension is None
                or extension[1:] != (114, 270)
                or launch == extension[0]
                or self.continuation_admission(connection)
                != (continuation_proof, 129, 246)
                or self.split_recovery_admission(connection)
                != (stopped_launch, 166, 180)
                or self.split_repair_admission(connection) is not None
                or connection.execute(
                    "SELECT COUNT(*), COALESCE(SUM(1 - nonbillable), 0), "
                    "SUM(CASE WHEN split_launch = ? THEN 1 ELSE 0 END) FROM dispatches",
                    (stopped_launch,),
                ).fetchone()
                != (178, 178, 12)
            ):
                raise ValueError(
                    "Repair requires the exact stopped replacement decision"
                )
            connection.execute(
                "CREATE TABLE split_repair ("
                "singleton INTEGER PRIMARY KEY CHECK(singleton = 1), "
                "launch_sha256 TEXT NOT NULL UNIQUE, "
                "prior_attempts INTEGER NOT NULL CHECK(prior_attempts = 178), "
                "allowance INTEGER NOT NULL CHECK(allowance = 180))"
            )
            connection.execute(
                "INSERT INTO split_repair VALUES (1, ?, 178, 180)", (launch,)
            )
            connection.execute("DROP TRIGGER require_split_launch")
            connection.execute(
                "CREATE TRIGGER require_split_launch BEFORE INSERT ON dispatches "
                "WHEN NEW.split_launch IS NOT "
                "(SELECT launch_sha256 FROM split_repair WHERE singleton = 1) OR "
                "(SELECT COUNT(*) FROM dispatches) >= "
                "(SELECT prior_attempts + allowance FROM split_repair WHERE singleton = 1) "
                "BEGIN SELECT RAISE(ABORT, 'Outside the repaired candidate allowance'); END"
            )

    @staticmethod
    def split_strict_admission(connection):
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = 'split_strict'"
            ).fetchone()
            is None
        ):
            return None
        return connection.execute(
            "SELECT launch_sha256, prior_attempts, allowance FROM split_strict"
        ).fetchone()

    def admit_split_strict(self, launch, stopped_launch, continuation_proof, projected):
        if (
            not re.fullmatch(r"[a-f0-9]{64}", launch)
            or launch in {stopped_launch, continuation_proof}
            or projected != 180
        ):
            raise ValueError("Invalid strict verifier allowance")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            extension = self.extension_admission(connection)
            if (
                extension is None
                or extension[1:] != (114, 270)
                or launch == extension[0]
                or self.continuation_admission(connection)
                != (continuation_proof, 129, 246)
                or self.split_repair_admission(connection) != (stopped_launch, 178, 180)
                or self.split_strict_admission(connection) is not None
                or connection.execute(
                    "SELECT COUNT(*), COALESCE(SUM(1 - nonbillable), 0), "
                    "SUM(CASE WHEN split_launch = ? THEN 1 ELSE 0 END) FROM dispatches",
                    (stopped_launch,),
                ).fetchone()
                != (200, 200, 22)
            ):
                raise ValueError(
                    "Strict verifier requires the exact stopped repair decision"
                )
            connection.execute(
                "CREATE TABLE split_strict ("
                "singleton INTEGER PRIMARY KEY CHECK(singleton = 1), "
                "launch_sha256 TEXT NOT NULL UNIQUE, "
                "prior_attempts INTEGER NOT NULL CHECK(prior_attempts = 200), "
                "allowance INTEGER NOT NULL CHECK(allowance = 180))"
            )
            connection.execute(
                "INSERT INTO split_strict VALUES (1, ?, 200, 180)", (launch,)
            )
            # Preserve continuation custody. Above its original ceiling,
            # only the new launch may reserve, up to the strict split fence.
            connection.execute("DROP TRIGGER require_continuation_proof")
            connection.execute(
                "CREATE TRIGGER require_continuation_proof BEFORE INSERT ON dispatches "
                "WHEN NEW.continuation_proof IS NOT "
                "(SELECT proof_sha256 FROM decision_continuation WHERE singleton = 1) OR "
                "((SELECT COUNT(*) FROM dispatches) >= "
                "(SELECT prior_attempts + allowance FROM decision_continuation WHERE singleton = 1) "
                "AND NEW.split_launch IS NOT "
                "(SELECT launch_sha256 FROM split_strict WHERE singleton = 1)) "
                "BEGIN SELECT RAISE(ABORT, 'Outside the sealed decision continuation'); END"
            )
            connection.execute("DROP TRIGGER require_split_launch")
            connection.execute(
                "CREATE TRIGGER require_split_launch BEFORE INSERT ON dispatches "
                "WHEN NEW.split_launch IS NOT "
                "(SELECT launch_sha256 FROM split_strict WHERE singleton = 1) OR "
                "(SELECT COUNT(*) FROM dispatches) >= "
                "(SELECT prior_attempts + allowance FROM split_strict WHERE singleton = 1) "
                "BEGIN SELECT RAISE(ABORT, 'Outside the strict verifier allowance'); END"
            )

    @staticmethod
    def split_confidence_admission(connection):
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = 'split_confidence'"
            ).fetchone()
            is None
        ):
            return None
        return connection.execute(
            "SELECT launch_sha256, prior_attempts, allowance FROM split_confidence"
        ).fetchone()

    def admit_split_confidence(
        self, launch, stopped_launch, continuation_proof, projected
    ):
        if (
            not re.fullmatch(r"[a-f0-9]{64}", launch)
            or launch in {stopped_launch, continuation_proof}
            or projected != 180
        ):
            raise ValueError("Invalid confidence-scale allowance")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            extension = self.extension_admission(connection)
            if (
                extension is None
                or extension[1:] != (114, 270)
                or launch == extension[0]
                or self.continuation_admission(connection)
                != (continuation_proof, 129, 246)
                or self.split_strict_admission(connection) != (stopped_launch, 200, 180)
                or self.split_confidence_admission(connection) is not None
                or connection.execute(
                    "SELECT COUNT(*), COALESCE(SUM(1 - nonbillable), 0), "
                    "SUM(CASE WHEN split_launch = ? THEN 1 ELSE 0 END) FROM dispatches",
                    (stopped_launch,),
                ).fetchone()
                != (226, 226, 26)
            ):
                raise ValueError(
                    "Confidence-scale run requires the exact stopped strict decision"
                )
            connection.execute(
                "CREATE TABLE split_confidence ("
                "singleton INTEGER PRIMARY KEY CHECK(singleton = 1), "
                "launch_sha256 TEXT NOT NULL UNIQUE, "
                "prior_attempts INTEGER NOT NULL CHECK(prior_attempts = 226), "
                "allowance INTEGER NOT NULL CHECK(allowance = 180))"
            )
            connection.execute(
                "INSERT INTO split_confidence VALUES (1, ?, 226, 180)", (launch,)
            )
            # The split fence enforces the cumulative cap. The older fences still
            # require their original custody bindings on every dispatch.
            for trigger, custody, table, column in (
                (
                    "require_extension_launch",
                    "extension_launch",
                    "decision_extension",
                    "launch_sha256",
                ),
                (
                    "require_continuation_proof",
                    "continuation_proof",
                    "decision_continuation",
                    "proof_sha256",
                ),
            ):
                connection.execute(f"DROP TRIGGER {trigger}")
                connection.execute(
                    f"CREATE TRIGGER {trigger} BEFORE INSERT ON dispatches "
                    f"WHEN NEW.{custody} IS NOT (SELECT {column} FROM {table} WHERE singleton = 1) "
                    "BEGIN SELECT RAISE(ABORT, 'Missing original budget custody'); END"
                )
            connection.execute("DROP TRIGGER require_split_launch")
            connection.execute(
                "CREATE TRIGGER require_split_launch BEFORE INSERT ON dispatches "
                "WHEN NEW.split_launch IS NOT "
                "(SELECT launch_sha256 FROM split_confidence WHERE singleton = 1) OR "
                "(SELECT COUNT(*) FROM dispatches) >= "
                "(SELECT prior_attempts + allowance FROM split_confidence WHERE singleton = 1) "
                "BEGIN SELECT RAISE(ABORT, 'Outside the confidence-scale allowance'); END"
            )

    @staticmethod
    def split_plan_reuse_admission(connection):
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = 'split_plan_reuse'"
            ).fetchone()
            is None
        ):
            return None
        return connection.execute(
            "SELECT launch_sha256, prior_attempts, allowance FROM split_plan_reuse"
        ).fetchone()

    def admit_split_plan_reuse(
        self, launch, stopped_launch, continuation_proof, projected
    ):
        if (
            not re.fullmatch(r"[a-f0-9]{64}", launch)
            or launch in {stopped_launch, continuation_proof}
            or projected != 180
        ):
            raise ValueError("Invalid retained-plan allowance")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            extension = self.extension_admission(connection)
            if (
                extension is None
                or extension[1:] != (114, 270)
                or launch == extension[0]
                or self.continuation_admission(connection)
                != (continuation_proof, 129, 246)
                or self.split_confidence_admission(connection)
                != (stopped_launch, 226, 180)
                or self.split_plan_reuse_admission(connection) is not None
                or connection.execute(
                    "SELECT COUNT(*), COALESCE(SUM(1 - nonbillable), 0), "
                    "SUM(CASE WHEN split_launch = ? THEN 1 ELSE 0 END) FROM dispatches",
                    (stopped_launch,),
                ).fetchone()
                != (244, 244, 18)
            ):
                raise ValueError(
                    "Retained-plan run requires the exact stopped confidence-scale decision"
                )
            connection.execute(
                "CREATE TABLE split_plan_reuse ("
                "singleton INTEGER PRIMARY KEY CHECK(singleton = 1), "
                "launch_sha256 TEXT NOT NULL UNIQUE, "
                "prior_attempts INTEGER NOT NULL CHECK(prior_attempts = 244), "
                "allowance INTEGER NOT NULL CHECK(allowance = 180))"
            )
            connection.execute(
                "INSERT INTO split_plan_reuse VALUES (1, ?, 244, 180)", (launch,)
            )
            # Original extension and continuation bindings remain enforced.
            connection.execute("DROP TRIGGER require_split_launch")
            connection.execute(
                "CREATE TRIGGER require_split_launch BEFORE INSERT ON dispatches "
                "WHEN NEW.split_launch IS NOT "
                "(SELECT launch_sha256 FROM split_plan_reuse WHERE singleton = 1) OR "
                "(SELECT COUNT(*) FROM dispatches) >= "
                "(SELECT prior_attempts + allowance FROM split_plan_reuse WHERE singleton = 1) "
                "BEGIN SELECT RAISE(ABORT, 'Outside the retained-plan allowance'); END"
            )

    def resume_split_plan(self, launch, archive, remaining):
        if not all(re.fullmatch(r"[a-f0-9]{64}", value) for value in (launch, archive)):
            raise ValueError("Invalid retained-prefix binding")
        if remaining != 176:
            raise ValueError("The continuation cannot change the remaining allowance")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if (
                self.split_plan_reuse_admission(connection) != (launch, 244, 180)
                or connection.execute(
                    "SELECT COUNT(*), COALESCE(SUM(1 - nonbillable), 0), "
                    "SUM(CASE WHEN split_launch = ? THEN 1 ELSE 0 END) FROM dispatches",
                    (launch,),
                ).fetchone()
                != (248, 248, 4)
                or connection.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name = 'split_plan_resume'"
                ).fetchone()
                is not None
            ):
                raise ValueError(
                    "Retained-plan continuation requires the exact settled prefix"
                )
            connection.execute(
                "CREATE TABLE split_plan_resume ("
                "singleton INTEGER PRIMARY KEY CHECK(singleton = 1), "
                "launch_sha256 TEXT NOT NULL UNIQUE, archive_sha256 TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO split_plan_resume VALUES (1, ?, ?)", (launch, archive)
            )

    @staticmethod
    def split_post796_admission(connection):
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = 'split_post796'"
            ).fetchone()
            is None
        ):
            return None
        return connection.execute(
            "SELECT launch_sha256, prior_attempts, allowance FROM split_post796"
        ).fetchone()

    def admit_split_post796(
        self, launch, stopped_launch, continuation_proof, projected
    ):
        if (
            not re.fullmatch(r"[a-f0-9]{64}", launch)
            or launch in {stopped_launch, continuation_proof}
            or projected != 180
        ):
            raise ValueError("Invalid proposed fresh-decision allowance")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            extension = self.extension_admission(connection)
            if (
                extension is None
                or extension[1:] != (114, 270)
                or launch == extension[0]
                or self.continuation_admission(connection)
                != (continuation_proof, 129, 246)
                or self.split_plan_reuse_admission(connection)
                != (stopped_launch, 244, 180)
                or self.split_post796_admission(connection) is not None
                or connection.execute(
                    "SELECT launch_sha256 FROM split_plan_resume WHERE singleton = 1"
                ).fetchone()
                != (stopped_launch,)
                or connection.execute(
                    "SELECT COUNT(*), COALESCE(SUM(1 - nonbillable), 0), "
                    "SUM(CASE WHEN split_launch = ? THEN 1 ELSE 0 END) FROM dispatches",
                    (stopped_launch,),
                ).fetchone()
                != (260, 260, 16)
            ):
                raise ValueError(
                    "Fresh decision requires the exact settled previous run"
                )
            connection.execute(
                "CREATE TABLE split_post796 ("
                "singleton INTEGER PRIMARY KEY CHECK(singleton = 1), "
                "launch_sha256 TEXT NOT NULL UNIQUE, "
                "prior_attempts INTEGER NOT NULL CHECK(prior_attempts = 260), "
                "allowance INTEGER NOT NULL CHECK(allowance = 180))"
            )
            connection.execute(
                "INSERT INTO split_post796 VALUES (1, ?, 260, 180)", (launch,)
            )
            connection.execute("DROP TRIGGER require_split_launch")
            connection.execute(
                "CREATE TRIGGER require_split_launch BEFORE INSERT ON dispatches "
                "WHEN NEW.split_launch IS NOT "
                "(SELECT launch_sha256 FROM split_post796 WHERE singleton = 1) OR "
                "(SELECT COUNT(*) FROM dispatches) >= "
                "(SELECT prior_attempts + allowance FROM split_post796 WHERE singleton = 1) "
                "BEGIN SELECT RAISE(ABORT, 'Outside the fresh-decision allowance'); END"
            )

    @staticmethod
    def split_post800_admission(connection):
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = 'split_post800'"
            ).fetchone()
            is None
        ):
            return None
        return connection.execute(
            "SELECT launch_sha256, prior_attempts, allowance FROM split_post800 WHERE singleton = 1"
        ).fetchone()

    def admit_split_post800(self, launch, previous, continuation_proof, projected):
        if (
            not all(
                re.fullmatch(r"[a-f0-9]{64}", v)
                for v in (launch, previous, continuation_proof)
            )
            or len({launch, previous, continuation_proof}) != 3
            or type(projected) is not int
            or projected != 180
        ):
            raise ValueError("Invalid fresh decision allowance")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if (
                self.split_post796_admission(connection) != (previous, 260, 180)
                or self.continuation_admission(connection)
                != (continuation_proof, 129, 246)
                or self.split_post800_admission(connection) is not None
                or connection.execute(
                    "SELECT COUNT(*), COALESCE(SUM(1-nonbillable),0), SUM(CASE WHEN split_launch=? THEN 1 ELSE 0 END) FROM dispatches",
                    (previous,),
                ).fetchone()
                != (315, 315, 55)
            ):
                raise ValueError(
                    "The previous decision or its settled ledger does not match"
                )
            connection.execute(
                "CREATE TABLE split_post800 (singleton INTEGER PRIMARY KEY CHECK(singleton=1), launch_sha256 TEXT NOT NULL UNIQUE, prior_attempts INTEGER NOT NULL CHECK(prior_attempts=315), allowance INTEGER NOT NULL CHECK(allowance=180))"
            )
            connection.execute(
                "INSERT INTO split_post800 VALUES (1, ?, 315, 180)", (launch,)
            )
            connection.execute("DROP TRIGGER require_split_launch")
            connection.execute(
                "CREATE TRIGGER require_split_launch BEFORE INSERT ON dispatches WHEN NEW.split_launch IS NOT (SELECT launch_sha256 FROM split_post800 WHERE singleton=1) OR (SELECT COUNT(*) FROM dispatches) >= (SELECT prior_attempts + allowance FROM split_post800 WHERE singleton=1) BEGIN SELECT RAISE(ABORT, 'Outside the authorized decision allowance'); END"
            )

    @staticmethod
    def split_route46_admission(connection):
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='split_route46'"
            ).fetchone()
            is None
        ):
            return None
        return connection.execute(
            "SELECT launch_sha256, prior_attempts, allowance FROM split_route46 WHERE singleton=1"
        ).fetchone()

    @staticmethod
    def fresh46_admission(connection):
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='fresh46_decision'"
            ).fetchone()
            is None
        ):
            return None
        return connection.execute(
            "SELECT launch_sha256, prior_attempts, allowance FROM fresh46_decision WHERE singleton=1"
        ).fetchone()

    def admit_fresh46(self, launch, previous, projected):
        archive = "530d79adcb403e05ef67eb004b4dd36a27702768ee5ae611cc42965cc2d4e091"
        if (
            not all(
                isinstance(x, str) and re.fullmatch(r"[a-f0-9]{64}", x)
                for x in (launch, previous)
            )
            or launch == previous
            or type(projected) is not int
            or projected != 148
        ):
            raise ValueError("Invalid fresh decision allowance")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            resume = connection.execute(
                "SELECT launch_sha256,archive_sha256,prior_attempts,remaining FROM route46_resume WHERE singleton=1"
            ).fetchone()
            if (
                self.split_route46_admission(connection) != (previous, 337, 156)
                or resume != (previous, archive, 341, 152)
                or self.fresh46_admission(connection) is not None
                or connection.execute(
                    "SELECT COUNT(*),COALESCE(SUM(1-nonbillable),0),SUM(CASE WHEN split_launch=? THEN 1 ELSE 0 END) FROM dispatches",
                    (previous,),
                ).fetchone()
                != (345, 345, 8)
            ):
                raise ValueError("The stopped decision ledger does not match")
            connection.execute(
                "CREATE TABLE fresh46_decision (singleton INTEGER PRIMARY KEY CHECK(singleton=1), launch_sha256 TEXT NOT NULL UNIQUE, prior_attempts INTEGER NOT NULL CHECK(prior_attempts=345), allowance INTEGER NOT NULL CHECK(allowance=148))"
            )
            connection.execute(
                "INSERT INTO fresh46_decision VALUES (1,?,345,148)", (launch,)
            )
            connection.execute("DROP TRIGGER require_split_launch")
            connection.execute(
                "CREATE TRIGGER require_split_launch BEFORE INSERT ON dispatches WHEN NEW.split_launch IS NOT (SELECT launch_sha256 FROM fresh46_decision WHERE singleton=1) OR (SELECT COUNT(*) FROM dispatches) >= (SELECT prior_attempts + allowance FROM fresh46_decision WHERE singleton=1) BEGIN SELECT RAISE(ABORT, 'Outside the fresh decision allowance'); END"
            )

    @staticmethod
    def independent46_admission(connection):
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='independent46_decision'"
            ).fetchone()
            is None
        ):
            return None
        return connection.execute(
            "SELECT launch_sha256, prior_attempts, allowance FROM independent46_decision WHERE singleton=1"
        ).fetchone()

    def admit_independent46(self, launch, previous, projected):
        if (
            not all(
                isinstance(x, str) and re.fullmatch(r"[a-f0-9]{64}", x)
                for x in (launch, previous)
            )
            or launch == previous
            or type(projected) is not int
            or projected != 148
        ):
            raise ValueError("Invalid independent decision allowance")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if (
                self.fresh46_admission(connection) != (previous, 345, 148)
                or self.independent46_admission(connection) is not None
                or connection.execute(
                    "SELECT COUNT(*),COALESCE(SUM(1-nonbillable),0),SUM(CASE WHEN split_launch=? THEN 1 ELSE 0 END) FROM dispatches",
                    (previous,),
                ).fetchone()
                != (345, 345, 0)
            ):
                raise ValueError("The stopped fresh decision ledger does not match")
            connection.execute(
                "CREATE TABLE independent46_decision (singleton INTEGER PRIMARY KEY CHECK(singleton=1), launch_sha256 TEXT NOT NULL UNIQUE, prior_attempts INTEGER NOT NULL CHECK(prior_attempts=345), allowance INTEGER NOT NULL CHECK(allowance=148))"
            )
            connection.execute(
                "INSERT INTO independent46_decision VALUES (1,?,345,148)", (launch,)
            )
            connection.execute("DROP TRIGGER require_split_launch")
            connection.execute(
                "CREATE TRIGGER require_split_launch BEFORE INSERT ON dispatches WHEN NEW.split_launch IS NOT (SELECT launch_sha256 FROM independent46_decision WHERE singleton=1) OR (SELECT COUNT(*) FROM dispatches) >= (SELECT prior_attempts + allowance FROM independent46_decision WHERE singleton=1) BEGIN SELECT RAISE(ABORT, 'Outside the independent decision allowance'); END"
            )

    @staticmethod
    def successor46_admission(connection):
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='successor46_decision'"
            ).fetchone()
            is None
        ):
            return None
        return connection.execute(
            "SELECT launch_sha256, prior_attempts, allowance FROM successor46_decision WHERE singleton=1"
        ).fetchone()

    def admit_successor46(self, launch, previous, projected):
        if (
            not all(
                isinstance(x, str) and re.fullmatch(r"[a-f0-9]{64}", x)
                for x in (launch, previous)
            )
            or launch == previous
            or type(projected) is not int
            or projected != 148
        ):
            raise ValueError("Invalid successor decision allowance")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if (
                self.independent46_admission(connection) != (previous, 345, 148)
                or self.successor46_admission(connection) is not None
                or connection.execute(
                    "SELECT COUNT(*),COALESCE(SUM(1-nonbillable),0),SUM(CASE WHEN split_launch=? THEN 1 ELSE 0 END) FROM dispatches",
                    (previous,),
                ).fetchone()
                != (345, 345, 0)
            ):
                raise ValueError(
                    "The stopped independent decision ledger does not match"
                )
            connection.execute(
                "CREATE TABLE successor46_decision (singleton INTEGER PRIMARY KEY CHECK(singleton=1), launch_sha256 TEXT NOT NULL UNIQUE, prior_attempts INTEGER NOT NULL CHECK(prior_attempts=345), allowance INTEGER NOT NULL CHECK(allowance=148))"
            )
            connection.execute(
                "INSERT INTO successor46_decision VALUES (1,?,345,148)", (launch,)
            )
            connection.execute("DROP TRIGGER require_split_launch")
            connection.execute(
                "CREATE TRIGGER require_split_launch BEFORE INSERT ON dispatches WHEN NEW.split_launch IS NOT (SELECT launch_sha256 FROM successor46_decision WHERE singleton=1) OR (SELECT COUNT(*) FROM dispatches) >= (SELECT prior_attempts + allowance FROM successor46_decision WHERE singleton=1) BEGIN SELECT RAISE(ABORT, 'Outside the successor decision allowance'); END"
            )

    def resume_successor46(self, launch, prefix_digest, projected):
        if (
            not all(
                isinstance(x, str) and re.fullmatch(r"[a-f0-9]{64}", x)
                for x in (launch, prefix_digest)
            )
            or projected != 148
        ):
            raise ValueError("Invalid continuation binding")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if self.successor46_admission(connection) != (
                launch,
                345,
                148,
            ) or connection.execute("SELECT COUNT(*) FROM dispatches").fetchone() != (
                345,
            ):
                raise ValueError(
                    "The successor allowance has already been used or changed"
                )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS successor46_resume "
                "(singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
                "launch_sha256 TEXT NOT NULL, prefix_sha256 TEXT NOT NULL)"
            )
            if (
                connection.execute("SELECT 1 FROM successor46_resume").fetchone()
                is not None
            ):
                raise ValueError("Continuation already admitted")
            connection.execute(
                "INSERT INTO successor46_resume VALUES (1,?,?)", (launch, prefix_digest)
            )

    @staticmethod
    def separate_preparation_admission(connection):
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='separate_preparation_decision'"
            ).fetchone()
            is None
        ):
            return None
        return connection.execute(
            "SELECT launch_sha256, prior_attempts, allowance "
            "FROM separate_preparation_decision WHERE singleton=1"
        ).fetchone()

    def admit_separate_preparation(self, launch, previous, projected):
        if (
            not all(
                isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)
                for value in (launch, previous)
            )
            or launch == previous
            or type(projected) is not int
            or projected != 92
        ):
            raise ValueError("Invalid separate-preparation allowance")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            counters = connection.execute(
                "SELECT COUNT(*), SUM(1-nonbillable), "
                "SUM(CASE WHEN split_launch=? THEN 1 ELSE 0 END) FROM dispatches",
                (previous,),
            ).fetchone()
            if (
                self.successor46_admission(connection) != (previous, 345, 148)
                or self.separate_preparation_admission(connection) is not None
                or counters != (399, 399, 54)
            ):
                raise ValueError("The stopped decision ledger does not match")
            continuation = connection.execute(
                "SELECT launch_sha256 FROM successor46_resume WHERE singleton=1"
            ).fetchone()
            if continuation != (previous,):
                raise ValueError("Missing settled continuation binding")
            connection.execute(
                "CREATE TABLE separate_preparation_decision ("
                "singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
                "launch_sha256 TEXT NOT NULL UNIQUE, "
                "prior_attempts INTEGER NOT NULL CHECK(prior_attempts=399), "
                "allowance INTEGER NOT NULL CHECK(allowance=92))"
            )
            connection.execute(
                "INSERT INTO separate_preparation_decision VALUES (1,?,399,92)",
                (launch,),
            )
            connection.execute("DROP TRIGGER require_split_launch")
            connection.execute(
                "CREATE TRIGGER require_split_launch BEFORE INSERT ON dispatches "
                "WHEN NEW.split_launch IS NOT "
                "(SELECT launch_sha256 FROM separate_preparation_decision WHERE singleton=1) "
                "OR (SELECT COUNT(*) FROM dispatches) >= "
                "(SELECT prior_attempts + allowance FROM separate_preparation_decision WHERE singleton=1) "
                "BEGIN SELECT RAISE(ABORT, 'Outside the separate-preparation allowance'); END"
            )

    @staticmethod
    def bounded_split_admission(connection):
        if not connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='bounded_split_decision'"
        ).fetchone():
            return None
        return connection.execute(
            "SELECT launch_sha256, prior_attempts, allowance "
            "FROM bounded_split_decision WHERE singleton=1"
        ).fetchone()

    def admit_bounded_split(self, launch, previous, projected):
        if (
            not all(
                isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)
                for value in (launch, previous)
            )
            or launch == previous
            or type(projected) is not int
            or projected != 48
        ):
            raise ValueError("Invalid bounded split allowance")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            counters = connection.execute(
                "SELECT COUNT(*), SUM(1-nonbillable), "
                "SUM(CASE WHEN split_launch=? THEN 1 ELSE 0 END) FROM dispatches",
                (previous,),
            ).fetchone()
            if (
                self.separate_preparation_admission(connection) != (previous, 399, 92)
                or self.bounded_split_admission(connection) is not None
                or counters != (438, 438, 39)
            ):
                raise ValueError(
                    "The stopped separate-preparation ledger does not match"
                )
            prior_resume = connection.execute(
                "SELECT launch_sha256 FROM separate_preparation_resume WHERE singleton=1"
            ).fetchone()
            if prior_resume != (previous,):
                raise ValueError("Missing settled separate-preparation continuation")
            connection.execute(
                "CREATE TABLE bounded_split_decision ("
                "singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
                "launch_sha256 TEXT NOT NULL UNIQUE, "
                "prior_attempts INTEGER NOT NULL CHECK(prior_attempts=438), "
                "allowance INTEGER NOT NULL CHECK(allowance=48))"
            )
            connection.execute(
                "INSERT INTO bounded_split_decision VALUES (1,?,438,48)",
                (launch,),
            )
            connection.execute("DROP TRIGGER require_split_launch")
            connection.execute(
                "CREATE TRIGGER require_split_launch BEFORE INSERT ON dispatches "
                "WHEN NEW.split_launch IS NOT "
                "(SELECT launch_sha256 FROM bounded_split_decision WHERE singleton=1) "
                "OR (SELECT COUNT(*) FROM dispatches) >= "
                "(SELECT prior_attempts + allowance FROM bounded_split_decision WHERE singleton=1) "
                "BEGIN SELECT RAISE(ABORT, 'Outside the bounded split allowance'); END"
            )

    @staticmethod
    def followup_split_admission(connection):
        if not connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='followup_split_decision'"
        ).fetchone():
            return None
        return connection.execute(
            "SELECT launch_sha256, prior_attempts, allowance "
            "FROM followup_split_decision WHERE singleton=1"
        ).fetchone()

    def admit_followup_split(self, launch, previous, projected):
        if (
            not all(
                isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)
                for value in (launch, previous)
            )
            or launch == previous
            or type(projected) is not int
            or projected != 8
        ):
            raise ValueError("Invalid follow-up split allowance")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            counters = connection.execute(
                "SELECT COUNT(*), SUM(1-nonbillable), "
                "SUM(CASE WHEN split_launch=? THEN 1 ELSE 0 END) FROM dispatches",
                (previous,),
            ).fetchone()
            if (
                self.bounded_split_admission(connection) != (previous, 438, 48)
                or self.followup_split_admission(connection) is not None
                or counters != (481, 481, 43)
            ):
                raise ValueError("The stopped bounded split ledger does not match")
            connection.execute(
                "CREATE TABLE followup_split_decision ("
                "singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
                "launch_sha256 TEXT NOT NULL UNIQUE, "
                "prior_attempts INTEGER NOT NULL CHECK(prior_attempts=481), "
                "allowance INTEGER NOT NULL CHECK(allowance=8))"
            )
            connection.execute(
                "INSERT INTO followup_split_decision VALUES (1,?,481,8)",
                (launch,),
            )
            connection.execute("DROP TRIGGER require_split_launch")
            connection.execute(
                "CREATE TRIGGER require_split_launch BEFORE INSERT ON dispatches "
                "WHEN NEW.split_launch IS NOT "
                "(SELECT launch_sha256 FROM followup_split_decision WHERE singleton=1) "
                "OR (SELECT COUNT(*) FROM dispatches) >= "
                "(SELECT prior_attempts + allowance FROM followup_split_decision WHERE singleton=1) "
                "BEGIN SELECT RAISE(ABORT, 'Outside the follow-up split allowance'); END"
            )

    def resume_separate_preparation(self, launch, archive, projected):
        if (
            not all(
                isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)
                for value in (launch, archive)
            )
            or type(projected) is not int
            or projected != 92
        ):
            raise ValueError("Invalid separate-preparation continuation binding")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if (
                self.separate_preparation_admission(connection) != (launch, 399, 92)
                or connection.execute(
                    "SELECT COUNT(*), SUM(1-nonbillable) FROM dispatches"
                ).fetchone()
                != (399, 399)
                or connection.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name='separate_preparation_resume'"
                ).fetchone()
                is not None
            ):
                raise ValueError(
                    "Separate preparation is not eligible for a continuation"
                )
            connection.execute(
                "CREATE TABLE separate_preparation_resume ("
                "singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
                "launch_sha256 TEXT NOT NULL, archive_sha256 TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO separate_preparation_resume VALUES (1,?,?)",
                (launch, archive),
            )

    def admit_route46_resume(self, launch, archive, projected):
        expected = "530d79adcb403e05ef67eb004b4dd36a27702768ee5ae611cc42965cc2d4e091"
        if (
            not isinstance(launch, str)
            or not re.fullmatch(r"[a-f0-9]{64}", launch)
            or archive != expected
            or type(projected) is not int
            or projected != 152
        ):
            raise ValueError("Invalid retained decision continuation")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if (
                self.split_route46_admission(connection) != (launch, 337, 156)
                or connection.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name='route46_resume'"
                ).fetchone()
                is not None
                or connection.execute(
                    "SELECT COUNT(*), COALESCE(SUM(1-nonbillable),0), SUM(CASE WHEN split_launch=? THEN 1 ELSE 0 END) FROM dispatches",
                    (launch,),
                ).fetchone()
                != (341, 341, 4)
            ):
                raise ValueError("The retained decision ledger does not match")
            connection.execute(
                "CREATE TABLE route46_resume (singleton INTEGER PRIMARY KEY CHECK(singleton=1), launch_sha256 TEXT NOT NULL, archive_sha256 TEXT NOT NULL, prior_attempts INTEGER NOT NULL CHECK(prior_attempts=341), remaining INTEGER NOT NULL CHECK(remaining=152))"
            )
            connection.execute(
                "INSERT INTO route46_resume VALUES (1,?,?,341,152)", (launch, archive)
            )

    def admit_split_route46(self, launch, previous, projected):
        if (
            not all(
                isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)
                for value in (launch, previous)
            )
            or launch == previous
            or type(projected) is not int
            or projected != 156
        ):
            raise ValueError("Invalid fresh-decision allowance")
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if (
                self.split_post800_admission(connection) != (previous, 315, 180)
                or self.split_route46_admission(connection) is not None
                or connection.execute(
                    "SELECT COUNT(*), COALESCE(SUM(1-nonbillable),0), SUM(CASE WHEN split_launch=? THEN 1 ELSE 0 END) FROM dispatches",
                    (previous,),
                ).fetchone()
                != (337, 337, 22)
            ):
                raise ValueError(
                    "The prior decision or its settled ledger does not match"
                )
            connection.execute(
                "CREATE TABLE split_route46 (singleton INTEGER PRIMARY KEY CHECK(singleton=1), launch_sha256 TEXT NOT NULL UNIQUE, prior_attempts INTEGER NOT NULL CHECK(prior_attempts=337), allowance INTEGER NOT NULL CHECK(allowance=156))"
            )
            connection.execute(
                "INSERT INTO split_route46 VALUES (1, ?, 337, 156)", (launch,)
            )
            connection.execute("DROP TRIGGER require_split_launch")
            connection.execute(
                "CREATE TRIGGER require_split_launch BEFORE INSERT ON dispatches WHEN NEW.split_launch IS NOT (SELECT launch_sha256 FROM split_route46 WHERE singleton=1) OR (SELECT COUNT(*) FROM dispatches) >= (SELECT prior_attempts + allowance FROM split_route46 WHERE singleton=1) BEGIN SELECT RAISE(ABORT, 'Outside the authorized fresh decision allowance'); END"
            )

    def reserve(self, identity, *, decision_retry=None):
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            extension = self.extension_admission(connection)
            if extension is not None:
                digest, prior_attempts, allowance = extension
                attempted = connection.execute(
                    "SELECT count(*) FROM dispatches"
                ).fetchone()[0]
                continuation = self.continuation_admission(connection)
                authorized_split = (
                    self.followup_split_admission(connection)
                    or self.bounded_split_admission(connection)
                    or self.separate_preparation_admission(connection)
                    or self.successor46_admission(connection)
                    or self.independent46_admission(connection)
                    or self.fresh46_admission(connection)
                    or self.split_route46_admission(connection)
                    or self.split_post800_admission(connection)
                    or self.split_post796_admission(connection)
                    or self.split_plan_reuse_admission(connection)
                    or self.split_confidence_admission(connection)
                )
                if authorized_split is None and attempted - prior_attempts >= allowance:
                    return False
                if continuation is not None:
                    proof, previous_attempts, continuation_allowance = continuation
                    split = authorized_split or self.split_strict_admission(connection)
                    if split is None:
                        split = self.split_repair_admission(connection)
                    if split is None:
                        split = self.split_recovery_admission(connection)
                    if split is None:
                        split = self.split_admission(connection)
                    if split is not None:
                        launch, split_prior, split_allowance = split
                        if (
                            decision_retry != launch
                            or attempted - split_prior >= split_allowance
                        ):
                            return False
                        connection.execute(
                            "INSERT INTO dispatches "
                            "(request_id, extension_launch, continuation_proof, split_launch) "
                            "VALUES (?, ?, ?, ?)",
                            (identity, digest, proof, launch),
                        )
                        return True
                    if (
                        decision_retry != proof
                        or attempted - previous_attempts >= continuation_allowance
                    ):
                        return False
                    connection.execute(
                        "INSERT INTO dispatches (request_id, extension_launch, continuation_proof) "
                        "VALUES (?, ?, ?)",
                        (identity, digest, proof),
                    )
                    return True
                if decision_retry != digest:
                    return False
                connection.execute(
                    "INSERT INTO dispatches (request_id, extension_launch) VALUES (?, ?)",
                    (identity, digest),
                )
                return True
            used = connection.execute(
                "SELECT count(*) FROM dispatches WHERE nonbillable = 0"
            ).fetchone()[0]
            if used >= REQUEST_LIMIT:
                return False
            retry = self.retry_admission(connection)
            if retry is not None:
                digest, prior_attempts, allowance = retry
                attempted = connection.execute(
                    "SELECT count(*) FROM dispatches"
                ).fetchone()[0]
                if decision_retry != digest or attempted - prior_attempts >= allowance:
                    return False
            elif decision_retry is not None:
                return False
            recovery = self.recovery(connection)
            if retry is None and recovery is not None:
                _, settled, allowance, _ = recovery
                decision = connection.execute(
                    "SELECT request_allowance FROM milestone_launches WHERE phase = 'decision'"
                ).fetchone()
                admitted = settled + allowance + (decision[0] if decision else 0)
                attempted = connection.execute(
                    "SELECT count(*) FROM dispatches"
                ).fetchone()[0]
                if attempted >= admitted:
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
