"""Orchestrate frozen jobs on the approved runner without exposing review inputs."""

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
from pathlib import Path

from m13_capped_search_policy import (
    BOUNDED_SPLIT_PRIOR,
    FOLLOWUP_SPLIT_PRIOR,
    FREE_WEB_BACKEND_IMAGE,
    FREE_WEB_ENGINE,
    SEPARATE_PREPARATION_PRIOR,
    validate_search_plan,
)
from m13_live_docker import RESTRICTIONS, Window, docker
from m13_rehearse_live_routes import READY
from m13_trial_capsule import verified_component_entries, verified_entries

MODEL_METER = "scripts.run_m13_provider_meter"
SEARCH_METER = "scripts.m13_brave_meter"
WORKER_PORT = "8080"
FIXTURE_ABSENT_HOSTS = ("browser-svc:127.0.0.1", "portal-svc:127.0.0.1")
COLLECT = """
import json
import sys
from pathlib import Path

import httpx
from scripts.run_m13_deep_pair import run_pair

settings = json.load(sys.stdin)
with httpx.Client(
    base_url=settings["control_url"],
    headers={"Authorization": "Bearer " + settings["control_token"]},
    timeout=10, trust_env=False,
) as control, httpx.Client(
    base_url=settings["treatment_url"],
    headers={"Authorization": "Bearer " + settings["treatment_token"]},
    timeout=10, trust_env=False,
) as treatment:
    run_pair(Path("/proof"), settings["launch_sha"], settings["trial_id"], control, treatment)
"""


def open_arm(stack, options, leaf, terminal):
    arm = stack.enter_context(Window(options["prefix"], leaf, options["scratch"]))
    model_ledger, model_keeper = arm.seed_volume("model-ledger", options["meter"])
    search_ledger, search_keeper = arm.seed_volume("search-ledger", options["meter"])
    alternate = None
    if options.get("split_discovery") is True:
        alternate = (
            options.get("discovery_engine", "bing-rss")
            if leaf == "components"
            else options.get("serving_engine")
        )
    bing = alternate == "bing-rss"
    exa = alternate == "exa-mcp-lite"
    free_web = alternate == FREE_WEB_ENGINE
    if options.get("free_web", False) is not free_web:
        raise IsolationFailure("Yahoo search must match the sealed all-free launch")
    search_leaf = (
        "free-web" if free_web else "exa" if exa else "bing" if bing else "brave-meter"
    )
    arm.broker(
        "model-meter",
        options["meter"],
        MODEL_METER,
        {
            "GROKTOCRAWL_M13_PROVIDER_URL": options["provider_url"],
            "GROKTOCRAWL_M13_PROVIDER_KEY": options["provider_key"],
            "GROKTOCRAWL_M13_METER_KEY": arm.model_key,
        },
        (
            "serve",
            "--ledger",
            "/proof",
            "--bind-host",
            "0.0.0.0",
            "--port",
            "19101",
            "--model",
            options["incumbent"],
            "--model",
            options["verifier"],
            "--max-calls",
            str(options["model_max"][leaf]),
        ),
        model_ledger,
    )
    if free_web:
        backend = arm.start_yahoo(FREE_WEB_BACKEND_IMAGE)
        wait_services(options["candidate"], arm.egress, {backend: 8080})
        arm.broker(
            search_leaf,
            options["meter"],
            "scripts.m13_free_web_search",
            {},
            (
                "--ledger",
                "/proof",
                "--launch",
                options["launch_sha"],
                "--window",
                f"{options['trial_id']}:{leaf}",
                "--backend",
                backend,
            ),
            search_ledger,
            alternate_budget=options["alternate_budget_volume"],
        )
        verify_alternate_relay(arm, search_leaf, {"/proof", "/alternate-budget"})
    elif exa:
        arm.broker(
            search_leaf,
            options["meter"],
            "scripts.m13_exa_discovery",
            {},
            (
                "--ledger",
                "/proof",
                "--launch",
                options["launch_sha"],
                "--window",
                f"{options['trial_id']}:{leaf}",
            ),
            search_ledger,
            alternate_budget=options["alternate_budget_volume"],
        )
        verify_alternate_relay(arm, search_leaf, {"/proof", "/alternate-budget"})
    elif bing:
        arm.broker(
            search_leaf,
            options["meter"],
            "scripts.m13_bing_discovery",
            {},
            ("--ledger", "/proof", "--max-calls", str(options["search_max"][leaf])),
            search_ledger,
        )
        verify_bing_relay(arm, search_leaf)
    else:
        arm.broker(
            search_leaf,
            options["meter"],
            SEARCH_METER,
            {
                "GROKTOCRAWL_M13_BRAVE_KEY": options["brave_key"],
                "GROKTOCRAWL_M13_BRAVE_METER_KEY": arm.search_key,
            },
            (
                "serve",
                "--ledger",
                "/proof",
                "--bind-host",
                "0.0.0.0",
                "--port",
                "19102",
                "--max-calls",
                str(options["search_max"][leaf]),
                *(
                    ("--decision-retry", options["decision_retry_manifest"])
                    if options.get("decision_retry_manifest")
                    else ()
                ),
            ),
            search_ledger,
        )
    stack.callback(
        seal_meter_windows, arm, terminal, model_keeper, search_keeper, search_leaf
    )
    settings = (
        arm.acquisition(None, free_web=True)
        if free_web
        else arm.acquisition(options["search_config"], exa=True)
        if exa
        else arm.acquisition(options["search_config"], bing=bing)
    )
    settings.update(
        {
            "LLM_MODEL": options["incumbent"],
            "AGENT_MAX_SEARCHES_PER_REQUEST": str(options["total_searches"]),
            # Both arms use disposable job and scrape stores. External research
            # embeddings and output destinations are unavailable in this topology.
            "SEMANTIC_URL": "http://127.0.0.1:9",
            "QDRANT_URL": "http://127.0.0.1:9",
        }
    )
    wait_services(
        options["candidate"],
        arm.private,
        {
            arm.name("store"): 6379,
            arm.name("model-meter"): 19101,
            **(
                {arm.name(search_leaf): 8080}
                if alternate in {"bing-rss", "exa-mcp-lite", FREE_WEB_ENGINE}
                else {arm.name("brave-meter"): 19102, arm.name("search"): 8080}
            ),
            arm.name("scraper"): 8001,
        },
    )
    return arm, settings


def wait_services(image, network, targets):
    args = tuple(
        value for service, port in targets.items() for value in (service, str(port))
    )
    docker(
        "run",
        "--rm",
        "--network",
        network,
        *RESTRICTIONS,
        "--entrypoint",
        "python",
        image,
        "-c",
        READY,
        *args,
    )


def verify_bing_relay(arm, leaf):
    verify_alternate_relay(arm, leaf, {"/proof"})


def verify_alternate_relay(arm, leaf, destinations):
    (relay,) = json.loads(docker("inspect", arm.name(leaf)))
    if (
        set(relay["NetworkSettings"]["Networks"]) != {arm.private, arm.egress}
        or relay["HostConfig"]["PortBindings"]
        or {mount["Destination"] for mount in relay["Mounts"]} != destinations
        or any(
            "BRAVE" in setting.split("=", 1)[0] for setting in relay["Config"]["Env"]
        )
        or docker("ps", "-aq", "--filter", f"name=^/{arm.name('brave-meter')}$").strip()
    ):
        raise IsolationFailure("Alternate discovery is not isolated from Brave")


def seal_meter_windows(arm, target, model_keeper, search_keeper, search_leaf):
    target.mkdir(mode=0o700, exist_ok=False)
    for name, leaf, keeper in (
        ("model", "model-meter", model_keeper),
        ("search", search_leaf, search_keeper),
    ):
        docker("stop", "--time", "15", arm.name(leaf))
        destination = target / name
        destination.mkdir(mode=0o700)
        docker("cp", f"{keeper}:/proof/.", str(destination))
        for receipt in destination.iterdir():
            if not re.fullmatch(r"[a-f0-9]{32}(?:\.intent)?\.json", receipt.name):
                raise RuntimeError("Unexpected file in disposable meter ledger")
            receipt.chmod(0o600)


class IsolationFailure(RuntimeError):  # noqa: N818
    """The benchmark must stop before dispatching another held-out case."""


def verify_worker(arm, worker):
    raw = docker("inspect", worker)
    (result,) = json.loads(raw)
    if (
        set(result["NetworkSettings"]["Networks"]) != {arm.private}
        or result["HostConfig"]["PortBindings"]
    ):
        raise IsolationFailure(
            "Benchmark worker admitted an undeclared network or published port"
        )
    if any(
        mount["Type"] != "volume" or mount["Destination"] != "/proof"
        for mount in result["Mounts"]
    ):
        raise IsolationFailure("Benchmark worker mounted an undeclared path")
    settings = dict(
        item.split("=", 1) for item in result["Config"]["Env"] if "=" in item
    )
    if settings.get("GROKTOCRAWL_OUTPUTS_JSON") or settings.get("WEBHOOK_SECRET"):
        raise IsolationFailure("Benchmark worker enabled a production publication sink")


def shadow_settings(options, arm, settings):
    return {
        **settings,
        "GROKTOCRAWL_SHADOW_BASELINE_URL": settings["LLM_BASE_URL"],
        "GROKTOCRAWL_SHADOW_BASELINE_MODEL": options["incumbent"],
        "GROKTOCRAWL_SHADOW_BASELINE_KEY": arm.model_key,
        "GROKTOCRAWL_SHADOW_PLANNER_URL": settings["LLM_BASE_URL"],
        "GROKTOCRAWL_SHADOW_PLANNER_MODEL": options["incumbent"],
        "GROKTOCRAWL_SHADOW_PLANNER_KEY": arm.model_key,
        "GROKTOCRAWL_SHADOW_PLANNER_RESPONSE_FORMAT": options.get(
            "planner_response_format", "json_object"
        ),
        "GROKTOCRAWL_SHADOW_VERIFIER_URL": settings["LLM_BASE_URL"],
        "GROKTOCRAWL_SHADOW_VERIFIER_MODEL": options["verifier"],
        "GROKTOCRAWL_SHADOW_VERIFIER_KEY": arm.model_key,
        "GROKTOCRAWL_SHADOW_VERIFIER_ROUTE": "frozen-independent-route",
        "GROKTOCRAWL_SHADOW_VERIFIER_RESOLVED_MODEL": options["resolved_verifier"],
        "GROKTOCRAWL_SHADOW_VERIFIER_RESPONSE_FORMAT": options.get(
            "verifier_response_format", "json_object"
        ),
        "GROKTOCRAWL_SHADOW_SEARCH_URL": settings["SEARXNG_URL"],
        "GROKTOCRAWL_SHADOW_SCRAPER_URL": settings["SCRAPER_URL"],
    }


def isolate_allocation(arm, image, raw_input, leaf):
    volume, keeper = arm.seed_volume(
        leaf,
        image,
        inputs=(
            (raw_input / "launch.json", "launch.json"),
            (raw_input / "cases", "cases"),
        ),
    )
    docker("exec", keeper, "mkdir", "-m", "0700", "/proof/receipts")
    return f"type=volume,source={volume},target=/proof", keeper


def collect_pair(options, control, treatment, allocation, output):
    mount, keeper = isolate_allocation(
        control, options["candidate"], allocation, "collector"
    )
    collector = control.reserve_container("paired-collector")
    try:
        docker(
            "run",
            "-d",
            "--name",
            collector,
            "--network",
            control.private,
            *RESTRICTIONS,
            "--sysctl",
            "net.ipv4.ip_forward=0",
            "--mount",
            mount,
            "--entrypoint",
            "sleep",
            options["candidate"],
            "infinity",
        )
        docker("network", "connect", treatment.private, collector)
        if (
            docker("exec", collector, "cat", "/proc/sys/net/ipv4/ip_forward").strip()
            != b"0"
        ):
            raise IsolationFailure("Trusted collector cannot forward between arms")
        try:
            docker(
                "exec",
                "-i",
                collector,
                "python",
                "-c",
                COLLECT,
                stdin=json.dumps(
                    {
                        "control_url": f"http://{control.name('worker')}:{WORKER_PORT}",
                        "treatment_url": f"http://{treatment.name('worker')}:{WORKER_PORT}",
                        "control_token": control.api_key,
                        "treatment_token": treatment.api_key,
                        "launch_sha": options["launch_sha"],
                        "trial_id": options["trial_id"],
                    }
                ).encode(),
                timeout=2 * (options["deadline_ms"] / 1000) + 45,
            )
        finally:
            docker("cp", f"{keeper}:/proof/receipts/.", str(output))
    finally:
        control.remove_if_present(collector)


def run_combined(options, allocation, root):
    meter = root / "meter"
    meter.mkdir(mode=0o700)
    evidence = root / "receipts"
    evidence.mkdir(mode=0o700)
    with contextlib.ExitStack() as stack:
        control, control_env = open_arm(stack, options, "control", meter / "control")
        treatment, treatment_env = open_arm(
            stack, options, "treatment", meter / "treatment"
        )
        control_env["GROKTOCRAWL_REVISION"] = options["baseline_revision"]
        control.create_worker(
            "worker", options["baseline"], control_env, hosts=FIXTURE_ABSENT_HOSTS
        )
        mount, keeper = isolate_allocation(
            treatment, options["candidate"], allocation, "private-launch"
        )
        treatment.create_worker(
            "worker",
            options["candidate"],
            shadow_settings(options, treatment, treatment_env),
            args=(
                "python",
                "-m",
                "scripts.serve_m13_candidate",
                "--image",
                "--bind-host",
                "0.0.0.0",
                "--port",
                WORKER_PORT,
                "--launch-dir",
                "/proof",
                "--launch-sha256",
                options["launch_sha"],
                "--trial",
                options["trial_id"],
            ),
            mounts=(mount,),
            hosts=FIXTURE_ABSENT_HOSTS,
        )
        for arm in (control, treatment):
            verify_worker(arm, arm.name("worker"))
            wait_services(options["candidate"], arm.private, {arm.name("worker"): 8080})
        try:
            collect_pair(options, control, treatment, allocation, evidence)
        finally:
            docker("cp", f"{keeper}:/proof/receipts/.", str(evidence))


def check_development_component_receipts(receipts, trial_id):
    assessments = {}
    for path in receipts.glob("*.json"):
        blob = json.loads(path.read_bytes())
        result = blob.get("result")
        if blob.get("schema_version") != "claim-shadow-bundle/1" or not isinstance(
            result, dict
        ):
            continue
        rows = result.get("assessments") or []
        if not rows:
            continue
        arm = result.get("arm")
        if arm in assessments:
            raise ValueError("Duplicate completed development component record")
        if result.get("outcome") != "complete" or any(
            item.get("attempt", {}).get("status") != "assessed" for item in rows
        ):
            raise ValueError("Development component has unassessed claims")
        assessments[arm] = blob
    if set(assessments) != {"fixed_packet", "ordinary_followup", "targeted_followup"}:
        raise ValueError("Missing development component assessments")

    ordinary = assessments["ordinary_followup"]
    targeted = assessments["targeted_followup"]
    for arm in (ordinary, targeted):
        if (
            not arm["result"]["used_shared_plan"]
            or arm["job"]["budget"]["search_queries"] != 1
            or arm["result"]["followup"]["queries_started"] > 1
        ):
            raise ValueError(
                "A development discovery arm violated its shared plan or cap"
            )
    if ordinary["job"]["baseline_captures"] != targeted["job"]["baseline_captures"]:
        raise ValueError(
            "Development discovery arms used different first-pass captures"
        )
    if ordinary["result"]["plan"] != targeted["result"]["plan"]:
        raise ValueError("Development discovery arms used different claim plans")
    fixed = assessments["fixed_packet"]["result"]["assessments"]
    control = json.loads(
        (receipts / f"fixed-control-{trial_id}" / "control.json").read_bytes()
    )
    treatment_digests = [item["attempt"]["input_digest"] for item in fixed]
    if (
        control.get("outcome") != "complete"
        or control.get("packet_digests") != treatment_digests
    ):
        raise ValueError("Development fixed-packet arms did not assess the same input")


def run_components(options, allocation, root, trial, *, retained_preparation=None):
    component_image = options.get("component_candidate", options["candidate"])
    shared_receipt = None
    if options["reuse_combined_first_pass"]:
        shared = (
            root / "receipts" / f"combined-{options['trial_id']}" / "component-baseline"
        )
        if shared.is_symlink() or not shared.is_dir():
            raise ValueError("Retained first-pass receipt is unavailable")
        receipts = list(shared.iterdir())
        if len(receipts) != 1 or receipts[0].is_symlink() or not receipts[0].is_file():
            raise ValueError("Expected one private first-pass receipt")
        if not re.fullmatch(r"[0-9a-f]{64}\.json", receipts[0].name):
            raise ValueError("Invalid first-pass receipt name")
        shared_receipt = receipts[0]
    with contextlib.ExitStack() as stack:
        arm, settings = open_arm(stack, options, "components", root / "component-meter")
        mount, keeper = isolate_allocation(arm, component_image, allocation, "launch")
        component_dir = allocation / "component-proposals"
        if component_dir.is_dir():
            docker("cp", str(component_dir), f"{keeper}:/proof/")
        if shared_receipt is not None:
            docker("cp", str(shared_receipt), f"{keeper}:/proof/receipts/")
        if retained_preparation is not None:
            docker("cp", str(retained_preparation), f"{keeper}:/proof/receipts/")
        worker = arm.create_worker(
            "worker",
            component_image,
            shadow_settings(options, arm, settings),
            args=("sleep", "infinity"),
            mounts=(mount,),
        )
        verify_worker(arm, worker)
        sequence = [(1, None)]
        if retained_preparation is None:
            sequence.append((2, "--prepare-fixed"))
        order = (
            ("--fixed-control", None)
            if trial["commands"][1]["fixed_control_first"]
            else (None, "--fixed-control")
        )
        sequence.extend((2, flag) for flag in order)
        sequence.extend(((3, None), (4, None)))
        try:
            for step, flag in sequence:
                args = (
                    "exec",
                    worker,
                    "python",
                    "-m",
                    "scripts.run_m13_claim_shadow",
                    "--image",
                    "--launch-dir",
                    "/proof",
                    "--launch-sha256",
                    options["launch_sha"],
                    "--trial",
                    options["trial_id"],
                    "--step",
                    str(step),
                )
                outcome = docker(
                    *args,
                    *((flag,) if flag else ()),
                    timeout=options["deadline_ms"] / 1000 + 30,
                )
                if (
                    options["calibration"]
                    and outcome.strip() != b"Shadow trial recorded (complete)."
                ):
                    raise RuntimeError("Development component did not complete")
        finally:
            docker("cp", f"{keeper}:/proof/receipts/.", str(root / "receipts"))
        if options["calibration"]:
            check_development_component_receipts(root / "receipts", options["trial_id"])


def execute(
    launch,
    digest,
    trial_id,
    root,
    policy,
    *,
    retained_preparation=None,
    recover_components=False,
):
    manifest_bytes = (launch / "launch.json").read_bytes()
    entries = verified_entries(manifest_bytes, digest)
    component_entries = verified_component_entries(manifest_bytes, digest)
    if not re.fullmatch(r"m13-[0-9a-f]{12}-[0-9]{2}", trial_id):
        raise ValueError("Invalid trial identifier")
    expected_path = f"cases/{trial_id}.json"
    if expected_path not in entries:
        raise ValueError("Trial is outside the admitted launch")
    (trial,) = (
        row
        for row in json.loads(manifest_bytes)["trials"]
        if row["allocation_path"] == expected_path
    )
    raw = (launch / expected_path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != entries[expected_path]:
        raise ValueError("Trial allocation changed")
    params = json.loads(raw)
    serving_engine = None
    free_web = policy.get("free_web", False)
    if free_web and not policy.get("paired_route"):
        raise ValueError("A free launch requires matched serving pairs")
    if policy.get("paired_route"):
        separate_components = policy.get("separate_components", False)
        bounded_split = policy.get("bounded_split", False)
        followup_split = policy.get("followup_split", False)
        prior = (
            0
            if free_web
            else FOLLOWUP_SPLIT_PRIOR
            if followup_split
            else BOUNDED_SPLIT_PRIOR
            if bounded_split
            else SEPARATE_PREPARATION_PRIOR
            if separate_components
            else 345
        )
        validate_search_plan(
            launch,
            digest,
            policy["search_max"],
            prior,
            require_reuse=not separate_components,
            split_discovery=True,
            paired_route=True,
            frozen_components=policy.get("frozen_components", False),
            separate_components=separate_components,
            bounded_split=bounded_split,
            followup_split=followup_split,
            free_web=free_web,
        )
        overlay = json.loads(manifest_bytes)["qualification_route_overlay"]
        serving_engine = (
            overlay["serving_engine"]
            if free_web
            else overlay["alternate_serving_engine"]
            if expected_path in overlay["alternate_allocation_paths"]
            else "brave"
        )
    if recover_components:
        if (
            not free_web
            or retained_preparation is not None
            or not (root / "prior-component-attempt" / "recovery-intent.json").is_file()
            or (root / "component-meter").exists()
        ):
            raise ValueError(
                "A component recovery requires its authenticated retained trial"
            )
    elif retained_preparation is None:
        root.mkdir(mode=0o700, exist_ok=False)
    elif retained_preparation.parent != root / "receipts":
        raise ValueError("Retained preparation belongs to a different trial")
    private = root / "private-input"
    (private / "cases").mkdir(mode=0o700, parents=True)
    (private / "launch.json").write_bytes(manifest_bytes)
    (private / expected_path).write_bytes(raw)
    component_path = expected_path.replace("cases/", "component-proposals/", 1)
    if component_entries:
        body = (launch / component_path).read_bytes()
        if hashlib.sha256(body).hexdigest() != component_entries[component_path]:
            raise ValueError("Trial component proposal changed")
        (private / "component-proposals").mkdir(mode=0o700)
        (private / component_path).write_bytes(body)
    options = {
        **policy,
        "serving_engine": serving_engine,
        "prefix": f"m13-live-{os.environ['GITHUB_RUN_ID']}-{trial_id}",
        "scratch": root,
        "candidate": os.environ["M13_CANDIDATE_IMAGE"],
        "baseline": os.environ["BASE_IMAGE"],
        "meter": os.environ["M13_METER_IMAGE"],
        "provider_url": os.environ["M13_MODEL_BASE"],
        "provider_key": os.environ["M13_MODEL_KEY"],
        "incumbent": os.environ["M13_MODEL_ALIAS"],
        "verifier": os.environ["M13_VERIFIER_ALIAS"],
        "resolved_verifier": os.environ["M13_VERIFIER_RESOLVED"],
        **({} if free_web else {"brave_key": os.environ["M13_BRAVE_KEY"]}),
        "calibration": json.loads(manifest_bytes)["purpose"] == "calibration",
        "launch_sha": digest,
        "trial_id": trial_id,
        "total_searches": params["total_searches"],
        "reuse_combined_first_pass": params.get("reuse_combined_first_pass", False),
        "deadline_ms": params["deadline_ms"],
    }
    try:
        if retained_preparation is None and not recover_components:
            run_combined(options, private, root)
        run_components(
            options, private, root, trial, retained_preparation=retained_preparation
        )
    finally:
        shutil.rmtree(private)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launch", type=Path, required=True)
    parser.add_argument("--launch-sha256", required=True)
    parser.add_argument("--trial", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--policy", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    policy = json.loads(args.policy.read_bytes())
    execute(args.launch, args.launch_sha256, args.trial, args.output, policy)


if __name__ == "__main__":
    main()
