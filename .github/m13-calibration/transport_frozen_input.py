"""Seal the label-free acquisition package for credential-free fixture startup."""

import argparse
from contextlib import closing
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import tarfile
from tempfile import TemporaryDirectory

from frozen_acquisition_http import verify_package

MAX_FILE_BYTES = 4 * 1024 * 1024
SOURCE_PATH = re.compile(r"snapshots/[0-9]{2}\.text")
INPUT_METADATA = {"frozen-questions.json", "source-snapshot-inventory.private.json"}


def create(directory, expected):
    verify_package(directory, expected)
    archive = io.BytesIO()
    with gzip.GzipFile(fileobj=archive, mode="wb", filename="", mtime=0) as compressed:
        with tarfile.open(
            fileobj=compressed, mode="w|", format=tarfile.USTAR_FORMAT
        ) as bundle:
            for path in sorted(directory.rglob("*")):
                if not path.is_file():
                    continue
                payload = path.read_bytes()
                info = tarfile.TarInfo(str(path.relative_to(directory)))
                info.mode = 0o600
                info.size = len(payload)
                bundle.addfile(info, io.BytesIO(payload))
    return archive.getvalue()


def restore(payload, expected, expected_tree, target):
    if hashlib.sha256(payload).hexdigest() != expected:
        raise ValueError("Frozen acquisition archive digest mismatch")
    root = target.resolve()
    seen = set()
    remaining = MAX_FILE_BYTES
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as bundle:
        for member in bundle:
            key = member.name
            if (
                not member.isfile()
                or key in seen
                or len(seen) >= 101
                or (key not in INPUT_METADATA and not SOURCE_PATH.fullmatch(key))
                or not 0 < member.size <= remaining
            ):
                raise ValueError("Unexpected member in frozen acquisition archive")
            remaining -= member.size
            seen.add(key)
            path = root / key
            path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            with (
                closing(bundle.extractfile(member)) as source,
                path.open("xb") as output,
            ):
                output.write(source.read())
            path.chmod(0o600)
    verify_package(root, expected_tree)
    return len(seen)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--input-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    payload = create(args.source, args.input_sha256)
    assert create(args.source, args.input_sha256) == payload
    digest = hashlib.sha256(payload).hexdigest()
    with TemporaryDirectory(prefix="m13-source-pack-") as root:
        directory = Path(root)
        count = restore(payload, digest, args.input_sha256, directory)
    with args.output.open("xb") as target:
        target.write(payload)
    args.output.chmod(0o600)
    print(
        json.dumps(
            {
                "archive_bytes": len(payload),
                "archive_sha256": digest,
                "input_tree_sha256": args.input_sha256,
                "members_verified": count,
                "byte_identical_repack": True,
                "verified_round_trip": True,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
