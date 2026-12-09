"""Execute an admitted benchmark once and encrypt its private receipts."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

from m13_execute_live_trial import IsolationFailure, execute
from m13_trial_capsule import unpack_capsule, verified_entries


def digest(body):
    return hashlib.sha256(body).hexdigest()


def read_bound(path, expected):
    raw = path.read_bytes()
    if digest(raw) != expected:
        raise ValueError("Execution policy digest changed")
    return json.loads(raw)


def seal_receipts(root, certificate, output):
    """Encrypt before publishing any artifact. The operator holds the private key."""
    archive = root / "receipt-custody.tar"
    with tarfile.open(archive, mode="x:") as bundle:
        for name in ("trial-status", "trials"):
            path = root / name
            if path.exists():
                if any(entry.is_symlink() or not (entry.is_file() or entry.is_dir())
                       for entry in (path, *path.rglob("*"))):
                    raise ValueError("Receipt directory included an unexpected file type")
                bundle.add(path, arcname=name)
    encrypted = output.with_suffix(".partial")
    try:
        subprocess.run(
            ["openssl", "cms", "-encrypt", "-aes-256-gcm", "-binary", "-in", str(archive),
             "-outform", "DER", "-out", str(encrypted), str(certificate)],
            stdout=subprocess.DEVNULL, check=True, timeout=60,
        )
        encrypted.rename(output)
    finally:
        archive.unlink()
        encrypted.unlink(missing_ok=True)


def known_ungradable_pair(receipts, case):
    directory = receipts / f"deep-{case}"
    try:
        verified = json.loads((directory / "verified.json").read_bytes())
        pair = [json.loads((directory / f"{arm}.json").read_bytes())
                for arm in ("control", "treatment")]
    except (OSError, ValueError):
        return False
    return verified == {"endpoint_revisions_verified": True} and any(
        row.get("status") in {"failed", "deadline", "cancelled"} for row in pair
    )


def execute_batch(root, launch, launch_sha, policy):
    manifest_bytes = (launch / "launch.json").read_bytes()
    entries = verified_entries(manifest_bytes, launch_sha)
    manifest = json.loads(manifest_bytes)
    if manifest["purpose"] == "decision":
        if len(entries) != 45 or len({row["case_id"] for row in manifest["trials"]}) != 36:
            raise ValueError("Held-out allocation count changed")
        checks = ("live_isolation_receipt_sha256", "model_cost_basis_sha256", "brave_price_sha256")
        if any(not re.fullmatch(r"[a-f0-9]{64}", policy[name]) for name in checks):
            raise ValueError("Missing pre-dispatch qualification binding")
        if manifest["isolation_receipt_digest"] != policy["live_isolation_receipt_sha256"]:
            raise ValueError("Launch is bound to a different topology")
    observed = root / "trial-status"
    observed.mkdir(mode=0o700)
    trials = root / "trials"
    trials.mkdir(mode=0o700)
    policy["baseline_revision"] = manifest["baseline_revision"]
    policy["search_config"] = Path(os.environ["M13_SEARCH_CONFIG"])
    statuses = {}
    # Stop only when the existing 90 percent gate is unreachable even if
    # every remaining allocation yields a gradable pair.
    required_pairs = (9 * len(entries) + 9) // 10
    known_failures = 0
    for row in manifest["trials"]:
        case = f"{row['case_id']}-{row['repetition']:02d}"
        journal = observed / f"{case}.intent.json"
        with journal.open("x") as file:
            json.dump({"trial": case, "launch_sha256": launch_sha}, file)
            file.flush()
            os.fsync(file.fileno())
        try:
            execute(launch, launch_sha, case, trials / case, policy)
            status = "receipt_collected"
        except IsolationFailure:
            raise
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            status = "terminal_evidence_incomplete"
        statuses[status] = statuses.get(status, 0) + 1
        with (observed / f"{case}.result.json").open("x") as file:
            json.dump({"trial": case, "outcome": status}, file)
            file.flush()
            os.fsync(file.fileno())
        if manifest["purpose"] == "decision":
            known_failures += known_ungradable_pair(trials / case / "receipts", case)
            if len(entries) - known_failures < required_pairs:
                return statuses, "combined_reliability_unreachable"
    return statuses, None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--policy-sha256", required=True)
    parser.add_argument("--launch-sha256", required=True)
    parser.add_argument("--certificate", type=Path, required=True)
    parser.add_argument("--encrypted-output", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    if args.root.resolve() in args.encrypted_output.resolve().parents:
        raise ValueError("Encrypted receipts must live outside the raw evidence directory")
    args.root.mkdir(mode=0o700, exist_ok=False)
    policy = read_bound(args.policy, args.policy_sha256)
    launch = args.root / "launch"
    # The coordinator sees frozen questions and opaque IDs. Reference judgments
    # and the private decryption key remain with the benchmark operator.
    capsule = os.environ.pop("M13_TRIAL_CAPSULE")
    unpack_capsule(capsule.encode(), launch, args.launch_sha256)
    del capsule
    try:
        statuses, stop_reason = execute_batch(args.root, launch, args.launch_sha256, policy)
        print(json.dumps({
            "launch_sha256": args.launch_sha256,
            "trial_outcomes": statuses,
            "stop_reason": stop_reason,
        }))
    finally:
        if (args.root / "trial-status").exists():
            seal_receipts(args.root, args.certificate, args.encrypted_output)
        shutil.rmtree(args.root)


if __name__ == "__main__":
    main()
