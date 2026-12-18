import hashlib
import json
import logging
import stat
import subprocess
import sys

import httpx
import pytest
from agent.research.claim_baseline import BaselineAllocation, BaselinePreparation
from pydantic import ValidationError

from scripts import run_m13_claim_shadow
from scripts.prepare_m13_work_order import materialize, read_launch_step
from scripts.run_m13_deep_pair import RequestFields, _measure, run_pair


@pytest.fixture
def order():
    return {
        "schema_version": "m13-shadow-work-order/1",
        "purpose": "calibration",
        "scope_id": "fixture",
        "policy_version": "fixture-v1",
        "baseline_revision": "a" * 40,
        "candidate_revision": "b" * 40,
        "source_cutoff": "2026-11-01T00:00:00Z",
        "isolation_receipt_digest": "c" * 64,
        "total_searches": 4,
        "total_credits": 3,
        "deadline_ms": 4000,
        "followup": {
            "search_queries": 2,
            "fetch_attempts": 2,
            "scrape_credits": 2,
            "model_attempts": 2,
            "elapsed_ms": 2000,
        },
        "cases": [
            {
                "case_id": "m13-000000000001",
                "question": "What changed?",
                "repetitions": 2,
            },
            {"case_id": "m13-000000000002", "question": "When?", "repetitions": 1},
        ],
    }


def encoded(order):
    return json.dumps(order).encode()


def test_materializes_reproducible_private_prompt_only_trials(order, tmp_path):
    raw = encoded(order)
    directory = tmp_path / "run"
    manifest = materialize(raw, directory)
    matching = tmp_path / "matching"
    assert materialize(raw, matching) == manifest
    assert [
        trial["commands"][1]["fixed_control_first"] for trial in manifest["trials"]
    ] == [
        True,
        False,
        True,
    ]
    assert manifest["work_order_sha256"] == hashlib.sha256(raw).hexdigest()
    assert (directory / "launch.json").read_bytes() == (
        matching / "launch.json"
    ).read_bytes()
    assert len({trial["research_id"] for trial in manifest["trials"]}) == 3
    expected_orders = [
        ["ordinary_followup", "targeted_followup"],
        ["targeted_followup", "ordinary_followup"],
        ["ordinary_followup", "targeted_followup"],
    ]
    for trial, discovery in zip(manifest["trials"], expected_orders, strict=True):
        allocation_path = directory / trial["allocation_path"]
        data = allocation_path.read_bytes()
        assert trial["allocation_sha256"] == hashlib.sha256(data).hexdigest()
        assert stat.S_IMODE(allocation_path.stat().st_mode) == 0o600
        assert "preparation_search_limit" not in json.loads(data)
        allocation = BaselineAllocation.model_validate_json(data)
        assert allocation.research_id == trial["research_id"]
        assert [cmd["mode"] for cmd in trial["commands"]] == [
            "prepare_baseline",
            "fixed_packet",
            *discovery,
        ]
        assert [cmd.get("reuse_plan_from") for cmd in trial["commands"]] == [
            None,
            None,
            "fixed_packet",
            "fixed_packet",
        ]
    assert stat.S_IMODE((directory / "receipts").stat().st_mode) == 0o700
    with pytest.raises(FileExistsError):
        materialize(raw, directory)


def test_seals_component_preparation_limit_in_every_allocation(order, tmp_path):
    order["preparation_search_limit"] = 2
    directory = tmp_path / "run"
    manifest = materialize(encoded(order), directory)
    for trial in manifest["trials"]:
        data = (directory / trial["allocation_path"]).read_bytes()
        allocation = BaselineAllocation.model_validate_json(data)
        assert allocation.preparation_search_limit == 2
        assert allocation.total_searches == 4
        assert allocation.followup.search_queries == 2
        assert hashlib.sha256(data).hexdigest() == trial["allocation_sha256"]
        with pytest.raises(ValidationError, match="preserve the follow-up allowance"):
            BaselineAllocation.model_validate(
                json.loads(data) | {"preparation_search_limit": 3}
            )


def test_seals_combined_first_pass_reuse_without_a_preparation_search(order, tmp_path):
    order["reuse_combined_first_pass"] = True
    order["reuse_combined_claim_plan"] = True
    directory = tmp_path / "reuse"
    manifest = materialize(encoded(order), directory)
    for trial in manifest["trials"]:
        data = (directory / trial["allocation_path"]).read_bytes()
        allocation = BaselineAllocation.model_validate_json(data)
        assert allocation.reuse_combined_first_pass
        assert allocation.reuse_combined_claim_plan
        assert allocation.preparation_search_limit is None
        assert hashlib.sha256(data).hexdigest() == trial["allocation_sha256"]
    with pytest.raises(ValidationError, match="no separate preparation search"):
        materialize(
            encoded(order | {"preparation_search_limit": 1}), tmp_path / "conflict"
        )


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"purpose": "decision"}, "frozen reference digest"),
        ({"purpose": "draft"}, "calibration"),
        ({"total_searches": 1}, "follow-up allowance"),
        (
            {"reuse_combined_claim_plan": True},
            "claim-plan reuse requires combined first-pass reuse",
        ),
        ({"preparation_search_limit": 3}, "preserve the follow-up allowance"),
        ({"source_cutoff": "2026-11-01T00:00:00"}, "timezone"),
    ],
)
def test_refuses_invalid_order_before_creating_custody(
    order, tmp_path, changes, message
):
    directory = tmp_path / "run"
    with pytest.raises(ValidationError, match=message):
        materialize(encoded(order | changes), directory)
    assert not directory.exists()


def test_refuses_reference_labels_and_repeated_case_ids(order, tmp_path):
    case = order["cases"][0]
    order["cases"] = [case | {"expected_verdict": "contradicted"}]
    with pytest.raises(ValidationError, match="expected_verdict"):
        materialize(encoded(order), tmp_path / "labeled")
    order["cases"] = [case, case]
    with pytest.raises(ValidationError, match="case identities must be unique"):
        materialize(encoded(order), tmp_path / "duplicate")


def test_reader_binds_manifest_revision_and_allocation_bytes(order, tmp_path):
    directory = tmp_path / "run"
    materialize(encoded(order), directory)
    manifest_digest = hashlib.sha256(
        (directory / "launch.json").read_bytes()
    ).hexdigest()
    accepted = {
        "manifest_sha256": manifest_digest,
        "candidate_revision": order["candidate_revision"],
        "trial_id": "m13-000000000001-02",
        "step_number": 3,
    }
    data, step = read_launch_step(directory, **accepted)
    assert step.mode == "targeted_followup"
    assert step.reuse_plan_from == "fixed_packet"
    assert BaselineAllocation.model_validate_json(data).objective == "What changed?"
    for change, message in [
        ({"manifest_sha256": "a" * 64}, "approved bytes"),
        ({"candidate_revision": "c" * 40}, "approved candidate revision"),
        ({"trial_id": "../prompt"}, "unknown trial identity"),
        ({"trial_id": "m13-000000000003-01"}, "missing or duplicated"),
        ({"step_number": 0}, "range 1..4"),
    ]:
        with pytest.raises(ValueError, match=message):
            read_launch_step(directory, **(accepted | change))
    (directory / "cases" / "m13-000000000001-02.json").write_bytes(data + b" ")
    with pytest.raises(ValueError, match="allocation differs"):
        read_launch_step(directory, **accepted)


def test_cli_checks_candidate_and_reserves_one_private_dispatch(
    order, tmp_path, monkeypatch, capsys
):
    for name in (
        "httpx",
        "httpcore",
        "agent.llm",
        "agent.research.discovery",
        "agent.scraper_client",
        "agent.searxng_client",
    ):
        logger = logging.getLogger(name)
        monkeypatch.setattr(logger, "disabled", logger.disabled)
    checkout = tmp_path / "candidate"
    checkout.mkdir()

    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=checkout, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init")
    tracked = checkout / "tracked"
    tracked.write_text("candidate")
    git("add", "tracked")
    git(
        "-c",
        "user.email=fixture@example.invalid",
        "-c",
        "user.name=Fixture",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "core.hooksPath=/dev/null",
        "commit",
        "-m",
        "fixture",
    )
    order["candidate_revision"] = git("rev-parse", "HEAD")
    directory = tmp_path / "run"
    materialize(encoded(order), directory)
    manifest_digest = hashlib.sha256(
        (directory / "launch.json").read_bytes()
    ).hexdigest()
    monkeypatch.setattr(run_m13_claim_shadow, "ROOT", checkout)
    for name in ("BASELINE_URL", "SEARCH_URL", "SCRAPER_URL"):
        monkeypatch.setenv(f"GROKTOCRAWL_SHADOW_{name}", "http://fixture.invalid")
    monkeypatch.setenv("GROKTOCRAWL_SHADOW_BASELINE_MODEL", "fixture")
    expected_argv = [
        "run_m13_claim_shadow.py",
        "--launch-dir",
        str(directory),
        "--launch-sha256",
        manifest_digest,
        "--trial",
        "m13-000000000001-01",
        "--step",
        "1",
    ]
    monkeypatch.setattr(sys, "argv", expected_argv)
    observed = []

    async def baseline(allocation, providers):
        observed.append((allocation.objective, providers.llm_model))
        return BaselinePreparation(
            allocation=allocation, outcome="unavailable", elapsed_ms=1
        )

    monkeypatch.setattr(run_m13_claim_shadow, "prepare_shadow_baseline", baseline)
    tracked.write_text("unexpected candidate change")
    assert run_m13_claim_shadow.main() == 2
    assert not observed
    git("restore", "tracked")
    assert run_m13_claim_shadow.main() == 0
    assert "unavailable" in capsys.readouterr().out
    assert run_m13_claim_shadow.main() == 2
    assert observed == [("What changed?", "fixture")]
    assert len(list((directory / "receipts").iterdir())) == 2
    monkeypatch.setattr(sys, "argv", [*expected_argv, "--receipt-dir", str(tmp_path)])
    with pytest.raises(SystemExit, match="2"):
        run_m13_claim_shadow.main()


@pytest.mark.parametrize(
    "trial_id, first_arm",
    [
        ("m13-000000000001-01", "control"),
        ("m13-000000000001-02", "treatment"),
    ],
)
def test_deep_pair_binds_revisions_and_times_terminal_jobs(
    order, tmp_path, trial_id, first_arm
):
    directory = tmp_path / "deep"
    materialize(encoded(order), directory)
    digest = hashlib.sha256((directory / "launch.json").read_bytes()).hexdigest()
    submitted = []
    request_ids = {
        "control": "21ba7188-4f80-4d7a-9267-943703017d9c",
        "treatment": "55ea8285-e217-4cc1-87bd-83837423be82",
    }
    routes = {
        "control": order["baseline_revision"],
        "treatment": order["candidate_revision"],
    }

    def handler(request):
        arm = request.url.host
        if request.url.path == "/health":
            return httpx.Response(200, json={"runtime": {"revision": routes[arm]}})
        if request.method == "POST":
            assert request.url.path == "/v2/agent"
            assert json.loads(request.content) == {
                "prompt": "What changed?",
                "search_type": "deep",
                "stream": False,
                "force_fresh": True,
                "max_credits": order["total_credits"],
            }
            submitted.append(arm)
            return httpx.Response(200, json={"success": True, "id": request_ids[arm]})
        assert request.url.path == f"/v2/agent/{request_ids[arm]}"
        return httpx.Response(
            200, json={"status": "completed", "data": {"result": arm}}
        )

    transport = httpx.MockTransport(handler)
    with (
        httpx.Client(base_url="http://control", transport=transport) as control,
        httpx.Client(base_url="http://treatment", transport=transport) as treatment,
    ):
        routes["treatment"] = "e" * 40
        with pytest.raises(ValueError, match="allocated revision"):
            run_pair(directory, digest, trial_id, control, treatment)
        assert submitted == []
        routes["treatment"] = order["candidate_revision"]
        run_pair(directory, digest, trial_id, control, treatment)
        with pytest.raises(FileExistsError):
            run_pair(directory, digest, trial_id, control, treatment)

    assert len(submitted) == 2 and submitted[0] == first_arm
    results = directory / "receipts" / f"deep-{trial_id}"
    assert json.loads((results / "assignment.json").read_bytes())["order"] == submitted
    assert (results / "verified.json").exists()
    for arm, job_id in request_ids.items():
        receipt = results / f"{arm}.json"
        record = json.loads(receipt.read_bytes())
        assert record["job_id"] == job_id
        assert record["elapsed_ms"] >= 0
        assert record["terminal_response"]["data"]["result"] == arm
        assert stat.S_IMODE(receipt.stat().st_mode) == 0o600


def test_deep_pair_records_missing_admission_without_a_second_dispatch(order, tmp_path):
    directory = tmp_path / "failures"
    materialize(encoded(order), directory)
    digest = hashlib.sha256((directory / "launch.json").read_bytes()).hexdigest()
    requests = []

    def handler(revision, request):
        requests.append((revision, request.method, request.url.path))
        if request.url.path == "/health":
            return httpx.Response(200, json={"runtime": {"revision": revision}})
        if revision == order["baseline_revision"]:
            raise httpx.ReadTimeout("simulated unknown POST outcome", request=request)
        assert request.method == "POST"
        return httpx.Response(503, json={"success": False})

    with (
        httpx.Client(
            base_url="http://control",
            transport=httpx.MockTransport(
                lambda request: handler(order["baseline_revision"], request)
            ),
        ) as control,
        httpx.Client(
            base_url="http://treatment",
            transport=httpx.MockTransport(
                lambda request: handler(order["candidate_revision"], request)
            ),
        ) as treatment,
    ):
        run_pair(directory, digest, "m13-000000000001-01", control, treatment)
    assert [path for _, method, path in requests if method == "POST"] == [
        "/v2/agent",
        "/v2/agent",
    ]
    folder = directory / "receipts" / "deep-m13-000000000001-01"
    assert json.loads((folder / "control.json").read_bytes())["status"] == "deadline"
    assert (
        json.loads((folder / "treatment.json").read_bytes())["status"]
        == "submission_unconfirmed"
    )


@pytest.mark.parametrize("observed", ["cancelled", "completed", "processing", None])
def test_deep_pair_settles_admitted_timeout_for_accounting(tmp_path, observed):
    job_id = "21ba7188-4f80-4d7a-9267-943703017d9c"
    requests = []

    def handler(request):
        requests.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(200, json={"success": True, "id": job_id})
        if request.method == "DELETE":
            if observed == "completed":
                return httpx.Response(404, json={"detail": "already completed"})
            if observed in ("processing", None):
                raise httpx.ReadTimeout("ambiguous cancellation", request=request)
            return httpx.Response(200, json={"success": True})
        if len(requests) == 2 or observed is None:
            raise httpx.ReadTimeout("no status response", request=request)
        return httpx.Response(
            200, json={"status": observed, "data": {"result": "late report"}}
        )

    with httpx.Client(
        base_url="http://control", transport=httpx.MockTransport(handler)
    ) as control:
        _measure(
            control,
            tmp_path,
            "control",
            RequestFields(objective="Fixture", total_credits=7, deadline_ms=1000),
        )

    assert requests == [
        ("POST", "/v2/agent"),
        ("GET", f"/v2/agent/{job_id}"),
        ("DELETE", f"/v2/agent/{job_id}"),
        ("GET", f"/v2/agent/{job_id}"),
    ]
    receipt = json.loads((tmp_path / "control.json").read_bytes())
    assert receipt["status"] == "deadline"
    assert receipt["terminal_response"] is None
    assert receipt.get("accounting_terminal_status") == (
        observed if observed in ("cancelled", "completed") else None
    )


def test_container_candidate_requires_embedded_revision(order, tmp_path, monkeypatch):
    from scripts import serve_m13_candidate

    directory = tmp_path / "container"
    materialize(encoded(order), directory)
    digest = hashlib.sha256((directory / "launch.json").read_bytes()).hexdigest()
    monkeypatch.setenv("API_KEY", "disposable-api-fixture")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "serve_m13_candidate.py",
            "--image",
            "--launch-dir",
            str(directory),
            "--launch-sha256",
            digest,
            "--trial",
            "m13-000000000001-01",
            "--port",
            "19080",
            "--bind-host",
            "0.0.0.0",
        ],
    )
    monkeypatch.delenv("GROKTOCRAWL_REVISION", raising=False)
    with pytest.raises(SystemExit, match="2"):
        serve_m13_candidate.main()

    # Once a revision is present, the approved manifest must still match it.
    monkeypatch.setenv("GROKTOCRAWL_REVISION", order["baseline_revision"])
    with pytest.raises(ValueError, match="approved candidate revision"):
        serve_m13_candidate.main()


def test_frozen_component_proposal_is_sealed_and_absent_from_combined_input(
    order, tmp_path
):
    from scripts.prepare_m13_work_order import read_component_proposal

    proposal = {
        "claim": "The release is generally available.",
        "relevance": "Adoption depends on availability.",
        "alternatives": ["The release is limited to invited users."],
        "disconfirming_or_narrowing_evidence": "Release notes describing the scope.",
        "obligation": {
            "authority": "Publisher documentation",
            "temporal_scope": "Current release",
            "applicability": "All users",
            "independence": "Distinct source origin",
        },
    }
    order["reuse_combined_first_pass"] = True
    for case in order["cases"]:
        case["component_proposal"] = proposal
    directory = tmp_path / "sealed"
    manifest = materialize(encoded(order), directory)
    manifest_sha = hashlib.sha256((directory / "launch.json").read_bytes()).hexdigest()
    trial = manifest["trials"][0]
    raw, digest = read_component_proposal(
        directory,
        manifest_sha256=manifest_sha,
        candidate_revision=order["candidate_revision"],
        trial_id="m13-000000000001-01",
    )
    assert json.loads(raw) == proposal
    assert hashlib.sha256(raw).hexdigest() == digest
    assert proposal["claim"] not in (directory / trial["allocation_path"]).read_text()
    assert proposal["claim"] not in (directory / "launch.json").read_text()
    proposal_path = directory / trial["component_proposal_path"]
    proposal_path.parent.chmod(0o755)
    with pytest.raises(ValueError, match="directory must be private"):
        read_component_proposal(
            directory,
            manifest_sha256=manifest_sha,
            candidate_revision=order["candidate_revision"],
            trial_id="m13-000000000001-01",
        )
    proposal_path.parent.chmod(0o700)
    proposal_path.chmod(0o644)
    with pytest.raises(ValueError, match="private owned regular file"):
        read_component_proposal(
            directory,
            manifest_sha256=manifest_sha,
            candidate_revision=order["candidate_revision"],
            trial_id="m13-000000000001-01",
        )
    proposal_path.chmod(0o600)
    proposal_path.write_bytes(raw + b" ")
    with pytest.raises(ValueError, match="approved bytes"):
        read_component_proposal(
            directory,
            manifest_sha256=manifest_sha,
            candidate_revision=order["candidate_revision"],
            trial_id="m13-000000000001-01",
        )
    order["cases"][0]["component_proposal"]["expected_verdict"] = "supported"
    with pytest.raises(ValidationError):
        materialize(encoded(order), tmp_path / "labeled-component")


def test_frozen_component_proposals_require_complete_independent_allocation(
    order, tmp_path
):
    proposal = {
        "claim": "The service is available.",
        "relevance": "Availability affects use.",
        "alternatives": [],
        "disconfirming_or_narrowing_evidence": "A restriction is documented.",
        "obligation": {
            "authority": "Publisher",
            "temporal_scope": "Current",
            "applicability": "All users",
            "independence": "Distinct origin",
        },
    }
    order["cases"][0]["component_proposal"] = proposal
    with pytest.raises(ValidationError, match="require all cases"):
        materialize(
            encoded(order | {"reuse_combined_first_pass": True}), tmp_path / "partial"
        )
    order["cases"][1]["component_proposal"] = proposal
    with pytest.raises(ValidationError, match="require all cases"):
        materialize(encoded(order), tmp_path / "no-first-pass")
    separate = tmp_path / "separate-first-pass"
    manifest = materialize(encoded(order | {"preparation_search_limit": 1}), separate)
    for trial in manifest["trials"]:
        allocation = BaselineAllocation.model_validate_json(
            (separate / trial["allocation_path"]).read_bytes()
        )
        assert allocation.preparation_search_limit == 1
        assert not allocation.reuse_combined_first_pass
    with pytest.raises(ValidationError, match="independent combined plan"):
        materialize(
            encoded(
                order
                | {"reuse_combined_first_pass": True, "reuse_combined_claim_plan": True}
            ),
            tmp_path / "mixed",
        )


def test_combined_server_refuses_component_only_mount(tmp_path, monkeypatch, capsys):
    from scripts import serve_m13_candidate

    (tmp_path / "component-proposals").mkdir()
    monkeypatch.setenv("API_KEY", "fixture")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "serve_m13_candidate",
            "--launch-dir",
            str(tmp_path),
            "--launch-sha256",
            "a" * 64,
            "--trial",
            "m13-000000000001-01",
            "--port",
            "8000",
        ],
    )
    with pytest.raises(SystemExit) as error:
        serve_m13_candidate.main()
    assert error.value.code == 2
    assert "component-only inputs must not be mounted" in capsys.readouterr().err
