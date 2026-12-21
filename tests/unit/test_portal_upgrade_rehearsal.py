"""Test the upgrade harness inputs without a Docker daemon."""

import json
from hashlib import sha256
from io import BytesIO
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from scripts import rehearse_portal_upgrade as rehearsal
from scripts.portal_upgrade_browser import assert_archive
from scripts.portal_upgrade_provider import complete


def test_candidate_requires_both_immutable_release_indexes(tmp_path):
    agent = "sha256:" + "1" * 64
    portal = "sha256:" + "2" * 64
    (tmp_path / "agent-svc").write_text(agent + "\n")
    with pytest.raises(FileNotFoundError):
        rehearsal.resolve_candidate(tmp_path)
    (tmp_path / "portal-svc").write_text("stable")
    with pytest.raises(ValueError, match="Invalid release index"):
        rehearsal.resolve_candidate(tmp_path)
    (tmp_path / "portal-svc").write_text(portal)
    assert rehearsal.resolve_candidate(tmp_path) == {
        "agent-svc": rehearsal.REGISTRY["agent-svc"] + "@" + agent,
        "portal-svc": rehearsal.REGISTRY["portal-svc"] + "@" + portal,
    }


def test_stock_harness_configures_only_local_providers():
    stock = rehearsal.provider_environment(False, False, None)
    assert stock == {
        "SEARXNG_URL": "http://upgrade-provider:8090",
        "SCRAPER_URL": "http://upgrade-provider:8090",
        "LLM_BASE_URL": "http://upgrade-provider:8090/v1",
        "LLM_MODEL": "upgrade-rehearsal",
    }
    old = rehearsal.provider_environment(True, True, "/fixture/password")
    upgraded = rehearsal.provider_environment(True, False, "/fixture/password")
    assert old["DURABLE_RESEARCH_POSTGRES_PASSWORD_FILE"] == "/fixture/password"
    assert old["FEATURE_EXPERIMENTAL_RESEARCH_DURABLE"] == "true"
    assert old.pop("LLM_API_KEY") == "upgrade-rehearsal"
    assert upgraded == {
        **old,
        "PORTAL_AGENT_API_KEY_FILE": "/run/upgrade-fixtures/agent-api-key",
    }


def test_compose_does_not_start_unspecified_dependencies(tmp_path):
    docker = Mock()
    stack = rehearsal.Compose("portal-upgrade-test", tmp_path, docker)
    stack.up("agent-svc", "portal-svc")
    docker.assert_called_once_with(
        "compose",
        "-p",
        "portal-upgrade-test",
        "--project-directory",
        str(tmp_path),
        "--env-file",
        str(tmp_path / ".env"),
        "-f",
        str(tmp_path / "docker-compose.yml"),
        "-f",
        str(tmp_path / "rehearsal.yml"),
        "up",
        "-d",
        "--no-build",
        "--no-deps",
        "--wait",
        "--wait-timeout",
        "180",
        "agent-svc",
        "portal-svc",
    )
    docker.return_value = "0.0.0.0:12345\n"
    with pytest.raises(RuntimeError, match="Unexpected published address"):
        stack.port("portal-svc", 8081)


def test_provider_fixture_supports_both_model_protocols():
    assert complete([{"content": "Use the reference schedule"}]).endswith("[1].")
    constructed = complete(
        [
            {"content": "Build a checked answer"},
            {
                "content": json.dumps(
                    {
                        "objective": rehearsal.QUESTION,
                        "sources": [{"lines": [{"text": "A synthetic source."}]}],
                    }
                )
            },
        ]
    )
    assert constructed["schema_version"] == "research-construction/4"
    assert constructed["claims"][0]["supported_by"] == [1]
    assert "A synthetic source." in constructed["claims"][0]["text"]


def test_research_failure_reports_code_without_returning_server_message():
    browser = Mock()
    browser.json.side_effect = [
        {"run_id": "fixture"},
        {
            "state": "failed",
            "error": {"code": "outcome_unknown", "message": "private provider details"},
        },
    ]
    with pytest.raises(
        RuntimeError, match=r"legacy research run reached failed \(outcome_unknown\)"
    ) as error:
        rehearsal.complete(browser, rehearsal.NATIVE, "fixture")
    assert "private" not in str(error.value)


def test_failure_diagnostics_select_only_safe_fields():
    compose = Mock(
        side_effect=[
            '{"model": 2, "capture": 1, "unexpected": "private provider details"}',
            json.dumps(
                {
                    "Service": "agent-svc",
                    "State": "running",
                    "Health": "unhealthy",
                    "ExitCode": 0,
                    "Command": "private command line",
                }
            ),
        ]
    )
    report = {}
    rehearsal.failure_diagnostics(compose, report)
    assert report == {
        "provider_requests_at_failure": {
            "search": 0,
            "capture": 1,
            "model": 2,
            "invalid_model_request": 0,
        },
        "services_at_failure": {
            "agent-svc": {"state": "running", "health": "unhealthy", "exit_code": 0}
        },
    }


def test_download_requires_exact_copy_and_resolvable_archived_citations():
    copy = b"Nine [1].\n"
    files = {
        "research.md": copy,
        "index.html": b"<a href='sources/0001/index.html'>Read source</a>",
        "sources/0001/index.html": b"<p>Nine.</p>",
        "manifest.json": json.dumps(
            {
                "scope": "whole_run",
                "completeness": "complete",
                "research": {
                    "run_id": "fixture",
                    "citations": [{"snapshot_id": "source-1"}],
                },
                "snapshot_paths": {"source-1": "sources/0001/index.html"},
            }
        ).encode(),
    }
    buffer = BytesIO()
    checksums = "".join(
        f"{sha256(data).hexdigest()}  {name}\n" for name, data in files.items()
    )
    with ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        archive.writestr("checksums.sha256", checksums)
    assert_archive(buffer.getvalue(), copy, "fixture")
    with pytest.raises(AssertionError):
        assert_archive(buffer.getvalue(), b"altered", "fixture")
