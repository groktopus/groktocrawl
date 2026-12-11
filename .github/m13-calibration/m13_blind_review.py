#!/usr/bin/env python3
"""Prepare arm-masked reports from already-sealed private benchmark receipts."""

import argparse
import hashlib
import json
import os
import re
import secrets
import stat
from pathlib import Path

MAX_FILE = 40 * 1024 * 1024


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def text_hash(text):
    return sha(text.encode())


def private_directory(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise PermissionError("expected an owner-private directory")


def read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise PermissionError("expected an owner-private receipt file")
        data = handle.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise ValueError("receipt exceeds size allowance")
    return json.loads(data), sha(data)


def write(path, body):
    payload = (json.dumps(body, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode()
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    return sha(payload)


def optional(path):
    try:
        return read(path)
    except FileNotFoundError:
        return None, None


def raw_shadow(root, allocation, mode):
    identity = text_hash(allocation["scope_id"]) + text_hash(allocation["research_id"])
    bundle, checksum = optional(root / (text_hash(identity + mode) + ".json"))
    if bundle is not None:
        job = bundle["job"]
        if (
            any(job[key] != allocation[key] for key in ("scope_id", "research_id", "policy_version", "objective"))
            or job["arm"] != mode or bundle["result"]["arm"] != mode
        ):
            raise ValueError("shadow receipt does not match its sealed assignment")
    return bundle, checksum


def render_shadow(bundle):
    if bundle is None or bundle["result"]["outcome"] != "complete":
        return None
    assessments = bundle["result"]["assessments"]
    if not assessments or any(a["attempt"]["status"] != "assessed" for a in assessments):
        return None
    texts = []
    for item in assessments:
        finding = item["finding"]
        text = [
            finding["original_claim"],
            finding["disposition"],
            finding["reason"],
        ]
        for passage in finding["passages"]:
            text.append(f'{passage["passage_id"]} — {passage["quote"]}')
        texts.append("\n\n".join(text))
    return "\n\n".join(texts)


def combined(root, trial_id, allocation_digest, launch_digest, manifest):
    directory = root / f"deep-{trial_id}"
    if not directory.exists():
        return ((None, None), (None, None))
    private_directory(directory)
    binding, _ = read(directory / "assignment.json")
    fields = {
        "trial_id": trial_id,
        "launch_sha256": launch_digest,
        "allocation_sha256": allocation_digest,
        "baseline_revision": manifest["baseline_revision"],
        "candidate_revision": manifest["candidate_revision"],
    }
    if any(binding.get(key) != value for key, value in fields.items()):
        raise ValueError("HTTP pair receipt differs from its frozen assignment")
    verified, _ = optional(directory / "verified.json")
    if verified != {"endpoint_revisions_verified": True}:
        return ((None, None), (None, None))
    reports = []
    for role in ("control", "treatment"):
        receipt, checksum = optional(directory / f"{role}.json")
        text = None
        if receipt is not None and receipt.get("status") == "completed":
            result = receipt["terminal_response"]["data"]["result"]
            if isinstance(result, str) and result.strip():
                text = result
        reports.append((text, checksum))
    return tuple(reports)


def fixed_control(root, trial_id, treatment):
    directory = root / f"fixed-control-{trial_id}"
    if not directory.exists():
        return None, None
    private_directory(directory)
    control, checksum = optional(directory / "control.json")
    if control is None or treatment is None:
        return None, checksum
    independently_bound = [
        item["attempt"]["input_digest"] for item in treatment["result"]["assessments"]
    ]
    if control["packet_digests"] != independently_bound:
        raise ValueError("incumbent output is bound to another evidence packet")
    complete = control["outcome"] == "complete" and len(control["assessments"]) == len(independently_bound)
    return (
        "\n\n".join(item["report"] for item in control["assessments"]) if complete else None,
        checksum,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launch-dir", type=Path, required=True)
    parser.add_argument("--launch-sha256", required=True)
    parser.add_argument("--review-dir", type=Path, required=True)
    parser.add_argument("--private-key", type=Path, required=True)
    args = parser.parse_args()
    private_directory(args.launch_dir)
    review = args.review_dir.resolve()
    key = args.private_key.resolve()
    if review == key or review in key.parents:
        raise ValueError("keep the identity key outside the reviewer directory")
    private_directory(args.private_key.parent)
    if args.review_dir.exists() or args.private_key.exists():
        raise FileExistsError("refuse to replace an existing review release")
    manifest, launch_digest = read(args.launch_dir / "launch.json")
    if launch_digest != args.launch_sha256 or manifest["schema_version"] != "m13-materialized-shadow-launch/1":
        raise ValueError("review must use the exact sealed launch manifest")
    root = args.launch_dir / "receipts"
    private_directory(root)
    pairs = []
    keys = []
    randomizer = secrets.SystemRandom()
    for trial in manifest["trials"]:
        trial_id = f'{trial["case_id"]}-{trial["repetition"]:02d}'
        if re.fullmatch(r"m13-[a-f0-9]{12}-[0-9]{2}", trial_id) is None or trial["allocation_path"] != f"cases/{trial_id}.json":
            raise ValueError("malformed trial identity")
        allocation, allocation_digest = read(args.launch_dir / trial["allocation_path"])
        if allocation_digest != trial["allocation_sha256"] or allocation["research_id"] != trial["research_id"]:
            raise ValueError("review input is outside its sealed allocation")
        fixed, fixed_sha = raw_shadow(root, allocation, "fixed_packet")
        ordinary, ordinary_sha = raw_shadow(root, allocation, "ordinary_followup")
        targeted, target_sha = raw_shadow(root, allocation, "targeted_followup")
        records = {
            "fixed_packet": (fixed_control(root, trial_id, fixed), (render_shadow(fixed), fixed_sha)),
            "matched_discovery": ((render_shadow(ordinary), ordinary_sha), (render_shadow(targeted), target_sha)),
            "combined_job": combined(root, trial_id, allocation_digest, launch_digest, manifest),
        }
        for comparison, arms in records.items():
            pair_id = secrets.token_hex(16)
            public_reports = []
            for role, (rendered, checksum) in zip(("control", "treatment"), arms, strict=True):
                blind_id = secrets.token_hex(16)
                public_reports.append({"report_id": blind_id, "report": rendered})
                keys.append({
                    "pair_id": pair_id, "report_id": blind_id, "trial_id": trial_id, "comparison": comparison,
                    "arm": role, "receipt_sha256": checksum, "report_present": rendered is not None,
                })
            randomizer.shuffle(public_reports)
            pairs.append({
                "pair_id": pair_id,
                "case_id": trial["case_id"],
                "repetition": trial["repetition"],
                "comparison": comparison,
                "question": allocation["objective"],
                "reports": public_reports,
            })
    randomizer.shuffle(pairs)
    args.review_dir.mkdir(mode=0o700, exist_ok=False)
    output_hash = write(
        args.review_dir / "reports.json",
        {"schema_version": "m13-arm-masked-review/1", "pairs": pairs},
    )
    write(
        args.private_key,
        {"schema_version": "m13-arm-identity-key/1", "launch_sha256": launch_digest,
         "review_sha256": output_hash, "entries": keys},
    )
    print(json.dumps({"review_pairs": len(pairs), "report_slots": len(keys), "reports_sha256": output_hash}))

if __name__ == "__main__":
    main()
