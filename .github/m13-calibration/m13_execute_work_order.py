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

from m13_capped_search_policy import validate_search_plan
from m13_execute_live_trial import IsolationFailure, execute
from m13_live_docker import BRAVE_BUDGET_PATH, BRAVE_BUDGET_VOLUME, RESTRICTIONS, docker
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
                if any(
                    entry.is_symlink() or not (entry.is_file() or entry.is_dir())
                    for entry in (path, *path.rglob("*"))
                ):
                    raise ValueError(
                        "Receipt directory included an unexpected file type"
                    )
                bundle.add(path, arcname=name)
    encrypted = output.with_suffix(".partial")
    try:
        subprocess.run(
            [
                "openssl",
                "cms",
                "-encrypt",
                "-aes-256-gcm",
                "-binary",
                "-in",
                str(archive),
                "-outform",
                "DER",
                "-out",
                str(encrypted),
                str(certificate),
            ],
            stdout=subprocess.DEVNULL,
            check=True,
            timeout=60,
        )
        encrypted.rename(output)
    finally:
        archive.unlink()
        encrypted.unlink(missing_ok=True)


def known_ungradable_pair(receipts, case):
    directory = receipts / f"deep-{case}"
    try:
        verified = json.loads((directory / "verified.json").read_bytes())
        pair = [
            json.loads((directory / f"{arm}.json").read_bytes())
            for arm in ("control", "treatment")
        ]
    except (OSError, ValueError):
        return False
    return verified == {"endpoint_revisions_verified": True} and any(
        row.get("status") in {"failed", "deadline", "cancelled"} for row in pair
    )


def campaign_ledger(action, *, launch_sha=None, phase=None, projected=None):
    # The named budget ledger is provisioned once on the approved runner.
    # A paid job refuses a missing volume instead of creating a fresh balance.
    if os.environ.get("RUNNER_NAME") != "saru-groktopus-1":
        raise ValueError("This runner does not own milestone budget custody")
    docker("volume", "inspect", BRAVE_BUDGET_VOLUME)
    operation = """
import json
from pathlib import Path
import sys
from scripts.m13_brave_budget import BraveBudget
config = json.load(sys.stdin)
budget = BraveBudget(Path(config["path"]))
if config["action"] == "admit":
    budget.admit_launch(config["phase"], config["digest"], config["projected"])
elif config["action"] == "qualify":
    budget.mark_calibration_qualified(config["digest"])
elif config["action"] != "status":
    raise ValueError("Unknown budget action")
print(json.dumps(budget.status(), sort_keys=True))
"""
    return json.loads(
        docker(
            "run",
            "-i",
            "--rm",
            "--network",
            "none",
            "--user",
            "0:0",
            *RESTRICTIONS,
            "--mount",
            f"type=volume,source={BRAVE_BUDGET_VOLUME},target=/milestone-budget",
            "--entrypoint",
            "python",
            os.environ["M13_METER_IMAGE"],
            "-c",
            operation,
            stdin=json.dumps(
                {
                    "action": action,
                    "path": BRAVE_BUDGET_PATH,
                    "digest": launch_sha,
                    "phase": phase,
                    "projected": projected,
                }
            ).encode(),
        )
    )


def calibration_pairs_completed(root, manifest, statuses):
    if statuses != {"receipt_collected": len(manifest["trials"])}:
        return False
    for row in manifest["trials"]:
        case = f"{row['case_id']}-{row['repetition']:02d}"
        directory = root / "trials" / case / "receipts" / f"deep-{case}"
        try:
            verified = json.loads((directory / "verified.json").read_bytes())
            pair = [
                json.loads((directory / f"{arm}.json").read_bytes())
                for arm in ("control", "treatment")
            ]
        except (OSError, ValueError):
            return False
        if verified != {"endpoint_revisions_verified": True} or any(
            item.get("status") != "completed" for item in pair
        ):
            return False
    return True


def execute_batch(root, launch, launch_sha, policy):
    manifest_bytes = (launch / "launch.json").read_bytes()
    entries = verified_entries(manifest_bytes, launch_sha)
    manifest = json.loads(manifest_bytes)
    if manifest["purpose"] == "decision":
        if (
            len(entries) != 45
            or len({row["case_id"] for row in manifest["trials"]}) != 36
        ):
            raise ValueError("Held-out allocation count changed")
        checks = ("live_isolation_receipt_sha256", "brave_price_sha256")
        if any(not re.fullmatch(r"[a-f0-9]{64}", policy[name]) for name in checks):
            raise ValueError("Missing pre-dispatch qualification binding")
        if (
            manifest["isolation_receipt_digest"]
            != policy["live_isolation_receipt_sha256"]
        ):
            raise ValueError("Launch is bound to a different topology")
    observed = root / "trial-status"
    observed.mkdir(mode=0o700)
    trials = root / "trials"
    trials.mkdir(mode=0o700)
    policy["baseline_revision"] = manifest["baseline_revision"]
    policy["search_config"] = Path(os.environ["M13_SEARCH_CONFIG"])
    budget = campaign_ledger("status")
    prior = sum(row["ceiling"] for row in budget["phase_allocations"].values())
    projected = validate_search_plan(launch, launch_sha, policy["search_max"], prior)
    campaign_ledger(
        "admit", launch_sha=launch_sha, phase=manifest["purpose"], projected=projected
    )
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
    if manifest["purpose"] == "calibration":
        if not calibration_pairs_completed(root, manifest, statuses):
            return statuses, "calibration_incomplete"
        campaign_ledger("qualify", launch_sha=launch_sha)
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
        raise ValueError(
            "Encrypted receipts must live outside the raw evidence directory"
        )
    args.root.mkdir(mode=0o700, exist_ok=False)
    try:
        policy = read_bound(args.policy, args.policy_sha256)
        launch = args.root / "launch"
        # Reference judgments and the decryption key stay with the operator.
        capsule = os.environ.pop("M13_TRIAL_CAPSULE")
        unpack_capsule(capsule.encode(), launch, args.launch_sha256)
        del capsule
        manifest = json.loads((launch / "launch.json").read_bytes())
        if manifest["purpose"] != os.environ.get("M13_ADMITTED_PHASE"):
            raise ValueError("The launch phase does not match the workflow")
        if manifest["candidate_revision"] != os.environ.get("M13_CANDIDATE_REVISION"):
            raise ValueError("The launch candidate does not match the pinned workflow")
        statuses, stop_reason = execute_batch(
            args.root, launch, args.launch_sha256, policy
        )
        print(
            json.dumps(
                {
                    "launch_sha256": args.launch_sha256,
                    "trial_outcomes": statuses,
                    "stop_reason": stop_reason,
                    "brave_campaign": campaign_ledger("status"),
                }
            )
        )
        if stop_reason == "calibration_incomplete":
            raise SystemExit("Development qualification did not complete")
    finally:
        try:
            if (args.root / "trial-status").exists():
                seal_receipts(args.root, args.certificate, args.encrypted_output)
        finally:
            shutil.rmtree(args.root)


if __name__ == "__main__":
    main()
