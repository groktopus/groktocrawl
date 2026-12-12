"""Execute an admitted benchmark once and encrypt its private receipts."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from collections import Counter
from contextlib import ExitStack, contextmanager
from pathlib import Path

from m13_capped_search_policy import (
    BOUNDED_SPLIT_PRIOR,
    FOLLOWUP_SPLIT_PRIOR,
    FREE_WEB_ENGINE,
    SEPARATE_PREPARATION_PRIOR,
    validate_search_plan,
)
from m13_continuation_prefix import validate_continuation
from m13_execute_live_trial import IsolationFailure, execute
from m13_free_web_resume import interrupted_component, settled_pair_searches
from m13_free_web_resume import restore as restore_free_prefix
from m13_live_docker import BRAVE_BUDGET_PATH, BRAVE_BUDGET_VOLUME, RESTRICTIONS, docker
from m13_local_model_route import load_free_provider_config
from m13_model_quote import estimate as estimate_model
from m13_model_quote import validate_quotes
from m13_reconcile_completed_stages import reconciled_counts
from m13_retained_plan_resume import ARCHIVE, FIRST, load_archive, restore_prefix
from m13_route46_resume import ARCHIVE as ROUTE46_ARCHIVE
from m13_route46_resume import load_archive as load_route46_archive
from m13_route46_resume import restore as restore_route46
from m13_trial_capsule import (
    unpack_capsule,
    unpack_independent_capsule,
    verified_entries,
)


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


def alternate_route_unavailable(trial_root, *, engine="bing-rss"):
    directory = trial_root / "component-meter" / "search"
    for intent in directory.glob("*.intent.json"):
        if json.loads(intent.read_bytes()) != {"endpoint": engine}:
            raise IsolationFailure(
                "Unexpected search engine in a split component receipt"
            )
        result = intent.with_name(intent.name.removesuffix(".intent.json") + ".json")
        if not result.is_file():
            return True
        record = json.loads(result.read_bytes())
        if not record.get("delivered"):
            return True
    return False


def alternate_serving_unavailable(trial_root, *, engine="bing-rss"):
    for arm in ("control", "treatment"):
        directory = trial_root / "meter" / arm / "search"
        if not directory.is_dir():
            return True
        for intent in directory.glob("*.intent.json"):
            if json.loads(intent.read_bytes()) != {"endpoint": engine}:
                raise IsolationFailure("Unexpected engine in alternate serving receipt")
            result = intent.with_name(
                intent.name.removesuffix(".intent.json") + ".json"
            )
            if not result.is_file() or not json.loads(result.read_bytes()).get(
                "delivered"
            ):
                return True
    return False


def combined_accounting_available(trial_root, case):
    """Check the completed allocation before admitting any more paid work."""
    terminal_states = ("completed", "failed", "cancelled")
    pair = trial_root / "receipts" / f"deep-{case}"
    try:
        verified = json.loads((pair / "verified.json").read_bytes())
        if verified != {"endpoint_revisions_verified": True}:
            return False
        for arm in ("control", "treatment"):
            receipt = json.loads((pair / f"{arm}.json").read_bytes())
            measured = receipt.get("status")
            late = receipt.get("accounting_terminal_status")
            elapsed = receipt.get("elapsed_ms")
            if type(elapsed) is not int or elapsed < 0:
                return False
            if measured not in terminal_states and not (
                measured in ("deadline", "poll_unavailable")
                and late in terminal_states
                and receipt.get("job_id")
                and receipt.get("terminal_response") is None
            ):
                return False
            window = trial_root / "meter" / arm
            for service in ("search", "model"):
                ledger = window / service
                if not ledger.is_dir():
                    return False
                intents = list(ledger.glob("*.intent.json"))
                if service == "model" and not intents:
                    return False
                for intent in intents:
                    response_path = intent.with_name(
                        intent.name.removesuffix(".intent.json") + ".json"
                    )
                    response = json.loads(response_path.read_bytes())
                    if service == "search":
                        if type(response.get("upstream_status")) is not int:
                            return False
                    else:
                        alias = json.loads(intent.read_bytes())["model"]
                        if response.get("requested_model") != alias or any(
                            type(tokens) is not int or tokens < 0
                            for tokens in (
                                response.get("input_tokens"),
                                response.get("output_tokens"),
                            )
                        ):
                            return False
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return False
    return True


def combined_completion_counts_available(trial_root, case, research_id):
    """Match the frozen scorer's eligibility for a treatment call count."""
    path = trial_root / "receipts" / f"combined-{case}" / "provider-calls.json"
    try:
        record = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return False
    if not isinstance(record, dict) or record.get("research_id") != research_id:
        return False
    if record.get("outcome") == "complete":
        return isinstance(record.get("calls"), list)
    ledger = trial_root / "meter" / "treatment" / "model"
    return reconciled_counts(record, research_id, ledger) is not None


def has_component_receipts(receipts, case, research_id):
    """Check that the sealed trial can still satisfy both component input gates."""
    try:
        control = json.loads(
            (receipts / f"fixed-control-{case}" / "control.json").read_bytes()
        )
        if not control["packet_set_digest"]:
            return False
        prepared = 0
        assessed = 0
        discovery = set()
        for file in receipts.glob("*.json"):
            bundle = json.loads(file.read_bytes())
            if (
                bundle.get("schema_version") != "claim-shadow-bundle/1"
                or bundle["job"]["research_id"] != research_id
            ):
                continue
            result = bundle["result"]
            arm = result["arm"]
            if arm == "fixed_packet":
                prepared += len(result["prepared_packets"])
                assessed += len(result["assessments"])
            elif arm in {"ordinary_followup", "targeted_followup"}:
                followup = result["followup"]
                if followup is not None and all(
                    type(followup.get(field)) is int
                    for field in ("queries_started", "fetch_attempts")
                ):
                    discovery.add(arm)
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return False
    return (
        prepared == assessed
        and prepared > 0
        and discovery == {"ordinary_followup", "targeted_followup"}
    )


def ungradable_comparisons(receipts, case):
    def optional(path):
        try:
            payload = json.loads(path.read_bytes())
        except (OSError, ValueError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def has_report(arm):
        terminal = arm.get("terminal_response") or {}
        report = (terminal.get("data") or {}).get("result")
        return (
            arm.get("status") == "completed"
            and isinstance(report, str)
            and bool(report.strip())
        )

    ungradable = set()
    directory = receipts / f"deep-{case}"
    verified = optional(directory / "verified.json")
    pair = (optional(directory / f"{role}.json") for role in ("control", "treatment"))
    if verified != {"endpoint_revisions_verified": True} or not all(
        map(has_report, pair)
    ):
        ungradable.add("combined_job")

    assessed = set()
    for file in receipts.glob("*.json"):
        bundle = optional(file)
        if bundle.get("schema_version") != "claim-shadow-bundle/1":
            continue
        result = bundle["result"]
        attempts = result.get("assessments") or []
        if (
            result.get("outcome") == "complete"
            and attempts
            and all(attempt["attempt"]["status"] == "assessed" for attempt in attempts)
        ):
            assessed.add(result["arm"])

    fixed = optional(receipts / f"fixed-control-{case}" / "control.json")
    fixed_text = any(
        isinstance(item.get("report"), str) and item["report"].strip()
        for item in fixed.get("assessments", [])
    )
    if (
        "fixed_packet" not in assessed
        or fixed.get("outcome") != "complete"
        or not fixed_text
    ):
        ungradable.add("fixed_packet")
    if not {"ordinary_followup", "targeted_followup"}.issubset(assessed):
        ungradable.add("matched_discovery")
    return ungradable


def campaign_ledger(
    action,
    *,
    launch_sha=None,
    phase=None,
    projected=None,
    original_calibration=None,
    captured_replay=None,
    decision_retry=None,
):
    # The named budget ledger is provisioned once on the approved runner.
    # A paid job refuses a missing volume instead of creating a fresh balance.
    if os.environ.get("RUNNER_NAME") not in {"saru-groktopus-1", "saru-groktopus-2"}:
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
    if config["phase"] == "decision-retry":
        retry = config["decision_retry"]
        budget.admit_decision_retry(
            config["digest"], retry["stopped_launch_sha256"], retry["stopped_dossier_sha256"],
            config["projected"], retry["prior_retained"],
        )
    elif config["phase"] == "decision-extension":
        previous = config["decision_retry"]
        if config["projected"] != 270 or previous["prior_retained"] != 114:
            raise ValueError("Unexpected decision extension allowance")
        budget.admit_decision_extension(
            config["digest"], previous["stopped_launch_sha256"], previous["stopped_dossier_sha256"],
        )
    elif config["phase"] == "separate-preparation46-resume":
        budget.resume_separate_preparation(
            config["digest"], config["decision_retry"]["archive_sha256"], config["projected"]
        )
    elif config["phase"] == "followup-split46":
        budget.admit_followup_split(
            config["digest"], config["decision_retry"]["previous"], config["projected"]
        )
    elif config["phase"] == "bounded-split46":
        budget.admit_bounded_split(
            config["digest"], config["decision_retry"]["previous"], config["projected"]
        )
    elif config["phase"] == "separate-preparation46":
        budget.admit_separate_preparation(
            config["digest"], config["decision_retry"]["previous"], config["projected"]
        )
    elif config["phase"] == "successor46-resume":
        budget.resume_successor46(config["digest"], config["decision_retry"]["prefix_sha256"], config["projected"])
    elif config["phase"] == "successor46":
        budget.admit_successor46(config["digest"], config["decision_retry"]["previous"], config["projected"])
    elif config["phase"] == "independent46":
        budget.admit_independent46(config["digest"], config["decision_retry"]["previous"], config["projected"])
    elif config["phase"] == "fresh46":
        budget.admit_fresh46(config["digest"], config["decision_retry"]["previous"], config["projected"])
    elif config["phase"] == "route46-resume":
        budget.admit_route46_resume(config["digest"], config["decision_retry"]["archive_sha256"], config["projected"])
    elif config["phase"] == "route46":
        budget.admit_split_route46(config["digest"], config["decision_retry"]["previous"], config["projected"])
    elif config["phase"] == "split-decision":
        recovery = config["decision_retry"]
        budget.admit_split_post800(
            config["digest"], recovery["stopped_launch"], recovery["proof"], config["projected"],
        )
    elif config["phase"] == "retained-plan-resume":
        budget.resume_split_plan(
            config["digest"], config["decision_retry"]["archive_sha256"], config["projected"],
        )
    elif config["phase"] == "decision-continuation":
        previous = config["decision_retry"]
        budget.admit_decision_continuation(
            config["digest"], previous["proof"], previous["attempts"], config["projected"],
        )
    elif config["phase"] == "requalification":
        original = config["original"]
        budget.admit_requalification(
            config["digest"], original["launch_sha256"], original["settled_attempts"],
            config["projected"],
        )
    elif config["phase"] == "decision" and config["captured_replay"] is not None:
        captured = config["captured_replay"]
        budget.admit_captured_decision(
            config["digest"], config["projected"], captured["requalification_sha256"],
            captured["receipt_sha256"], captured["candidate_revision"],
        )
    else:
        budget.admit_launch(config["phase"], config["digest"], config["projected"])
elif config["action"] == "qualify":
    if config["phase"] == "requalification":
        budget.mark_requalification_qualified(config["digest"])
    else:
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
                    "original": original_calibration,
                    "captured_replay": captured_replay,
                    "decision_retry": decision_retry,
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


SEARCH_BUDGET_INITIALIZER = """
import json
import os
import sys
from pathlib import Path

configuration = json.load(sys.stdin)
if configuration.get("free_web"):
    from scripts.m13_free_web_search import FreeWebBudget as Budget
else:
    from scripts.m13_exa_discovery import ExaBudget as Budget
directory = Path("/alternate-budget")
os.chmod(directory, 0o700)
Budget.initialize(
    directory / "search.sqlite3",
    configuration["launch"],
    configuration["windows"],
    **({"closed_windows": configuration["closed_windows"]} if "closed_windows" in configuration else {}),
)
"""


@contextmanager
def alternate_campaign(manifest, launch_sha, *, free_web=False, closed_windows=()):
    run_id = os.environ["GITHUB_RUN_ID"]
    if re.fullmatch(r"[0-9]+", run_id) is None:
        raise ValueError("Invalid alternate search run identity")
    route = "yahoo" if free_web else "exa"
    volume = f"m13-{route}-budget-{run_id}"
    if (
        volume
        in docker("volume", "ls", "-q", "--filter", f"name={volume}")
        .decode()
        .splitlines()
    ):
        raise ValueError("Alternate search budget volume already exists")
    alternate = (
        set()
        if free_web
        else set(manifest["qualification_route_overlay"]["alternate_allocation_paths"])
    )
    windows = {}
    for trial in manifest["trials"]:
        trial_id = f"{trial['case_id']}-{trial['repetition']:02d}"
        windows[f"{trial_id}:components"] = 3
        if free_web or trial["allocation_path"] in alternate:
            windows[f"{trial_id}:control"] = 2
            windows[f"{trial_id}:treatment"] = 2
    docker(
        "volume", "create", "--label", f"org.groktopus.m13.{route}-budget=true", volume
    )
    try:
        docker(
            "run",
            "--rm",
            "-i",
            "--network",
            "none",
            "--user",
            "0:0",
            *RESTRICTIONS,
            "--mount",
            f"type=volume,source={volume},target=/alternate-budget",
            "--entrypoint",
            "python",
            os.environ["M13_METER_IMAGE"],
            "-c",
            SEARCH_BUDGET_INITIALIZER,
            stdin=json.dumps(
                {
                    "launch": launch_sha,
                    "windows": windows,
                    **(
                        {"free_web": True, "closed_windows": closed_windows}
                        if free_web
                        else {}
                    ),
                }
            ).encode(),
        )
        yield volume
    finally:
        docker("volume", "rm", volume)


def close_free_search_windows(volume, launch_sha, windows):
    docker(
        "run",
        "--rm",
        "-i",
        "--network",
        "none",
        "--user",
        "0:0",
        *RESTRICTIONS,
        "--mount",
        f"type=volume,source={volume},target=/alternate-budget",
        "--entrypoint",
        "python",
        os.environ["M13_METER_IMAGE"],
        "-c",
        """
import json
import sys
from pathlib import Path
from scripts.m13_free_web_search import FreeWebBudget

launch_sha, windows = json.load(sys.stdin)
FreeWebBudget(Path("/alternate-budget/search.sqlite3"), launch_sha).close_settled(windows)
""",
        stdin=json.dumps([launch_sha, windows]).encode(),
    )


def recover_component_pair(root, launch, launch_sha, row, policy):
    """Recover only the comparison that stopped before any component search."""
    case = f"{row['case_id']}-{row['repetition']:02d}"
    trial = root / "trials" / case
    observed = root / "trial-status" / f"{case}.result.json"
    marker = interrupted_component(trial, case)
    if (
        not combined_accounting_available(trial, case)
        or not combined_completion_counts_available(trial, case, row["research_id"])
        or any(
            estimate_model(
                trial / "meter" / arm / "model", policy["model_gateway_quotes"]
            )
            is None
            for arm in ("control", "treatment")
        )
    ):
        raise ValueError("The serving pair is missing required accounting")
    cap = policy["model_max"]["components"]
    if type(cap) is not int or cap <= 1:
        raise ValueError("The component model limit leaves no recovery allowance")
    retained = trial / "prior-component-attempt"
    retained.mkdir(mode=0o700)
    (trial / "component-meter").rename(retained / "component-meter")
    marker.rename(retained / marker.name)
    shutil.copyfile(observed, retained / "trial-result.json")
    record = {"trial": case, "launch_sha256": launch_sha}
    with (retained / "recovery-intent.json").open("x") as file:
        json.dump(
            {**record, "prior_model_calls": 1, "maximum_new_model_calls": cap - 1}, file
        )
        file.flush()
        os.fsync(file.fileno())
    recovered_policy = {
        **policy,
        "model_max": {**policy["model_max"], "components": cap - 1},
    }
    execute(launch, launch_sha, case, trial, recovered_policy, recover_components=True)
    settled_pair_searches(trial, case)
    model_ledger = trial / "component-meter" / "model"
    model_intents = tuple(model_ledger.glob("*.intent.json"))
    if (
        not 0 < len(model_intents) < cap
        or len(list(model_ledger.iterdir())) != 2 * len(model_intents)
        or any(
            not intent.with_name(
                intent.name.removesuffix(".intent.json") + ".json"
            ).is_file()
            for intent in model_intents
        )
    ):
        raise ValueError(
            "Recovered component model requests lack bounded terminal receipts"
        )
    if not has_component_receipts(trial / "receipts", case, row["research_id"]):
        raise ValueError("Recovered component comparison is missing its input receipts")
    outcome = "receipt_collected"
    with (retained / "recovery-result.json").open("x") as file:
        json.dump({**record, "outcome": outcome}, file)
    updated = observed.with_name(f"{case}.component-result.pending")
    with updated.open("x") as file:
        json.dump({"trial": case, "outcome": outcome}, file)
        file.flush()
        os.fsync(file.fileno())
    updated.replace(observed)


def execute_batch(root, launch, launch_sha, policy, *, free_prefix=None):
    manifest_bytes = (launch / "launch.json").read_bytes()
    entries = verified_entries(manifest_bytes, launch_sha)
    manifest = json.loads(manifest_bytes)
    workflow_phase = os.environ.get("M13_ADMITTED_PHASE")
    route46_resume = workflow_phase == "route46-resume"
    successor_resume = workflow_phase == "successor46-resume"
    separate_resume = workflow_phase == "separate-preparation46-resume"
    bounded_split = workflow_phase == "bounded-split46"
    followup_split = workflow_phase == "followup-split46"
    free_web = workflow_phase == "free-web46"
    retained_policy = policy.get("free_prefix")
    if (free_prefix is not None) != (retained_policy is not None) or (
        retained_policy is not None and not free_web
    ):
        raise ValueError(
            "Free-search continuation requires its sealed prefix and policy"
        )
    separate_components = (
        free_web
        or bounded_split
        or followup_split
        or separate_resume
        or workflow_phase == "separate-preparation46"
    )
    separate_prior = (
        0
        if free_web
        else FOLLOWUP_SPLIT_PRIOR
        if followup_split
        else BOUNDED_SPLIT_PRIOR
        if bounded_split
        else SEPARATE_PREPARATION_PRIOR
    )
    independent46 = separate_components or workflow_phase in {
        "independent46",
        "successor46",
        "successor46-resume",
    }
    route46 = workflow_phase == "fresh46" or independent46
    if manifest["purpose"] == "decision":
        if (
            len(entries) != (46 if route46 else 45)
            or len({row["case_id"] for row in manifest["trials"]}) != 36
        ):
            raise ValueError("Held-out allocation count changed")
        checks = ("live_isolation_receipt_sha256",)
        if not free_web:
            checks += ("brave_price_sha256",)
        if any(not re.fullmatch(r"[a-f0-9]{64}", policy[name]) for name in checks):
            raise ValueError("Missing pre-dispatch qualification binding")
        if (
            manifest["isolation_receipt_digest"]
            != policy["live_isolation_receipt_sha256"]
        ):
            raise ValueError("Launch is bound to a different topology")
    resuming = workflow_phase == "retained-plan-resume"
    observed = root / "trial-status"
    trials = root / "trials"
    retained_preparation = None
    retained_free = []
    if free_prefix is not None:
        retained_free = restore_free_prefix(
            root, manifest, launch_sha, free_prefix, retained_policy
        )
    elif route46_resume:
        if policy.get("route46_resume_archive_sha256") != ROUTE46_ARCHIVE:
            raise ValueError("Continuation requires the bound terminal prefix")
        retained_case, retained_trial = restore_route46(
            root,
            manifest,
            launch_sha,
            load_route46_archive(os.environ["M13_CANDIDATE_IMAGE"]),
        )
    elif resuming:
        if policy.get("retained_prefix_sha256") != ARCHIVE:
            raise ValueError("Resume requires the bound retained prefix")
        _, retained_preparation = restore_prefix(
            root, manifest, launch_sha, load_archive(os.environ["M13_CANDIDATE_IMAGE"])
        )
        fix = os.environ["M13_COMPONENT_FIX_REVISION"]
        if policy.get("retained_fix_revision") != fix or not re.fullmatch(
            r"[a-f0-9]{40}", fix
        ):
            raise ValueError("The component repair differs from the sealed policy")
        policy["component_candidate"] = os.environ["M13_COMPONENT_IMAGE"]
        (trials / FIRST / "continuation-custody.json").write_text(
            json.dumps(
                {"original_receipt_sha256": ARCHIVE, "component_fix_revision": fix}
            )
        )
    else:
        observed.mkdir(mode=0o700)
        trials.mkdir(mode=0o700)
    policy["baseline_revision"] = manifest["baseline_revision"]
    budget = None
    if not free_web:
        policy["search_config"] = Path(os.environ["M13_SEARCH_CONFIG"])
        budget = campaign_ledger("status")
    phase = manifest["purpose"]
    original = policy.get("requalify_after")
    captured = policy.get("captured_replay")
    if captured is not None and (
        phase != "decision"
        or set(captured)
        != {
            "requalification_sha256",
            "receipt_sha256",
            "candidate_revision",
            "candidate_tree",
        }
        or captured["candidate_revision"] != manifest["candidate_revision"]
        or captured["candidate_tree"] != os.environ.get("M13_CANDIDATE_TREE")
    ):
        raise ValueError(
            "Captured qualification differs from the pinned decision candidate"
        )
    prior = (
        0
        if free_web
        else sum(
            row.get("settled_attempts", row["ceiling"])
            for row in budget["phase_allocations"].values()
        )
    )
    retry = policy.get("decision_retry")
    continuation = policy.get("continuation")
    pending = (
        manifest["trials"][1:]
        if route46_resume
        else manifest["trials"][len(retained_free) :]
    )
    known_failures: Counter[str] = Counter()
    policy["split_discovery"] = workflow_phase in {
        "split-decision",
        "retained-plan-resume",
        "route46",
        "route46-resume",
        "fresh46",
        "independent46",
        "successor46",
        "successor46-resume",
        "separate-preparation46",
        "separate-preparation46-resume",
        "bounded-split46",
        "followup-split46",
        "free-web46",
    }
    policy["paired_route"] = route46
    policy["separate_components"] = separate_components
    policy["bounded_split"] = bounded_split
    policy["followup_split"] = followup_split
    policy["free_web"] = free_web
    if policy.get("frozen_components", False) is not independent46:
        raise ValueError("Frozen components require their admitted phase")
    if route46:
        validate_quotes(
            policy.get("model_gateway_quotes"),
            (os.environ["M13_MODEL_ALIAS"], os.environ["M13_VERIFIER_ALIAS"]),
        )
    expected_discovery = (
        FREE_WEB_ENGINE
        if free_web
        else "exa-mcp-lite"
        if followup_split
        else "bing-rss"
        if policy["split_discovery"]
        else None
    )
    if policy.get("discovery_engine") != expected_discovery:
        raise ValueError("Unexpected discovery engine for the admitted phase")
    if policy["split_discovery"]:
        response_format = (
            "json_schema_passage_roles"
            if bounded_split or followup_split or free_web
            else "json_schema"
        )
        contract_digest = (
            "9b0a09f0eff1e835bc0b4f77c2126e1657f0b1fc33a7ede9d33cdf790561d180"
            if bounded_split or followup_split
            else "e7902e9b8adb87a8787c2848d2e991ed79fc0918b195df251e1a33df635236ca"
        )
        if free_web:
            contract_digest = os.environ.get("M13_CANDIDATE_VERIFIER_SHA256", "")
            if not re.fullmatch(r"[a-f0-9]{64}", contract_digest):
                raise ValueError(
                    "Free launch requires the verified candidate verifier source digest"
                )
        if (
            policy.get("verifier_response_format") != response_format
            or policy.get("verifier_contract_sha256") != contract_digest
            or (
                (bounded_split or followup_split or free_web)
                and policy.get("planner_response_format") != "json_schema"
            )
            or policy.get("verifier_confidence_scale_sha256")
            != "88b888c4be805a21b45beee0482323d86774e05b069a2621f636766fce2ebf79"
        ):
            raise ValueError(
                "Split decision requires the verified strict response format"
            )
        settled = (
            341 if route46_resume else 345 if route46 else 248 if resuming else 315
        )
        if separate_components:
            settled = separate_prior
        if (
            phase != "decision"
            or retry is not None
            or original is not None
            or captured is not None
            or continuation is not None
            or (
                not free_web
                and (
                    budget["retained_reservations"] != settled
                    or budget["attempted_requests"] != settled
                )
            )
        ):
            raise ValueError(
                "Split discovery requires a fresh decision after the settled run"
            )
        phase = workflow_phase
        prior = (
            separate_prior
            if separate_components
            else (345 if route46 else 244 if resuming else 315)
        )
        retry = {
            "proof": "8d36262ddb872af83fddcf96569f2575e3efeba47ac63edd5ead2a45e50f9183",
            "stopped_launch": "ebd22ac2f0580dd4e6bb7a25c5747811500754343bbcad2996a243bf07b89789",
        }
        if resuming:
            retry = {"archive_sha256": ARCHIVE}
        elif route46_resume:
            retry = {"archive_sha256": ROUTE46_ARCHIVE}
        elif successor_resume:
            prefix = policy["retained_prefix"]
            if (
                set(prefix)
                != {"launch_sha256", "archive_sha256", "completed", "ungradable"}
                or prefix["launch_sha256"] != launch_sha
                or not re.fullmatch(r"[a-f0-9]{64}", prefix["archive_sha256"])
                or prefix["completed"] != 9
                or prefix["ungradable"] != {}
                or {row["allocation_path"] for row in manifest["trials"][:9]}
                != set(
                    manifest["qualification_route_overlay"][
                        "alternate_allocation_paths"
                    ]
                )
            ):
                raise ValueError(
                    "Continuation requires the exact completed Bing prefix"
                )
            pending = manifest["trials"][9:]
            retry = {"prefix_sha256": prefix["archive_sha256"]}
        elif separate_resume:
            prefix = policy["retained_prefix"]
            alternate_paths = set(
                manifest["qualification_route_overlay"]["alternate_allocation_paths"]
            )
            if (
                set(prefix)
                != {"launch_sha256", "archive_sha256", "completed", "ungradable"}
                or prefix["launch_sha256"] != launch_sha
                or not re.fullmatch(r"[a-f0-9]{64}", prefix["archive_sha256"])
                or prefix["completed"] != 10
                or prefix["ungradable"] != {"combined_job": 2}
                or any(
                    row["allocation_path"] not in alternate_paths
                    for row in pending[:10]
                )
            ):
                raise ValueError(
                    "The separate-preparation continuation requires its exact retained prefix"
                )
            known_failures.update(prefix["ungradable"])
            pending = pending[prefix["completed"] :]
            retry = {"archive_sha256": prefix["archive_sha256"]}
        elif route46 and not free_web:
            if followup_split:
                previous_key = "followup_split_previous_sha256"
            elif bounded_split:
                previous_key = "bounded_split_previous_sha256"
            elif separate_components:
                previous_key = "separate_preparation_previous_sha256"
            else:
                previous_key = (
                    "independent46_previous_sha256"
                    if independent46
                    else "fresh46_previous_sha256"
                )
            previous = policy.get(previous_key)
            if not isinstance(previous, str) or not re.fullmatch(
                r"[a-f0-9]{64}", previous
            ):
                raise ValueError("Fresh decision requires its previous launch binding")
            retry = {"previous": previous}
        policy["decision_retry_manifest"] = launch_sha
    elif workflow_phase == "decision-continuation":
        if retry is not None or original is not None or captured is not None:
            raise ValueError("A continuation cannot alter the admitted decision")
        proof, known_failures, pending = validate_continuation(
            continuation, manifest, launch_sha
        )
        phase = workflow_phase
        prior = 114
        retry = {"proof": proof, "attempts": continuation["attempts"]}
        policy["decision_retry_manifest"] = proof
    elif continuation is not None:
        raise ValueError("A sealed prefix requires continuation mode")
    elif workflow_phase in ("decision-retry", "decision-extension"):
        if (
            phase != "decision"
            or original is not None
            or captured is not None
            or not isinstance(retry, dict)
            or set(retry) != {"stopped_launch_sha256", "stopped_dossier_sha256"}
            or any(
                not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value)
                for value in retry.values()
            )
        ):
            raise ValueError("Reduced decision lacks the stopped decision binding")
        phase = workflow_phase
        prior = budget["retained_reservations"]
        if phase == "decision-extension" and retry != {
            "stopped_launch_sha256": "986f346e06654fc1541e4b4d1a5ea3d1ff266353ec35f366c6d32826b7d0dae2",
            "stopped_dossier_sha256": "39f8e08ef3798ba0cd9bd03040651935c805e73eecc20cb591383b9f23f1b086",
        }:
            raise ValueError(
                "The extension is bound to the cancelled decision and its dossier"
            )
        retry = {**retry, "prior_retained": prior}
        policy["decision_retry_manifest"] = launch_sha
    elif retry is not None:
        raise ValueError("Stopped decision binding requires the reduced workflow")
    elif workflow_phase == "requalification":
        if phase != "calibration" or len(entries) != 1 or original is None:
            raise ValueError(
                "Requalification requires one retired development allocation"
            )
        phase = "requalification"
        prior = original["settled_attempts"]
    elif original is not None:
        raise ValueError("Recovery metadata belongs to the requalification phase")
    projected = validate_search_plan(
        launch,
        launch_sha,
        policy["search_max"],
        prior,
        require_reuse=retry is not None and not separate_components,
        approved_extension=phase in ("decision-extension", "decision-continuation"),
        split_discovery=policy["split_discovery"],
        paired_route=route46,
        frozen_components=independent46,
        separate_components=separate_components,
        bounded_split=bounded_split,
        followup_split=followup_split,
        free_web=free_web,
    )
    if resuming:
        if projected != 180:
            raise ValueError("The retained decision envelope changed")
        projected -= 4
    if route46_resume:
        if projected != 156:
            raise ValueError("The retained route envelope changed")
        projected -= 4
    if phase == "decision-continuation":
        if projected != 270:
            raise ValueError("The original decision envelope changed")
        projected = 6 * len(pending)
    statuses = {}
    if route46_resume:
        first = manifest["trials"][0]
        if (
            not combined_accounting_available(retained_trial, retained_case)
            or not combined_completion_counts_available(
                retained_trial, retained_case, first["research_id"]
            )
            or not has_component_receipts(
                retained_trial / "receipts", retained_case, first["research_id"]
            )
            or any(
                estimate_model(
                    retained_trial / "meter" / arm / "model",
                    policy["model_gateway_quotes"],
                )
                is None
                for arm in ("control", "treatment")
            )
        ):
            raise ValueError(
                "The retained terminal pair cannot satisfy decision accounting"
            )
        known_failures.update(
            ungradable_comparisons(retained_trial / "receipts", retained_case)
        )
        statuses["receipt_collected"] = 1
    recover_last = (
        retained_policy is not None
        and retained_policy.get("recover_components") is True
    )
    complete_prefix = retained_free[:-1] if recover_last else retained_free
    closed_windows = []
    for row in complete_prefix:
        case = f"{row['case_id']}-{row['repetition']:02d}"
        trial = trials / case
        if not combined_accounting_available(trial, case) or not has_component_receipts(
            trial / "receipts", case, row["research_id"]
        ):
            raise ValueError("Retained free-search pair lacks decision receipts")
        known_failures.update(ungradable_comparisons(trial / "receipts", case))
        closed_windows.extend(
            f"{case}:{arm}" for arm in ("control", "treatment", "components")
        )
    if complete_prefix:
        statuses["receipt_collected"] = len(complete_prefix)
    if recover_last:
        row = retained_free[-1]
        case = f"{row['case_id']}-{row['repetition']:02d}"
        closed_windows.extend(f"{case}:{arm}" for arm in ("control", "treatment"))
        statuses["terminal_evidence_incomplete"] = 1
    receipt_engine = (
        {"engine": expected_discovery} if followup_split or free_web else {}
    )
    with ExitStack() as stack:
        if free_web:
            policy["alternate_budget_volume"] = stack.enter_context(
                alternate_campaign(
                    manifest,
                    launch_sha,
                    free_web=True,
                    **({"closed_windows": closed_windows} if closed_windows else {}),
                )
            )
        elif followup_split:
            policy["alternate_budget_volume"] = stack.enter_context(
                alternate_campaign(manifest, launch_sha)
            )
        if not free_web:
            campaign_ledger(
                "admit",
                launch_sha=launch_sha,
                phase=phase,
                projected=projected,
                original_calibration=original,
                captured_replay=captured,
                decision_retry=retry,
            )
        if recover_last:
            try:
                recover_component_pair(
                    root, launch, launch_sha, retained_free[-1], policy
                )
            except IsolationFailure:
                raise
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                return statuses, "component_recovery_incomplete"
            del statuses["terminal_evidence_incomplete"]
            statuses["receipt_collected"] = len(retained_free)
            return statuses, "component_recovery_complete"
        # Stop when a frozen release gate can no longer pass.
        required_pairs = (9 * len(entries) + 9) // 10
        for row in pending:
            case = f"{row['case_id']}-{row['repetition']:02d}"
            journal = observed / f"{case}.intent.json"
            recovering_components = resuming and case == FIRST
            if not recovering_components:
                with journal.open("x") as file:
                    json.dump({"trial": case, "launch_sha256": launch_sha}, file)
                    file.flush()
                    os.fsync(file.fileno())
            try:
                execute(
                    launch,
                    launch_sha,
                    case,
                    trials / case,
                    policy,
                    retained_preparation=retained_preparation
                    if recovering_components
                    else None,
                )
                status = "receipt_collected"
            except IsolationFailure:
                raise
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                status = "terminal_evidence_incomplete"
            statuses[status] = statuses.get(status, 0) + 1
            result_file = observed / f"{case}.result.json"
            pending_result = (
                root / "component-result.pending"
                if recovering_components
                else result_file
            )
            with pending_result.open("x") as file:
                json.dump({"trial": case, "outcome": status}, file)
                file.flush()
                os.fsync(file.fileno())
            if recovering_components:
                pending_result.replace(result_file)
            if manifest["purpose"] == "decision":
                stop = None
                settled = None
                if policy["split_discovery"] and alternate_route_unavailable(
                    trials / case, **receipt_engine
                ):
                    stop = "alternate_discovery_unavailable"
                elif (
                    route46
                    and (
                        free_web
                        or row["allocation_path"]
                        in manifest["qualification_route_overlay"][
                            "alternate_allocation_paths"
                        ]
                    )
                    and alternate_serving_unavailable(trials / case, **receipt_engine)
                ):
                    stop = "alternate_serving_unavailable"
                if stop:
                    if not retained_free or status != "receipt_collected":
                        return statuses, stop
                    try:
                        settled = settled_pair_searches(trials / case, case)
                    except (OSError, ValueError, KeyError, TypeError):
                        return statuses, stop
                    if not any(False in rows.values() for rows in settled.values()):
                        return statuses, stop
                receipts = trials / case / "receipts"
                if policy["split_discovery"] and not has_component_receipts(
                    receipts, case, row["research_id"]
                ):
                    return statuses, "component_input_receipts_unavailable"
                known_failures.update(ungradable_comparisons(receipts, case))
                if any(
                    len(entries) - count < required_pairs
                    for count in known_failures.values()
                ):
                    return statuses, "pair_reliability_unreachable"
                if not combined_accounting_available(trials / case, case):
                    return statuses, "combined_accounting_unavailable"
                if route46 and any(
                    estimate_model(
                        trials / case / "meter" / arm / "model",
                        policy["model_gateway_quotes"],
                        route_estimate=successor_resume or separate_components,
                    )
                    is None
                    for arm in ("control", "treatment")
                ):
                    return statuses, "quoted_model_cost_unavailable"
                if not combined_completion_counts_available(
                    trials / case, case, row["research_id"]
                ):
                    return statuses, "combined_completion_counts_unavailable"
                if settled is not None:
                    close_free_search_windows(
                        policy["alternate_budget_volume"], launch_sha, settled
                    )
    if manifest["purpose"] == "calibration":
        if not calibration_pairs_completed(root, manifest, statuses):
            return statuses, "calibration_incomplete"
        campaign_ledger("qualify", launch_sha=launch_sha, phase=phase)
    return statuses, None


def record_followup_terminal(root, terminal):
    status_dir = root / "trial-status"
    status_dir.mkdir(mode=0o700, exist_ok=True)
    with (status_dir / "runner-terminal.private.json").open("x") as stream:
        json.dump(terminal, stream)
        stream.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--policy-sha256", required=True)
    parser.add_argument("--launch-sha256", required=True)
    parser.add_argument("--certificate", type=Path, required=True)
    parser.add_argument("--free-provider-config", type=Path)
    parser.add_argument("--free-prefix", type=Path)
    parser.add_argument("--encrypted-output", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    if args.root.resolve() in args.encrypted_output.resolve().parents:
        raise ValueError(
            "Encrypted receipts must live outside the raw evidence directory"
        )
    args.root.mkdir(mode=0o700, exist_ok=False)
    workflow_phase = os.environ.get("M13_ADMITTED_PHASE")
    private_terminal = workflow_phase in {"followup-split46", "free-web46"}
    try:
        if workflow_phase == "free-web46":
            load_free_provider_config(args.free_provider_config)
        elif args.free_provider_config is not None:
            raise ValueError(
                "The file-backed model route is reserved for the free benchmark"
            )
        policy = read_bound(args.policy, args.policy_sha256)
        launch = args.root / "launch"
        # Reference judgments and the decryption key stay with the operator.
        capsule = os.environ.pop("M13_TRIAL_CAPSULE")
        if workflow_phase in {
            "independent46",
            "successor46",
            "successor46-resume",
            "separate-preparation46",
            "separate-preparation46-resume",
            "bounded-split46",
            "followup-split46",
            "free-web46",
        }:
            unpack_independent_capsule(capsule.encode(), launch, args.launch_sha256)
        else:
            unpack_capsule(capsule.encode(), launch, args.launch_sha256)
        del capsule
        manifest = json.loads((launch / "launch.json").read_bytes())
        purpose = {
            "requalification": "calibration",
            "decision-retry": "decision",
            "decision-extension": "decision",
            "decision-continuation": "decision",
            "split-decision": "decision",
            "route46": "decision",
            "route46-resume": "decision",
            "fresh46": "decision",
            "independent46": "decision",
            "successor46": "decision",
            "successor46-resume": "decision",
            "separate-preparation46": "decision",
            "separate-preparation46-resume": "decision",
            "bounded-split46": "decision",
            "followup-split46": "decision",
            "free-web46": "decision",
            "retained-plan-resume": "decision",
        }.get(workflow_phase, workflow_phase)
        if manifest["purpose"] != purpose:
            raise ValueError("The launch phase does not match the workflow")
        if manifest["candidate_revision"] != os.environ.get("M13_CANDIDATE_REVISION"):
            raise ValueError("The launch candidate does not match the pinned workflow")
        statuses, stop_reason = execute_batch(
            args.root, launch, args.launch_sha256, policy, free_prefix=args.free_prefix
        )
        terminal = {
            "launch_sha256": args.launch_sha256,
            "trial_outcomes": statuses,
            "stop_reason": stop_reason,
            **(
                {"brave_attempts": 0}
                if workflow_phase == "free-web46"
                else {"brave_campaign": campaign_ledger("status")}
            ),
        }
    except Exception as error:
        if not private_terminal:
            raise
        record_followup_terminal(
            args.root,
            {
                "launch_sha256": args.launch_sha256,
                "error_type": type(error).__name__,
            },
        )
        raise SystemExit(
            "Follow-up qualification failed. See the encrypted receipt."
        ) from None
    else:
        if private_terminal:
            record_followup_terminal(args.root, terminal)
        else:
            sys.stdout.write(json.dumps(terminal) + "\n")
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
