"""Verify frozen acquisition in an isolated runner without provider inputs."""

import argparse
import asyncio
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from frozen_acquisition_fixture import make_fixture, snapshot_arm
from offline_corpus_calibration import build_index, refuse_network
from transport_frozen_input import restore


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive-sha256", required=True)
    parser.add_argument("--input-sha256", required=True)
    parser.add_argument("--expected-first-pass", required=True)
    args = parser.parse_args()
    sys.addaudithook(refuse_network)
    payload = sys.stdin.buffer.read(150001)
    if len(payload) > 150000:
        raise ValueError("Unexpected archive size")
    with (
        TemporaryDirectory(prefix="m13-sealed-input-") as scratch,
        closing(sqlite3.connect(":memory:")) as db,
    ):
        root = Path(scratch).resolve(strict=True)
        count = restore(payload, args.archive_sha256, args.input_sha256, root)
        corpus = json.loads((root / "frozen-questions.json").read_bytes())["cases"]
        if any(set(row) != {"case_id", "question"} for row in corpus):
            raise ValueError("Fixture input admits question-only cases")
        sources = dict(build_index(db, root))
        db.execute("PRAGMA query_only = ON")
        first = asyncio.run(
            snapshot_arm(make_fixture(db), corpus, sources, "http://control.invalid")
        )
        second = asyncio.run(
            snapshot_arm(make_fixture(db), corpus, sources, "http://treatment.invalid")
        )
        if first != second:
            raise RuntimeError("Paired acquisition diverged")
        digest = hashlib.sha256(
            json.dumps(first, separators=(",", ":")).encode()
        ).hexdigest()
        if digest != args.expected_first_pass:
            raise RuntimeError("Unexpected first-pass acquisition")
        print(
            json.dumps(
                {
                    "provider_calls": 0,
                    "packet_members": count,
                    "source_snapshots": len(sources),
                    "question_only_pairs": len(first),
                    "acquisitions_per_arm": sum(len(row[1]) for row in first),
                    "first_pass_sha256": digest,
                },
                sort_keys=True,
            )
        )


if __name__ == "__main__":
    main()
