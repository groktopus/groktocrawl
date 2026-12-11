"""Transfer a sealed question-only launch through a scoped Actions secret."""

import argparse
import base64
import hashlib
import io
import json
import os
import re
import stat
import sys
import zipfile
import zlib
from pathlib import Path

MAX_CAPSULE = 48 * 1024
MAX_MEMBER = 512 * 1024
ALLOCATION_PATH = re.compile(r"cases/m13-[a-f0-9]{12}-[0-9]{2}\.json")
COMPONENT_PATH = re.compile(r"component-proposals/m13-[a-f0-9]{12}-[0-9]{2}\.json")
MAX_SOLID_BYTES = 2 * 1024 * 1024
DIGEST = re.compile(r"[a-f0-9]{64}")


def verified_entries(manifest_bytes, expected):
    if not DIGEST.fullmatch(expected):
        raise ValueError("invalid launch digest")
    if hashlib.sha256(manifest_bytes).hexdigest() != expected:
        raise ValueError("capsule does not match the admitted launch")
    manifest = json.loads(manifest_bytes)
    if manifest["schema_version"] != "m13-materialized-shadow-launch/1":
        raise ValueError("unexpected launch schema")
    rows = manifest["trials"]
    if not 1 <= len(rows) <= 200:
        raise ValueError("invalid trial count")
    entries = {}
    for trial in rows:
        name = trial["allocation_path"]
        digest = trial["allocation_sha256"]
        if name in entries or not ALLOCATION_PATH.fullmatch(name) or not DIGEST.fullmatch(digest):
            raise ValueError("invalid trial allocation binding")
        entries[name] = digest
    return entries


def verified_component_entries(manifest_bytes, expected):
    allocations = verified_entries(manifest_bytes, expected)
    manifest = json.loads(manifest_bytes)
    result = {}
    for trial in manifest["trials"]:
        name = trial.get("component_proposal_path")
        digest = trial.get("component_proposal_sha256")
        if name is None and digest is None:
            continue
        expected_name = trial["allocation_path"].replace("cases/", "component-proposals/", 1)
        if (name != expected_name or name in result or not COMPONENT_PATH.fullmatch(name)
                or not isinstance(digest, str) or not DIGEST.fullmatch(digest)):
            raise ValueError("invalid component proposal binding")
        result[name] = digest
    if result and len(result) != len(allocations):
        raise ValueError("component proposal binding is incomplete")
    return result


def checked_body(read, name, digest):
    body = read(name)
    if len(body) > MAX_MEMBER or hashlib.sha256(body).hexdigest() != digest:
        raise ValueError("capsule allocation changed")
    return body


def make_capsule(launch_dir, digest):
    manifest = (launch_dir / "launch.json").read_bytes()
    entries = verified_entries(manifest, digest)
    if verified_component_entries(manifest, digest):
        raise ValueError("component launches require independent capsule transport")
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("launch.json", manifest)
        for name, expected in entries.items():
            body = checked_body(lambda key: (launch_dir / key).read_bytes(), name, expected)
            bundle.writestr(name, body)
    encoded = base64.b64encode(packed.getvalue())
    if len(encoded) > MAX_CAPSULE:
        raise ValueError("capsule exceeds the Actions secret size")
    return encoded


def unpack_capsule(encoded, destination, digest):
    if len(encoded) > MAX_CAPSULE:
        raise ValueError("oversized capsule")
    packed = io.BytesIO(base64.b64decode(encoded, validate=True))
    with zipfile.ZipFile(packed) as bundle:
        members = bundle.infolist()
        names = {item.filename for item in members}
        if (
            len(members) != len(names) or "launch.json" not in names
            or any(item.file_size > MAX_MEMBER or stat.S_ISLNK(item.external_attr >> 16)
                   for item in members)
        ):
            raise ValueError("capsule includes an invalid archive entry")
        manifest = bundle.read("launch.json")
        entries = verified_entries(manifest, digest)
        if verified_component_entries(manifest, digest):
            raise ValueError("component launches require independent capsule transport")
        if names != {"launch.json", *entries}:
            raise ValueError("capsule contains inputs outside the frozen launch")
        cases = {name: checked_body(bundle.read, name, sha) for name, sha in entries.items()}
    destination.mkdir(mode=0o700)
    (destination / "cases").mkdir(mode=0o700)
    for name, body in {"launch.json": manifest, **cases}.items():
        path = destination / name
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
            file.write(body)


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate capsule field")
        result[key] = value
    return result


def make_independent_capsule(launch_dir, digest):
    manifest = (launch_dir / "launch.json").read_bytes()
    entries = verified_entries(manifest, digest)
    components = verified_component_entries(manifest, digest)
    if not components:
        raise ValueError("independent capsule requires component proposals")
    files = {"launch.json": base64.b64encode(manifest).decode("ascii")}
    for name, expected in {**entries, **components}.items():
        body = checked_body(lambda key: (launch_dir / key).read_bytes(), name, expected)
        files[name] = base64.b64encode(body).decode("ascii")
    raw = json.dumps({"schema_version":"m13-independent-capsule/1", "files":files}, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > MAX_SOLID_BYTES:
        raise ValueError("independent capsule exceeds its expanded limit")
    encoded = base64.b64encode(zlib.compress(raw, 9))
    if len(encoded) > MAX_CAPSULE:
        raise ValueError("capsule exceeds the Actions secret size")
    return encoded


def unpack_independent_capsule(encoded, destination, digest):
    if len(encoded) > MAX_CAPSULE:
        raise ValueError("oversized capsule")
    packed = base64.b64decode(encoded, validate=True)
    decoder = zlib.decompressobj()
    raw = decoder.decompress(packed, MAX_SOLID_BYTES + 1)
    if len(raw) > MAX_SOLID_BYTES or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
        raise ValueError("invalid or oversized capsule stream")
    payload = json.loads(raw, object_pairs_hook=_unique_pairs)
    if not isinstance(payload, dict) or set(payload) != {"schema_version", "files"} or payload["schema_version"] != "m13-independent-capsule/1" or not isinstance(payload["files"], dict):
        raise ValueError("invalid independent capsule")
    files = payload["files"]
    if not isinstance(files.get("launch.json"), str):
        raise ValueError("missing capsule manifest")
    manifest = base64.b64decode(files["launch.json"], validate=True)
    if len(manifest) > MAX_MEMBER:
        raise ValueError("capsule manifest exceeds its limit")
    entries = verified_entries(manifest, digest)
    components = verified_component_entries(manifest, digest)
    if not components or set(files) != {"launch.json", *entries, *components}:
        raise ValueError("capsule contains inputs outside the frozen launch")
    decoded = {}
    for name, expected in {**entries, **components}.items():
        value = files[name]
        if not isinstance(value, str):
            raise ValueError("invalid capsule member")
        body = base64.b64decode(value, validate=True)
        if len(body) > MAX_MEMBER or hashlib.sha256(body).hexdigest() != expected:
            raise ValueError("capsule input changed")
        decoded[name] = body
    destination.mkdir(mode=0o700)
    (destination / "cases").mkdir(mode=0o700)
    (destination / "component-proposals").mkdir(mode=0o700)
    for name, body in {"launch.json":manifest, **decoded}.items():
        fd = os.open(destination / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as file:
            file.write(body)



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("pack", "unpack"))
    parser.add_argument("--launch-dir", type=Path, required=True)
    parser.add_argument("--launch-sha256", required=True)
    args = parser.parse_args()
    if args.mode == "pack":
        sys.stdout.buffer.write(make_capsule(args.launch_dir, args.launch_sha256))
    else:
        encoded = sys.stdin.buffer.read(MAX_CAPSULE + 1)
        unpack_capsule(encoded, args.launch_dir, args.launch_sha256)


if __name__ == "__main__":
    main()
