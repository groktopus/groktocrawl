"""Tests for the groktocrawl CLI — crawl subcommand flags and error handling.

Covers:
- Client.crawl() parameter mapping to API
- cmd_crawl() handler behavior with new flags
- JSON output formatting
- Server-unreachable error handling
- Help text completeness
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from tests.outcome_governance import governed_skip

# ── Load the CLI script ──────────────────────────────────────────────────────

_CLI_PATH = Path(__file__).resolve().parents[2] / "groktocrawl"
if not _CLI_PATH.is_file():
    governed_skip(
        "groktocrawl CLI not found at project root",
        owner="repository-maintainer",
        issue="#502",
        classification="retained",
        environment="local checkout does not expose the root CLI",
        allow_module_level=True,
    )
_CLI_PATH = str(_CLI_PATH)

# Load the CLI module by executing it with a namespace dict
_cli_ns: dict = {}
with open(_CLI_PATH, encoding="utf-8") as f:
    _code = compile(f.read(), _CLI_PATH, "exec")
exec(_code, _cli_ns)


# ── Fixtures ─────────────────────────────────────────────────────────────────


@pytest.fixture
def client():
    """Create a Client instance with dry_run=False for testing."""
    client_cls = _cli_ns["Client"]
    return client_cls(server="http://test-server:8080", dry_run=False)


class TestDownload:
    @pytest.fixture
    def download(self, client, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        response = MagicMock(
            content=b"downloaded PDF", headers={"content-type": "application/pdf"}
        )
        request = MagicMock(return_value=response)
        monkeypatch.setattr("requests.get", request)

        def run(*, output=None, extract_text=False, dry_run=False):
            client.dry_run = dry_run
            _cli_ns["cmd_download"](
                client,
                Namespace(
                    url="https://example.com/report",
                    output=output,
                    extract_text=extract_text,
                ),
            )

        return run, request

    def test_creates_new_inferred_file(self, download):
        run, _ = download
        run()
        assert Path("report.pdf").read_bytes() == b"downloaded PDF"

    @pytest.mark.parametrize("symlink", [False, True])
    def test_existing_inferred_path_is_preserved(self, download, symlink, capsys):
        run, _ = download
        existing = Path("existing.pdf") if symlink else Path("report.pdf")
        existing.write_bytes(b"original PDF")
        if symlink:
            Path("report.pdf").symlink_to(existing)

        with pytest.raises(SystemExit) as error:
            run()

        assert error.value.code == 1
        assert "Output already exists" in capsys.readouterr().err
        assert existing.read_bytes() == b"original PDF"

    def test_explicit_output_can_replace_existing_file(self, download):
        run, _ = download
        output = Path("chosen.pdf")
        output.write_bytes(b"original PDF")
        run(output=str(output))
        assert output.read_bytes() == b"downloaded PDF"

    def test_dry_run_leaves_files_and_network_untouched(self, download):
        run, request = download
        run(dry_run=True)
        assert list(Path.cwd().iterdir()) == []
        request.assert_not_called()

    def test_derived_text_output_preserves_existing_file(self, download, monkeypatch):
        run, _ = download
        text_output = Path("report.txt")
        text_output.write_text("original text")
        page = SimpleNamespace(get_text=lambda: "extracted text")
        monkeypatch.setitem(
            sys.modules, "fitz", SimpleNamespace(open=lambda **_: [page])
        )

        run(extract_text=True)

        assert Path("report.pdf").read_bytes() == b"downloaded PDF"
        assert text_output.read_text() == "original text"


class TestPyramidSourceExport:
    """Pyramid mode must serialize the source bodies it claims to consult."""

    def test_writes_source_content_from_completed_agent_shape(self, tmp_path):
        write_pyramid = _cli_ns["_write_pyramid"]
        output = write_pyramid(
            str(tmp_path / "pyramid"),
            "Research topic",
            "Synthesis",
            ["https://example.com/article"],
            [],
            source_details=[
                {
                    "url": "https://example.com/article",
                    "source": "content-negotiation",
                    "char_count": 22,
                }
            ],
            source_contents={
                "https://example.com/article": "# Full source\n\nEvidence body."
            },
        )

        dossier = next((Path(output) / "03-dossiers").glob("consulted-*.md"))
        assert "# Full source" in dossier.read_text()
        assert "source: content-negotiation" in dossier.read_text()
        assert "char_count: 22" in dossier.read_text()
        assert "(no content available)" not in dossier.read_text()

    def test_preserves_synthesis_when_source_body_is_missing(self, tmp_path):
        write_pyramid = _cli_ns["_write_pyramid"]
        output = write_pyramid(
            str(tmp_path / "pyramid"),
            "Research topic",
            "Synthesis survives export.",
            ["https://example.com/article"],
            [],
            source_details=[
                {
                    "url": "https://example.com/article",
                    "source": "playwright",
                    "char_count": 120,
                    "evidence_coverage": {
                        "recovery": {
                            "status": "available",
                            "session_id": "session-fixture",
                            "ref_id": "agent_1",
                        }
                    },
                }
            ],
        )

        root_index = (Path(output) / "00-index.md").read_text()
        findings = (Path(output) / "01-summary/findings.md").read_text()
        dossier = next((Path(output) / "03-dossiers").glob("consulted-*.md"))
        dossier_text = dossier.read_text()
        assert "**Source content completeness:** partial " in root_index
        assert "(0/1 source bodies present; 1 missing)" in root_index
        assert "Synthesis survives export." in findings
        assert "content_status: missing" in dossier_text
        assert "did not include non-empty Markdown" in dossier_text
        assert "session-fixture" in dossier_text

    def test_checkpoint_is_durable_before_pyramid_transformation(
        self, tmp_path, monkeypatch
    ):
        cmd_agent = _cli_ns["cmd_agent"]
        output_dir = tmp_path / "pyramid"
        terminal = {
            "type": "done",
            "result": "Completed synthesis.",
            "sources": ["https://example.test/a"],
            "source_details": [],
            "source_contents": {},
        }
        response = MagicMock()
        response.iter_lines.return_value = [
            "data: " + json.dumps(terminal),
            "data: [DONE]",
        ]
        client = MagicMock()
        client.dry_run = False
        client.create_agent_stream.return_value = {"_stream": response}

        def assert_checkpoint_then_transform(**kwargs):
            checkpoint = output_dir / "00-terminal-response.json"
            assert checkpoint.is_file()
            assert (
                json.loads(checkpoint.read_text())["result"] == "Completed synthesis."
            )
            return str(output_dir)

        monkeypatch.setitem(_cli_ns, "_write_pyramid", assert_checkpoint_then_transform)
        args = type(
            "Args",
            (),
            {
                "prompt": "research topic",
                "urls": None,
                "sync": False,
                "no_poll": False,
                "pyramid": True,
                "output_dir": str(output_dir),
                "include_images": False,
                "search_type": "deep",
                "evidence_budget_chars": None,
            },
        )()

        cmd_agent(client, args)

        checkpoint = output_dir / "00-terminal-response.json"
        assert checkpoint.stat().st_mode & 0o777 == 0o600

    def test_acquisition_records_are_fsynced_and_failure_bundle_is_explicit(
        self, tmp_path
    ):
        initialize = _cli_ns["_initialize_pyramid_capture"]
        append = _cli_ns["_append_acquired_source"]
        write_pyramid = _cli_ns["_write_pyramid"]
        output = tmp_path / "pyramid"
        output.mkdir(mode=0o700)
        initialize(str(output), command="agent", query="research topic")
        append(
            str(output),
            query="research topic",
            event={
                "type": "source_scraped",
                "url": "https://example.test/source",
                "source": "fixture",
                "chars": 15,
                "markdown": "Acquired evidence",
            },
        )
        capture = output / "00-acquired-sources.jsonl"
        assert capture.stat().st_mode & 0o777 == 0o600
        captured = json.loads(capture.read_text().splitlines()[0])
        assert captured["markdown"] == "Acquired evidence"

        result = write_pyramid(
            str(output),
            "research topic",
            "Research failed before synthesis: LLM output truncated.",
            [{"url": captured["url"], "title": "fixture"}],
            [],
            source_contents={captured["url"]: captured["markdown"]},
            research_status="failed",
        )
        findings = (Path(result) / "01-summary/findings.md").read_text()
        dossier = next((Path(result) / "03-dossiers").glob("acquired-*.md"))
        assert "synthesis did not complete" in findings
        assert "Acquired evidence" in dossier.read_text()
        assert "acquired_not_synthesized" in dossier.read_text()

    def test_acquired_sources_with_same_title_keep_distinct_dossiers(self, tmp_path):
        write_pyramid = _cli_ns["_write_pyramid"]
        first_url = "https://example.test/first"
        second_url = "https://example.test/second"
        output = write_pyramid(
            str(tmp_path / "collision-pyramid"),
            "Research topic",
            "Research failed before synthesis.",
            [
                {"url": first_url, "title": "playwright", "source": "playwright"},
                {"url": second_url, "title": "playwright", "source": "playwright"},
            ],
            [],
            source_contents={
                first_url: "Evidence belonging only to the first URL.",
                second_url: "Evidence belonging only to the second URL.",
            },
            research_status="failed",
        )

        dossiers = list((Path(output) / "03-dossiers").glob("acquired-*.md"))
        assert len(dossiers) == 2
        dossier_text = [path.read_text() for path in dossiers]
        assert any(first_url in text and "first URL" in text for text in dossier_text)
        assert any(second_url in text and "second URL" in text for text in dossier_text)
        assert all("content_status: available" in text for text in dossier_text)

        index = (Path(output) / "03-dossiers/00-index.md").read_text()
        assert index.count("`acquired-") == 2

    def test_stream_failure_exports_sources_captured_before_synthesis(self, tmp_path):
        cmd_agent = _cli_ns["cmd_agent"]
        output_dir = tmp_path / "failed-pyramid"
        events = [
            {
                "type": "sources_pending",
                "sources": [
                    {
                        "url": "https://example.test/source",
                        "title": "Source title",
                        "relevance": "Relevant history",
                    }
                ],
            },
            {
                "type": "source_scraped",
                "url": "https://example.test/source",
                "source": "playwright",
                "chars": 16,
                "markdown": "Captured evidence",
            },
            {
                "type": "sources_pending",
                "sources": [
                    {
                        "url": "https://example.test/second-source",
                        "title": "Second source",
                        "relevance": "Additional context",
                    }
                ],
            },
            {
                "type": "error",
                "content": "LLM provider stopped before completing the response",
                "error_code": "LLM_OUTPUT_TRUNCATED",
                "details": {"finish_reason": "length", "refusal_present": False},
            },
        ]
        response = MagicMock()
        response.iter_lines.return_value = [
            "data: " + json.dumps(event) for event in events
        ]
        client = MagicMock()
        client.dry_run = False
        client.create_agent_stream.return_value = {"_stream": response}
        args = type(
            "Args",
            (),
            {
                "prompt": "research topic",
                "urls": None,
                "sync": False,
                "no_poll": False,
                "pyramid": True,
                "output_dir": str(output_dir),
                "include_images": False,
                "search_type": "deep",
                "evidence_budget_chars": None,
            },
        )()

        with pytest.raises(SystemExit) as caught:
            cmd_agent(client, args)

        assert caught.value.code == 1
        checkpoint = json.loads((output_dir / "00-terminal-response.json").read_text())
        assert checkpoint["errorCode"] == "LLM_OUTPUT_TRUNCATED"
        assert checkpoint["errorDetails"]["finish_reason"] == "length"
        assert checkpoint["search_results"][0]["title"] == "Source title"
        assert checkpoint["search_results"][1]["title"] == "Second source"
        assert checkpoint["acquired_source_count"] == 1
        assert checkpoint["acquired_sources_capture"] == "00-acquired-sources.jsonl"
        assert "source_contents" not in checkpoint
        assert (
            output_dir / "00-acquired-sources.jsonl"
        ).stat().st_mode & 0o777 == 0o600
        assert (
            "Captured evidence"
            in next((output_dir / "03-dossiers").glob("acquired-*.md")).read_text()
        )

    def test_client_requests_source_export_only_when_opted_in(self, client):
        calls = []

        def _fake_request(method, path, json_data=None, **kwargs):
            calls.append(json_data)
            return {"success": True, "id": "job-1"}

        client._request = _fake_request
        client.create_agent(prompt="topic", include_source_content=True, retry=True)
        client.create_agent(prompt="topic", retry=True)

        assert calls[0]["include_source_content"] is True
        assert "include_source_content" not in calls[1]


# ── Client.crawl() tests ─────────────────────────────────────────────────────


class TestClientAuthentication:
    """Tests for Client._request() authentication headers."""

    def test_namespaced_key_takes_precedence_and_sends_bearer_auth(
        self, client, monkeypatch
    ):
        """GROKTOCRAWL_API_KEY takes precedence over API_KEY."""
        monkeypatch.setenv("GROKTOCRAWL_API_KEY", "namespaced-test-key")
        monkeypatch.setenv("API_KEY", "fallback-test-key")

        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {"success": True}
        response.headers = {}
        response.url = "http://test-server:8080/v2/health"

        import requests as requests_module

        with patch.object(requests_module, "request", return_value=response) as request:
            client._request("GET", "/health")

        assert request.call_args.kwargs["headers"] == {
            "Authorization": "Bearer namespaced-test-key"
        }

    def test_no_key_sends_no_authorization_header(self, client, monkeypatch):
        """Client requests without configured credentials omit Authorization."""
        monkeypatch.delenv("GROKTOCRAWL_API_KEY", raising=False)
        monkeypatch.delenv("API_KEY", raising=False)

        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {"success": True}
        response.headers = {}
        response.url = "http://test-server:8080/v2/health"

        import requests as requests_module

        with patch.object(requests_module, "request", return_value=response) as request:
            client._request("GET", "/health")

        assert "Authorization" not in request.call_args.kwargs["headers"]


class TestSearchRetrievalContract:
    """Search retrieval mode is consistent for sync and streaming requests."""

    def test_search_parser_defines_retrieval_mode_for_streaming(self):
        parser = _cli_ns["make_parser"]()
        args = parser.parse_args(["search", "fixture", "--stream"])
        assert args.retrieval_mode == "keyword"

    def test_search_parser_accepts_explicit_retrieval_mode(self):
        parser = _cli_ns["make_parser"]()
        args = parser.parse_args(
            ["search", "fixture", "--stream", "--retrieval-mode", "hybrid"]
        )
        assert args.retrieval_mode == "hybrid"

    def test_sync_search_sends_retrieval_mode(self, client):
        with patch.object(client, "_request", return_value={"data": {}}) as request:
            client.search("fixture", retrieval_mode="semantic")
        assert request.call_args.kwargs["json_data"]["retrieval_mode"] == "semantic"

    def test_stream_search_uses_authenticated_retry_path(self, client):
        response = MagicMock()
        with patch.object(
            client, "_post_stream_with_retry", return_value=response
        ) as request:
            result = client.search_stream("fixture", retrieval_mode="vector")
        assert result == {"_stream": response}
        data = request.call_args.args[1]
        assert data["retrieval_mode"] == "vector"
        assert data["stream"] is True

    def test_api_error_preserves_structured_captcha_body(self, client):
        response = MagicMock()
        response.status_code = 502
        response.json.return_value = {
            "success": False,
            "error": "CAPTCHA challenge could not be resolved",
            "error_code": "CAPTCHA_UNRESOLVED",
            "details": {"provider": "recaptcha"},
        }
        response.headers = {}
        response.url = "http://test-server:8080/v2/scrape"

        import requests as requests_module

        with patch.object(requests_module, "request", return_value=response):
            with pytest.raises(_cli_ns["ApiError"]) as error:
                client._request(
                    "POST", "/scrape", json_data={"url": "https://example.test"}
                )

        assert error.value.status_code == 502
        assert error.value.body["error_code"] == "CAPTCHA_UNRESOLVED"

    def test_json_die_emits_structured_api_error(self, capsys):
        original_json = _cli_ns["JSON_OUTPUT"]
        _cli_ns["JSON_OUTPUT"] = True
        error = _cli_ns["ApiError"](
            "API error (502)",
            status_code=502,
            body={"error_code": "CAPTCHA_UNRESOLVED", "success": False},
        )
        try:
            with pytest.raises(SystemExit) as exit_info:
                _cli_ns["die"](error)
        finally:
            _cli_ns["JSON_OUTPUT"] = original_json

        assert exit_info.value.code == 1
        assert json.loads(capsys.readouterr().out)["error_code"] == "CAPTCHA_UNRESOLVED"

    def test_experimental_capabilities_uses_unversioned_route(self, client):
        """Experimental protocol discovery must not be sent under /v2."""
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {
            "protocol_version": "research/1",
            "implementation_stage": "contract_and_golden_traces",
            "recovery_mode": "not_advertised",
            "operations": {},
        }
        response.headers = {}
        response.url = "http://test-server:8080/experimental/research/v1/capabilities"

        import requests as requests_module

        with patch.object(requests_module, "request", return_value=response) as request:
            result = client.experimental_research_capabilities()

        assert result["protocol_version"] == "research/1"
        assert request.call_args.kwargs["url"].endswith(
            "/experimental/research/v1/capabilities"
        )

    def test_experimental_create_sends_idempotency_header(self, client):
        response = MagicMock()
        response.status_code = 202
        response.json.return_value = {"run_id": "run-1", "state": "accepted"}
        response.headers = {}
        response.url = "http://test-server:8080/experimental/research/v1/runs"

        import requests as requests_module

        with patch.object(requests_module, "request", return_value=response) as request:
            result = client.experimental_research_create(
                "objective", idempotency_key="stable-key"
            )

        assert result["run_id"] == "run-1"
        assert request.call_args.kwargs["headers"]["Idempotency-Key"] == "stable-key"

    def test_experimental_create_sends_source_scope(self, client):
        response = MagicMock()
        response.status_code = 202
        response.json.return_value = {"run_id": "run-1", "state": "accepted"}
        response.headers = {}
        response.url = "http://test-server:8080/experimental/research/v1/runs"

        import requests as requests_module

        with patch.object(requests_module, "request", return_value=response) as request:
            result = client.experimental_research_create(
                "objective",
                idempotency_key="stable-key",
                source_scope={
                    "mode": "seeds_only",
                    "seed_urls": [
                        "https://docs.python.org/3/tutorial/introduction.html"
                    ],
                },
            )

        assert result["run_id"] == "run-1"
        assert request.call_args.kwargs["json"]["source_scope"] == {
            "mode": "seeds_only",
            "seed_urls": ["https://docs.python.org/3/tutorial/introduction.html"],
        }


class TestClientCrawl:
    """Tests for Client.crawl() parameter mapping."""

    def test_basic_crawl_omits_limit_by_default(self, client):
        """Default crawl sends NO limit field (server rejects limit=0, #597 regression).

        The server-side CrawlRequest tightened ``limit`` to ``ge=1``; a
        serialized ``limit: 0`` sentinel therefore fails validation with
        HTTP 422. Omission means "unlimited" server-side.
        """

        def _fake_request(method, path, json_data=None, params=None, **kwargs):
            assert json_data["url"] == "http://example.com"
            assert "limit" not in json_data
            assert json_data["max_depth"] == 2
            return {"success": True, "id": "crawl-1234-uuid"}

        client._request = _fake_request
        result = client.crawl(url="http://example.com")
        assert result["id"] == "crawl-1234-uuid"

    def test_crawl_sends_explicit_limit(self, client):
        """An explicit --limit N is still sent as limit=N."""

        def _fake_request(method, path, json_data=None, params=None, **kwargs):
            assert json_data["limit"] == 25
            return {"success": True, "id": "job-limit-25"}

        client._request = _fake_request
        result = client.crawl(url="http://example.com", limit=25)
        assert result["id"] == "job-limit-25"

    def test_crawl_sends_include_paths(self, client):
        """include_paths is passed as include_paths."""

        def _fake_request(method, path, json_data=None, params=None, **kwargs):
            assert json_data["include_paths"] == ["/blog/*", "/docs/*"]
            return {"success": True, "id": "job-1"}

        client._request = _fake_request
        result = client.crawl(
            url="http://example.com",
            include_paths=["/blog/*", "/docs/*"],
        )
        assert result["id"] == "job-1"

    def test_crawl_sends_exclude_paths(self, client):
        """exclude_paths is passed as exclude_paths."""

        def _fake_request(method, path, json_data=None, params=None, **kwargs):
            assert json_data["exclude_paths"] == ["/admin/*"]
            return {"success": True, "id": "job-1"}

        client._request = _fake_request
        result = client.crawl(
            url="http://example.com",
            exclude_paths=["/admin/*"],
        )
        assert result["id"] == "job-1"

    def test_crawl_sends_max_pages(self, client):
        """max_pages is passed as max_pages."""

        def _fake_request(method, path, json_data=None, params=None, **kwargs):
            assert json_data["max_pages"] == 5
            return {"success": True, "id": "job-1"}

        client._request = _fake_request
        result = client.crawl(
            url="http://example.com",
            max_pages=5,
        )
        assert result["id"] == "job-1"

    def test_crawl_sends_max_depth(self, client):
        """max_depth is passed as max_depth."""

        def _fake_request(method, path, json_data=None, params=None, **kwargs):
            assert json_data["max_depth"] == 1
            return {"success": True, "id": "job-1"}

        client._request = _fake_request
        result = client.crawl(
            url="http://example.com",
            max_depth=1,
        )
        assert result["id"] == "job-1"

    def test_crawl_sends_ignore_query_parameters(self, client):
        """ignore_query_parameters=True sends ignore_query_parameters."""

        def _fake_request(method, path, json_data=None, params=None, **kwargs):
            assert json_data["ignore_query_parameters"] is True
            return {"success": True, "id": "job-1"}

        client._request = _fake_request
        result = client.crawl(
            url="http://example.com",
            ignore_query_parameters=True,
        )
        assert result["id"] == "job-1"

    def test_crawl_does_not_send_ignore_query_parameters_by_default(self, client):
        """ignore_query_parameters=False does not send the field."""

        def _fake_request(method, path, json_data=None, params=None, **kwargs):
            assert "ignore_query_parameters" not in json_data
            return {"success": True, "id": "job-1"}

        client._request = _fake_request
        result = client.crawl(
            url="http://example.com",
            ignore_query_parameters=False,
        )
        assert result["id"] == "job-1"

    def test_crawl_does_not_send_max_pages_when_none(self, client):
        """max_pages=None does not send max_pages."""

        def _fake_request(method, path, json_data=None, params=None, **kwargs):
            assert "max_pages" not in json_data
            return {"success": True, "id": "job-1"}

        client._request = _fake_request
        result = client.crawl(
            url="http://example.com",
            max_pages=None,
        )
        assert result["id"] == "job-1"

    def test_crawl_sends_both_limit_and_max_pages(self, client):
        """Both limit and max_pages can be sent together."""

        def _fake_request(method, path, json_data=None, params=None, **kwargs):
            assert json_data["limit"] == 50
            assert json_data["max_pages"] == 5
            return {"success": True, "id": "job-1"}

        client._request = _fake_request
        result = client.crawl(
            url="http://example.com",
            limit=50,
            max_pages=5,
        )
        assert result["id"] == "job-1"


# ── Default-invocation payload regression (PR #597 follow-up) ────────────────


class TestCrawlDefaultInvocationPayload:
    """The DEFAULT `groktocrawl crawl <url>` payload must carry no limit field.

    PR #597 tightened the server-side ``CrawlRequest.limit`` to ``ge=1``,
    but the CLI still serialized its historical ``limit=0`` sentinel, so
    the plain default invocation deterministically failed with HTTP 422
    INVALID_REQUEST. These tests drive the REAL parser + cmd_crawl +
    Client.crawl pipeline (not just Client.crawl in isolation) so a
    future sentinel reintroduction at any layer is caught.
    """

    def _run_default_crawl(self, monkeypatch):
        """Drive `crawl <url>` (no flags) through parser → cmd → client.

        Patches ``requests.request`` so the full CLI pipeline runs against
        a mocked HTTP transport, and returns the JSON body the CLI put on
        the wire. Uses ``--no-poll`` only to skip the polling loop; the
        crawl-creation request payload is unaffected by it.
        """
        captured: dict = {}

        def _fake_request(method, url=None, params=None, json=None, **kwargs):
            captured["method"] = method
            captured["url"] = url
            captured["json"] = json
            response = MagicMock()
            response.status_code = 200
            response.json.return_value = {"success": True, "id": "job-default-1"}
            response.headers = {}
            response.url = url
            return response

        monkeypatch.setattr("requests.request", _fake_request)

        make_parser = _cli_ns["make_parser"]
        cmd_crawl = _cli_ns["cmd_crawl"]
        client_cls = _cli_ns["Client"]
        parser = make_parser()
        args = parser.parse_args(["crawl", "http://example.com", "--no-poll"])
        client = client_cls(server="http://test-server:8080", dry_run=False)
        _capture_stdout(cmd_crawl, client, args)

        assert captured["method"] == "POST", f"expected POST, got {captured}"
        assert captured["url"].endswith("/v2/crawl"), captured["url"]
        payload = captured["json"]
        assert payload["url"] == "http://example.com"
        return payload

    def test_default_invocation_sends_no_limit_field(self, monkeypatch):
        """`groktocrawl crawl <url>` sends a payload WITHOUT 'limit'."""
        payload = self._run_default_crawl(monkeypatch)
        assert "limit" not in payload, (
            f"default invocation must not serialize limit; got {payload}"
        )

    def test_default_invocation_keeps_unlimited_semantics(self, monkeypatch):
        """No limit field means the server-side default: unlimited crawl."""
        payload = self._run_default_crawl(monkeypatch)
        assert payload["max_depth"] == 2
        assert "max_pages" not in payload
        assert "limit" not in payload

    def test_explicit_limit_flag_still_serialized(self, monkeypatch):
        """`groktocrawl crawl <url> --limit 3` still sends limit=3."""
        captured: dict = {}

        def _fake_request(method, url=None, params=None, json=None, **kwargs):
            captured["json"] = json
            response = MagicMock()
            response.status_code = 200
            response.json.return_value = {"success": True, "id": "job-limit-3"}
            response.headers = {}
            response.url = url
            return response

        monkeypatch.setattr("requests.request", _fake_request)

        make_parser = _cli_ns["make_parser"]
        cmd_crawl = _cli_ns["cmd_crawl"]
        client_cls = _cli_ns["Client"]
        parser = make_parser()
        args = parser.parse_args(
            ["crawl", "http://example.com", "--limit", "3", "--no-poll"]
        )
        client = client_cls(server="http://test-server:8080", dry_run=False)
        _capture_stdout(cmd_crawl, client, args)

        assert captured["json"]["limit"] == 3


# ── Connection error handling ────────────────────────────────────────────────


class TestConnectionErrorHandling:
    """Tests that connection errors produce clean messages without tracebacks."""

    def test_connection_error_is_caught_and_clean(self, client):
        """ConnectionError in _request raises ApiError with clean message."""
        api_error_cls = _cli_ns["ApiError"]
        with patch.object(
            client,
            "_request",
            side_effect=api_error_cls(
                "Cannot connect to http://test-server:8080: "
                "ConnectionRefusedError(61, 'Connection refused')\n"
                "  Is the server running? Set --server or GROKTOCRAWL_API_URL"
            ),
        ):
            with pytest.raises(api_error_cls) as exc_info:
                client.crawl(url="http://example.com")
            msg = str(exc_info.value)
            assert "Cannot connect" in msg
            assert "Is the server running" in msg
            assert "Traceback" not in msg

    def test_cmd_crawl_connection_error_exits_nonzero(self):
        """cmd_crawl exits non-zero with clean error message on connection error."""
        api_error_cls = _cli_ns["ApiError"]
        cmd_crawl = _cli_ns["cmd_crawl"]

        mock_args = MagicMock()
        mock_args.url = "http://example.com"
        mock_args.limit = 50
        mock_args.max_depth = 2
        mock_args.include_paths = None
        mock_args.exclude_paths = None
        mock_args.max_pages = None
        mock_args.ignore_query_parameters = False
        mock_args.no_poll = True
        mock_args.dry_run = False

        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.crawl.side_effect = api_error_cls(
            "Cannot connect to http://localhost:8080: Connection refused"
        )

        stderr = _capture_stderr(cmd_crawl, mock_client, mock_args)
        assert "Error:" in stderr
        assert "Cannot connect" in stderr
        assert "Traceback" not in stderr


# ── cmd_crawl handler tests ──────────────────────────────────────────────────


class TestCmdCrawl:
    """Tests for the cmd_crawl() handler function."""

    def test_cmd_crawl_sends_new_flags(self):
        """cmd_crawl passes max_pages and ignore_query_parameters to client.crawl()."""
        cmd_crawl = _cli_ns["cmd_crawl"]

        mock_args = MagicMock()
        mock_args.url = "http://example.com"
        mock_args.limit = 50
        mock_args.max_depth = 2
        mock_args.include_paths = None
        mock_args.exclude_paths = None
        mock_args.max_pages = 5
        mock_args.ignore_query_parameters = True
        mock_args.no_poll = True
        mock_args.dry_run = False
        mock_args.format = None

        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.crawl.return_value = {"success": True, "id": "job-1"}

        # With no_poll=True, cmd_crawl returns normally after printing job ID
        cmd_crawl(mock_client, mock_args)

        mock_client.crawl.assert_called_once_with(
            url="http://example.com",
            limit=50,
            max_depth=2,
            include_paths=None,
            exclude_paths=None,
            max_pages=5,
            ignore_query_parameters=True,
            retry=True,
        )

    def test_cmd_crawl_json_output(self):
        """cmd_crawl with JSON_OUTPUT produces valid JSON."""
        cmd_crawl = _cli_ns["cmd_crawl"]

        mock_args = MagicMock()
        mock_args.url = "http://example.com"
        mock_args.limit = 1
        mock_args.max_depth = 2
        mock_args.include_paths = None
        mock_args.exclude_paths = None
        mock_args.max_pages = None
        mock_args.ignore_query_parameters = False
        mock_args.dry_run = False
        mock_args.no_poll = False

        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.crawl.return_value = {"success": True, "id": "job-json-test"}
        mock_client.crawl_status.return_value = {
            "success": True,
            "status": "completed",
            "completed": 2,
            "total": 2,
            "data": [
                {"url": "http://example.com/page1", "markdown": "# Page 1"},
                {"url": "http://example.com/page2", "markdown": "# Page 2"},
            ],
            "outcomeSummary": {
                "discovered": 2,
                "retained": 2,
                "reason": "completed",
            },
        }

        original_json = _cli_ns["JSON_OUTPUT"]
        _cli_ns["JSON_OUTPUT"] = True
        try:
            stdout = _capture_stdout(cmd_crawl, mock_client, mock_args)
        finally:
            _cli_ns["JSON_OUTPUT"] = original_json

        output = stdout.strip()
        # Output should be valid JSON
        parsed = json.loads(output)
        assert parsed["job_id"] == "job-json-test"
        assert parsed["status"] == "completed"
        assert len(parsed["pages"]) == 2
        assert parsed["outcomeSummary"]["retained"] == 2

    def test_cmd_crawl_prints_zero_page_reason(self):
        """Human output explains a successful crawl that retained no pages."""
        cmd_crawl = _cli_ns["cmd_crawl"]
        mock_args = MagicMock(
            url="http://example.com",
            limit=1,
            max_depth=1,
            include_paths=None,
            exclude_paths=None,
            max_pages=None,
            ignore_query_parameters=False,
            dry_run=False,
            no_poll=False,
            format=None,
            download_images=False,
        )
        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.crawl.return_value = {"success": True, "id": "job-empty"}
        mock_client.crawl_status.return_value = {
            "status": "completed",
            "data": [],
            "outcomeSummary": {
                "discovered": 3,
                "retained": 0,
                "reason": "all_urls_filtered",
            },
        }

        stdout = _capture_stdout(cmd_crawl, mock_client, mock_args)

        assert "0 pages" in stdout
        assert "Outcome: all_urls_filtered" in stdout

    def test_cmd_crawl_polling_error_retry_limit(self):
        """cmd_crawl exits after max polling errors."""
        cmd_crawl = _cli_ns["cmd_crawl"]
        api_error_cls = _cli_ns["ApiError"]

        mock_args = MagicMock()
        mock_args.url = "http://example.com"
        mock_args.limit = 50
        mock_args.max_depth = 2
        mock_args.include_paths = None
        mock_args.exclude_paths = None
        mock_args.max_pages = None
        mock_args.ignore_query_parameters = False
        mock_args.dry_run = False
        mock_args.no_poll = False

        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.crawl.return_value = {"success": True, "id": "job-poll-err"}
        # All status checks fail
        mock_client.crawl_status.side_effect = api_error_cls(
            "Status check failed: connection lost"
        )

        stderr = _capture_stderr(cmd_crawl, mock_client, mock_args)
        assert "Lost connection" in stderr
        assert "Traceback" not in stderr


def _capture_stdout(func, *args, **kwargs):
    """Run func and capture stdout, returning the string."""
    from contextlib import redirect_stdout, suppress
    from io import StringIO

    buf = StringIO()
    with redirect_stdout(buf), suppress(SystemExit):
        func(*args, **kwargs)
    return buf.getvalue()


def _capture_stderr(func, *args, **kwargs):
    """Run func and capture stderr, returning the string."""
    from contextlib import redirect_stderr, suppress
    from io import StringIO

    buf = StringIO()
    with redirect_stderr(buf), suppress(SystemExit):
        func(*args, **kwargs)
    return buf.getvalue()


# ── Parser / help text tests ─────────────────────────────────────────────────


class TestCrawlParser:
    """Tests for the crawl subcommand argument parser."""

    def test_help_contains_crawl_flags(self):
        """crawl --help lists all flags including new ones."""
        make_parser = _cli_ns["make_parser"]
        parser = make_parser()

        from contextlib import redirect_stdout
        from io import StringIO

        stdout = StringIO()
        with pytest.raises(SystemExit):
            with redirect_stdout(stdout):
                parser.parse_args(["crawl", "--help"])
        help_text = stdout.getvalue()

        # Existing flags
        assert "--limit" in help_text
        assert "--max-depth" in help_text
        assert "--include-paths" in help_text
        assert "--exclude-paths" in help_text
        assert "--no-poll" in help_text

        # New flags
        assert "--max-pages" in help_text
        assert "--ignore-query-params" in help_text

    def test_parse_crawl_args_max_pages(self):
        """--max-pages is parsed correctly."""
        make_parser = _cli_ns["make_parser"]
        parser = make_parser()
        args = parser.parse_args(["crawl", "http://example.com", "--max-pages", "5"])
        assert args.max_pages == 5

    def test_parse_crawl_args_max_pages_default_none(self):
        """--max-pages defaults to None."""
        make_parser = _cli_ns["make_parser"]
        parser = make_parser()
        args = parser.parse_args(["crawl", "http://example.com"])
        assert args.max_pages is None

    def test_parse_crawl_args_ignore_query_params(self):
        """--ignore-query-params is parsed correctly."""
        make_parser = _cli_ns["make_parser"]
        parser = make_parser()
        args = parser.parse_args(
            ["crawl", "http://example.com", "--ignore-query-params"]
        )
        assert args.ignore_query_parameters is True

    def test_parse_crawl_args_ignore_query_params_default(self):
        """--ignore-query-params defaults to False."""
        make_parser = _cli_ns["make_parser"]
        parser = make_parser()
        args = parser.parse_args(["crawl", "http://example.com"])
        assert args.ignore_query_parameters is False

    def test_parse_crawl_args_include_paths(self):
        """--include-paths parses multiple path patterns."""
        make_parser = _cli_ns["make_parser"]
        parser = make_parser()
        args = parser.parse_args(
            [
                "crawl",
                "http://example.com",
                "--include-paths",
                "/blog/*",
                "/docs/*",
            ]
        )
        assert args.include_paths == ["/blog/*", "/docs/*"]

    def test_parse_crawl_args_exclude_paths(self):
        """--exclude-paths parses multiple path patterns."""
        make_parser = _cli_ns["make_parser"]
        parser = make_parser()
        args = parser.parse_args(
            [
                "crawl",
                "http://example.com",
                "--exclude-paths",
                "/admin/*",
            ]
        )
        assert args.exclude_paths == ["/admin/*"]

    def test_parse_crawl_args_max_depth(self):
        """--max-depth is parsed correctly."""
        make_parser = _cli_ns["make_parser"]
        parser = make_parser()
        args = parser.parse_args(["crawl", "http://example.com", "--max-depth", "1"])
        assert args.max_depth == 1

    def test_parse_crawl_args_limit(self):
        """--limit is parsed correctly."""
        make_parser = _cli_ns["make_parser"]
        parser = make_parser()
        args = parser.parse_args(["crawl", "http://example.com", "--limit", "10"])
        assert args.limit == 10

    def test_parse_crawl_args_limit_defaults_none(self):
        """--limit defaults to None (field omitted → unlimited server-side).

        The historical default was the 0 sentinel, which PR #597's
        server-side ``limit: ge=1`` validation turned into a guaranteed
        HTTP 422 on every plain `groktocrawl crawl <url>`.
        """
        make_parser = _cli_ns["make_parser"]
        parser = make_parser()
        args = parser.parse_args(["crawl", "http://example.com"])
        assert args.limit is None

    def test_crawl_help_does_not_claim_zero_is_unlimited(self):
        """crawl --help must not present limit=0 as the unlimited default."""
        parser = _cli_ns["make_parser"]()

        from contextlib import redirect_stdout
        from io import StringIO

        stdout = StringIO()
        with pytest.raises(SystemExit):
            with redirect_stdout(stdout):
                parser.parse_args(["crawl", "--help"])
        help_text = stdout.getvalue()
        assert "(default: unlimited)" not in help_text

    def test_global_help_shows_crawl(self):
        """Top-level --help lists the crawl subcommand."""
        make_parser = _cli_ns["make_parser"]
        parser = make_parser()

        from contextlib import redirect_stdout
        from io import StringIO

        stdout = StringIO()
        with pytest.raises(SystemExit):
            with redirect_stdout(stdout):
                parser.parse_args(["--help"])
        help_text = stdout.getvalue()
        assert "crawl" in help_text


# ── Subprocess integration tests ──────────────────────────────────────────────


class TestCLISubprocess:
    """Integration tests that run the CLI as a subprocess."""

    def test_help_shows_crawl_flags(self):
        """Running groktocrawl crawl --help shows all flags."""
        result = subprocess.run(
            [sys.executable, _CLI_PATH, "crawl", "--help"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0
        # Old flags
        assert "--limit" in result.stdout
        assert "--max-depth" in result.stdout
        assert "--include-paths" in result.stdout
        assert "--exclude-paths" in result.stdout
        assert "--no-poll" in result.stdout
        # New flags
        assert "--max-pages" in result.stdout
        assert "--ignore-query-params" in result.stdout

    def test_top_level_help_shows_crawl(self):
        """Top-level --help lists crawl command."""
        result = subprocess.run(
            [sys.executable, _CLI_PATH, "--help"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0
        assert "crawl" in result.stdout


# ── cmd_batch_scrape handler tests ────────────────────────────────────────────


class TestCmdBatchScrape:
    """Tests for the cmd_batch_scrape() handler function."""

    def test_default_shows_status(self):
        """cmd_batch_scrape calls batch_status() when no flag is given."""
        cmd_batch_scrape = _cli_ns["cmd_batch_scrape"]
        mock_args = MagicMock()
        mock_args.job_id = "batch-job-1"
        mock_args.cancel = False
        mock_args.errors = False
        mock_args.dry_run = False
        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.batch_status.return_value = {
            "success": True,
            "status": "completed",
            "completed": 3,
            "total": 3,
            "data": [
                {"url": "http://example.com/1", "markdown": "# Page 1"},
                {"url": "http://example.com/2", "markdown": "# Page 2"},
                {"url": "http://example.com/3", "markdown": "# Page 3"},
            ],
        }
        cmd_batch_scrape(mock_client, mock_args)
        mock_client.batch_status.assert_called_once_with("batch-job-1")

    def test_cancel_flag(self):
        """--cancel calls cancel_batch()."""
        cmd_batch_scrape = _cli_ns["cmd_batch_scrape"]
        mock_args = MagicMock()
        mock_args.job_id = "batch-job-2"
        mock_args.cancel = True
        mock_args.errors = False
        mock_args.dry_run = False
        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.cancel_batch.return_value = {"success": True}
        cmd_batch_scrape(mock_client, mock_args)
        mock_client.cancel_batch.assert_called_once_with("batch-job-2")
        mock_client.batch_status.assert_not_called()

    def test_errors_flag(self):
        """--errors calls batch_errors()."""
        cmd_batch_scrape = _cli_ns["cmd_batch_scrape"]
        mock_args = MagicMock()
        mock_args.job_id = "batch-job-3"
        mock_args.cancel = False
        mock_args.errors = True
        mock_args.dry_run = False
        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.batch_errors.return_value = {
            "success": True,
            "errors": [
                {"url": "http://example.com/bad", "error": "timeout"},
            ],
        }
        cmd_batch_scrape(mock_client, mock_args)
        mock_client.batch_errors.assert_called_once_with("batch-job-3")
        mock_client.batch_status.assert_not_called()

    def test_json_output(self):
        """JSON_OUTPUT=True produces valid JSON."""
        cmd_batch_scrape = _cli_ns["cmd_batch_scrape"]
        mock_args = MagicMock()
        mock_args.job_id = "batch-json-1"
        mock_args.cancel = False
        mock_args.errors = False
        mock_args.dry_run = False
        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.batch_status.return_value = {
            "success": True,
            "status": "completed",
            "completed": 2,
            "total": 2,
            "data": [
                {"url": "http://example.com/a", "markdown": "# A"},
                {"url": "http://example.com/b", "markdown": "# B"},
            ],
        }
        original_json = _cli_ns["JSON_OUTPUT"]
        _cli_ns["JSON_OUTPUT"] = True
        try:
            stdout = _capture_stdout(cmd_batch_scrape, mock_client, mock_args)
        finally:
            _cli_ns["JSON_OUTPUT"] = original_json
        output = stdout.strip()
        parsed = json.loads(output)
        assert parsed["status"] == "completed"
        assert parsed["completed"] == 2
        assert parsed["total"] == 2

    def test_api_error_handled(self):
        """ApiError in cmd_batch_scrape exits with clean error message."""
        cmd_batch_scrape = _cli_ns["cmd_batch_scrape"]
        api_error_cls = _cli_ns["ApiError"]
        mock_args = MagicMock()
        mock_args.job_id = "batch-err-1"
        mock_args.cancel = False
        mock_args.errors = False
        mock_args.dry_run = False
        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.batch_status.side_effect = api_error_cls(
            "Cannot connect to http://test-server:8080: Connection refused"
        )
        stderr = _capture_stderr(cmd_batch_scrape, mock_client, mock_args)
        assert "Error:" in stderr
        assert "Cannot connect" in stderr
        assert "Traceback" not in stderr


# ── Client.parse_upload_file / parse_with_upload_id tests ──────────────────────


class TestClientParseUpload:
    """Tests for direct and staged parse client requests."""

    def test_request_parse_upload_uses_authenticated_client_request(self, client):
        """Upload reservation uses the common authenticated request path."""
        with patch.object(
            client,
            "_request",
            return_value={"success": True, "upload_id": "reserved-1"},
        ) as request:
            result = client.request_parse_upload()

        request.assert_called_once_with("POST", "/parse/upload-url")
        assert result["upload_id"] == "reserved-1"

    def test_parse_file_sends_explicit_hosted_ocr_mode(self, client, tmp_path):
        """parse_file sends the opt-in OCR mode as multipart form data."""
        document = tmp_path / "scan.pdf"
        document.write_bytes(b"%PDF-1.4 fake scan")

        client.api_key = "parse-test-key"

        def _fake_post(url, files=None, data=None, headers=None, timeout=None):
            assert "/parse" in url
            assert files is not None
            assert data == {"ocr": "hosted"}
            assert headers == {"Authorization": "Bearer parse-test-key"}

            class FakeResp:
                status_code = 200

                def json(self):
                    return {
                        "success": True,
                        "data": {"markdown": "# Hosted scan"},
                    }

            return FakeResp()

        import requests as _requests_module

        with patch.object(_requests_module, "post", side_effect=_fake_post):
            result = client.parse_file(str(document), ocr="hosted")

        assert result["data"]["markdown"] == "# Hosted scan"

    def test_parse_upload_file_sends_correct_data(self, client):
        """parse_upload_file sends PUT with correct URL, headers, and body."""

        client.api_key = "parse-test-key"

        def _fake_put(url, data=None, headers=None, timeout=None):
            assert "/parse/upload/my-upload-1" in url
            assert headers["Content-Type"] == "application/pdf"
            # X-Filename should match the temp file's basename
            assert headers["X-Filename"].endswith(".pdf")
            assert headers["Authorization"] == "Bearer parse-test-key"
            assert data == b"fake pdf content"

            class FakeResp:
                status_code = 200

                def json(self):
                    return {"success": True, "upload_id": "my-upload-1"}

            return FakeResp()

        import requests as _requests_module

        with patch.object(_requests_module, "put", side_effect=_fake_put):
            import tempfile

            with tempfile.NamedTemporaryFile(
                suffix=".pdf", delete=False, mode="wb"
            ) as tmp:
                tmp.write(b"fake pdf content")
                tmp_path = tmp.name
            try:
                result = client.parse_upload_file("my-upload-1", tmp_path)
                assert result["success"] is True
                assert result["upload_id"] == "my-upload-1"
            finally:
                os.unlink(tmp_path)

    def test_parse_with_upload_id_sends_form_field(self, client):
        """parse_with_upload_id sends POST with upload_id in form data."""

        client.api_key = "parse-test-key"

        def _fake_post(url, data=None, headers=None, timeout=None):
            assert "/parse" in url
            assert data == {"upload_id": "my-upload-2"}
            assert headers == {"Authorization": "Bearer parse-test-key"}

            class FakeResp:
                status_code = 200

                def json(self):
                    return {
                        "success": True,
                        "data": {"markdown": "# Parsed content"},
                    }

            return FakeResp()

        import requests as _requests_module

        with patch.object(_requests_module, "post", side_effect=_fake_post):
            result = client.parse_with_upload_id("my-upload-2")
            assert result["success"] is True
            assert result["data"]["markdown"] == "# Parsed content"

    def test_parse_upload_file_dry_run(self, client):
        """parse_upload_file with dry_run returns preview dict."""
        client.dry_run = True
        result = client.parse_upload_file("dry-1", "/some/file.pdf")
        assert result["dry_run"] is True
        assert result["method"] == "PUT"
        assert result["file"] == "/some/file.pdf"
        assert "/parse/upload/dry-1" in result["url"]

    def test_parse_with_upload_id_dry_run(self, client):
        """parse_with_upload_id with dry_run returns preview dict."""
        client.dry_run = True
        result = client.parse_with_upload_id("dry-2")
        assert result["dry_run"] is True
        assert result["method"] == "POST"
        assert result["upload_id"] == "dry-2"

    def test_parse_upload_file_api_error(self, client):
        """parse_upload_file raises ApiError on 4xx response."""
        api_error_cls = _cli_ns["ApiError"]

        def _fake_put(url, data=None, headers=None, timeout=None):
            class FakeResp:
                status_code = 404

                def json(self):
                    return {"detail": "Upload not found"}

            return FakeResp()

        import requests as _requests_module

        with patch.object(_requests_module, "put", side_effect=_fake_put):
            import tempfile

            with tempfile.NamedTemporaryFile(delete=False) as tmp:
                tmp.write(b"test")
                tmp_path = tmp.name
            try:
                with pytest.raises(api_error_cls) as exc_info:
                    client.parse_upload_file("bad-1", tmp_path)
                assert "Upload not found" in str(exc_info.value)
            finally:
                os.unlink(tmp_path)

    def test_parse_with_upload_id_api_error(self, client):
        """parse_with_upload_id raises ApiError on 4xx response."""
        api_error_cls = _cli_ns["ApiError"]

        def _fake_post(url, data=None, headers=None, timeout=None):
            class FakeResp:
                status_code = 400

                def json(self):
                    return {"detail": "Invalid upload_id"}

            return FakeResp()

        import requests as _requests_module

        with patch.object(_requests_module, "post", side_effect=_fake_post):
            with pytest.raises(api_error_cls) as exc_info:
                client.parse_with_upload_id("bad-2")
            assert "Invalid upload_id" in str(exc_info.value)


# ── cmd_parse_upload handler tests ────────────────────────────────────────────


class TestCmdParseUpload:
    """Tests for the cmd_parse_upload() handler function."""

    def test_cmd_parse_upload_calls_client(self):
        """cmd_parse_upload calls parse_upload_file with correct args."""
        cmd_parse_upload = _cli_ns["cmd_parse_upload"]
        import tempfile

        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp.write(b"hello")
            tmp_path = tmp.name
        try:
            mock_args = MagicMock()
            mock_args.upload_id = "up-1"
            mock_args.file = tmp_path
            mock_args.dry_run = False
            mock_client = MagicMock()
            mock_client.dry_run = False
            mock_client.parse_upload_file.return_value = {
                "success": True,
                "upload_id": "up-1",
                "size": 5,
            }
            cmd_parse_upload(mock_client, mock_args)
            mock_client.parse_upload_file.assert_called_once_with("up-1", tmp_path)
        finally:
            os.unlink(tmp_path)

    def test_cmd_parse_upload_reserves_id_when_omitted(self):
        """parse-upload completes the public reservation and upload sequence."""
        cmd_parse_upload = _cli_ns["cmd_parse_upload"]
        import tempfile

        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp.write(b"hello")
            tmp_path = tmp.name
        try:
            mock_args = MagicMock(upload_id=None, file=tmp_path)
            mock_client = MagicMock(dry_run=False)
            mock_client.request_parse_upload.return_value = {
                "success": True,
                "upload_id": "reserved-1",
            }
            mock_client.parse_upload_file.return_value = {
                "status": "uploaded",
                "upload_id": "reserved-1",
            }

            cmd_parse_upload(mock_client, mock_args)

            mock_client.request_parse_upload.assert_called_once_with()
            mock_client.parse_upload_file.assert_called_once_with(
                "reserved-1", tmp_path
            )
        finally:
            os.unlink(tmp_path)

    def test_cmd_parse_upload_json_output(self):
        """cmd_parse_upload with JSON_OUTPUT produces valid JSON."""
        cmd_parse_upload = _cli_ns["cmd_parse_upload"]
        import tempfile

        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp.write(b"hello world")
            tmp_path = tmp.name
        try:
            mock_args = MagicMock()
            mock_args.upload_id = "up-json-1"
            mock_args.file = tmp_path
            mock_args.dry_run = False
            mock_client = MagicMock()
            mock_client.dry_run = False
            mock_client.parse_upload_file.return_value = {
                "success": True,
                "upload_id": "up-json-1",
                "size": 11,
            }
            original_json = _cli_ns["JSON_OUTPUT"]
            _cli_ns["JSON_OUTPUT"] = True
            try:
                stdout = _capture_stdout(cmd_parse_upload, mock_client, mock_args)
            finally:
                _cli_ns["JSON_OUTPUT"] = original_json
            parsed = json.loads(stdout.strip())
            assert parsed["success"] is True
            assert parsed["upload_id"] == "up-json-1"
        finally:
            os.unlink(tmp_path)

    def test_cmd_parse_upload_file_not_found(self):
        """cmd_parse_upload exits with error when file does not exist."""
        cmd_parse_upload = _cli_ns["cmd_parse_upload"]
        mock_args = MagicMock()
        mock_args.upload_id = "up-1"
        mock_args.file = "/nonexistent/file.pdf"
        mock_args.dry_run = False
        mock_client = MagicMock()
        mock_client.dry_run = False
        stderr = _capture_stderr(cmd_parse_upload, mock_client, mock_args)
        assert "File not found" in stderr
        assert "/nonexistent/file.pdf" in stderr

    def test_cmd_parse_upload_dry_run(self):
        """cmd_parse_upload with dry_run emits preview and returns."""
        cmd_parse_upload = _cli_ns["cmd_parse_upload"]
        mock_args = MagicMock()
        mock_args.upload_id = "dry-up-1"
        mock_args.file = "/some/file.pdf"
        mock_args.dry_run = True
        mock_client = MagicMock()
        mock_client.dry_run = True
        stdout = _capture_stdout(cmd_parse_upload, mock_client, mock_args)
        assert "dry-run" in stdout.lower() or "Would upload" in stdout

    def test_cmd_parse_upload_api_error(self):
        """cmd_parse_upload exits cleanly on ApiError."""
        cmd_parse_upload = _cli_ns["cmd_parse_upload"]
        api_error_cls = _cli_ns["ApiError"]
        import tempfile

        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp.write(b"test")
            tmp_path = tmp.name
        try:
            mock_args = MagicMock()
            mock_args.upload_id = "up-err-1"
            mock_args.file = tmp_path
            mock_args.dry_run = False
            mock_client = MagicMock()
            mock_client.dry_run = False
            mock_client.parse_upload_file.side_effect = api_error_cls(
                "Upload error (500): Internal server error"
            )
            stderr = _capture_stderr(cmd_parse_upload, mock_client, mock_args)
            assert "Error:" in stderr
            assert "Upload error" in stderr
            assert "Traceback" not in stderr
        finally:
            os.unlink(tmp_path)


# ── parse --upload-id flag tests ──────────────────────────────────────────────


class TestCmdParseWithUploadId:
    """Tests for the parse command with --upload-id flag."""

    def test_cmd_parse_with_upload_id_calls_client(self):
        """parse --upload-id calls parse_with_upload_id."""
        cmd_parse = _cli_ns["cmd_parse"]
        mock_args = MagicMock()
        mock_args.upload_id = "pu-1"
        mock_args.filepath = None
        mock_args.output = None
        mock_args.dry_run = False
        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.parse_with_upload_id.return_value = {
            "success": True,
            "data": {"markdown": "# Hello"},
        }
        stdout = _capture_stdout(cmd_parse, mock_client, mock_args)
        mock_client.parse_with_upload_id.assert_called_once_with("pu-1")
        assert "# Hello" in stdout

    def test_cmd_parse_with_upload_id_json_output(self):
        """parse --upload-id with JSON_OUTPUT produces valid JSON."""
        cmd_parse = _cli_ns["cmd_parse"]
        mock_args = MagicMock()
        mock_args.upload_id = "pu-json-1"
        mock_args.filepath = None
        mock_args.output = None
        mock_args.dry_run = False
        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.parse_with_upload_id.return_value = {
            "success": True,
            "data": {"markdown": "# Hi"},
        }
        original_json = _cli_ns["JSON_OUTPUT"]
        _cli_ns["JSON_OUTPUT"] = True
        try:
            stdout = _capture_stdout(cmd_parse, mock_client, mock_args)
        finally:
            _cli_ns["JSON_OUTPUT"] = original_json
        parsed = json.loads(stdout.strip())
        assert parsed["success"] is True
        assert parsed["data"]["markdown"] == "# Hi"

    def test_cmd_parse_with_upload_id_api_error(self):
        """parse --upload-id exits cleanly on ApiError."""
        cmd_parse = _cli_ns["cmd_parse"]
        api_error_cls = _cli_ns["ApiError"]
        mock_args = MagicMock()
        mock_args.upload_id = "pu-err-1"
        mock_args.filepath = None
        mock_args.output = None
        mock_args.dry_run = False
        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.parse_with_upload_id.side_effect = api_error_cls(
            "Parse error (404): Upload not found"
        )
        stderr = _capture_stderr(cmd_parse, mock_client, mock_args)
        assert "Error:" in stderr
        assert "Upload not found" in stderr
        assert "Traceback" not in stderr

    def test_cmd_parse_with_upload_id_dry_run(self):
        """parse --upload-id with dry_run emits preview."""
        cmd_parse = _cli_ns["cmd_parse"]
        mock_args = MagicMock()
        mock_args.upload_id = "pu-dry-1"
        mock_args.filepath = None
        mock_args.output = None
        mock_args.dry_run = True
        mock_client = MagicMock()
        mock_client.dry_run = True
        stdout = _capture_stdout(cmd_parse, mock_client, mock_args)
        assert "pu-dry-1" in stdout or "dry-run" in stdout.lower()

    def test_cmd_parse_warns_on_degraded_result(self):
        """A degraded parse surfaces its warning codes on stderr."""
        cmd_parse = _cli_ns["cmd_parse"]
        mock_args = MagicMock()
        mock_args.upload_id = "pu-degraded-1"
        mock_args.filepath = None
        mock_args.output = None
        mock_args.dry_run = False
        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.parse_with_upload_id.return_value = {
            "success": True,
            "data": {
                "markdown": "garbled scan text",
                "metadata": {
                    "degraded": True,
                    "warnings": ["low_ocr_confidence"],
                },
            },
        }
        stderr = _capture_stderr(cmd_parse, mock_client, mock_args)
        assert "degraded" in stderr
        assert "low_ocr_confidence" in stderr

    def test_cmd_parse_json_output_keeps_degraded_warning_in_payload(self):
        """--json leaves stderr clean; metadata carries the warning."""
        cmd_parse = _cli_ns["cmd_parse"]
        mock_args = MagicMock()
        mock_args.upload_id = "pu-degraded-json"
        mock_args.filepath = None
        mock_args.output = None
        mock_args.dry_run = False
        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.parse_with_upload_id.return_value = {
            "success": True,
            "data": {
                "markdown": "garbled scan text",
                "metadata": {
                    "degraded": True,
                    "warnings": ["low_ocr_confidence"],
                },
            },
        }
        original_json = _cli_ns["JSON_OUTPUT"]
        _cli_ns["JSON_OUTPUT"] = True
        try:
            stdout = _capture_stdout(cmd_parse, mock_client, mock_args)
            stderr = _capture_stderr(cmd_parse, mock_client, mock_args)
        finally:
            _cli_ns["JSON_OUTPUT"] = original_json
        assert "degraded" not in stderr
        assert json.loads(stdout.strip())["data"]["metadata"]["degraded"] is True


# ── parse-upload parser tests ─────────────────────────────────────────────────


class TestParseUploadParser:
    """Tests for the parse-upload subcommand argument parser."""

    def test_help_contains_parse_upload(self):
        """Top-level --help lists parse-upload command."""
        make_parser = _cli_ns["make_parser"]
        parser = make_parser()
        from contextlib import redirect_stdout
        from io import StringIO

        stdout = StringIO()
        with pytest.raises(SystemExit):
            with redirect_stdout(stdout):
                parser.parse_args(["--help"])
        help_text = stdout.getvalue()
        assert "parse-upload" in help_text

    def test_parse_upload_args(self):
        """parse-upload parses upload_id and --file correctly."""
        make_parser = _cli_ns["make_parser"]
        parser = make_parser()
        args = parser.parse_args(["parse-upload", "my-id", "--file", "/tmp/report.pdf"])
        assert args.upload_id == "my-id"
        assert args.file == "/tmp/report.pdf"
        assert args.command == "parse-upload"

    def test_parse_upload_id_is_optional(self):
        """parse-upload can ask the server to generate its upload ID."""
        parser = _cli_ns["make_parser"]()
        args = parser.parse_args(["parse-upload", "--file", "/tmp/report.pdf"])
        assert args.upload_id is None

    def test_parse_upload_file_required(self):
        """parse-upload --file is required."""
        make_parser = _cli_ns["make_parser"]
        parser = make_parser()
        from contextlib import redirect_stderr
        from io import StringIO

        stderr = StringIO()
        with pytest.raises(SystemExit):
            with redirect_stderr(stderr):
                parser.parse_args(["parse-upload", "my-id"])
        assert (
            "error" in stderr.getvalue().lower()
            or "required" in stderr.getvalue().lower()
        )

    def test_parse_with_upload_id_flag(self):
        """parse --upload-id is parsed correctly."""
        make_parser = _cli_ns["make_parser"]
        parser = make_parser()
        args = parser.parse_args(["parse", "--upload-id", "abc-123"])
        assert args.upload_id == "abc-123"
        assert args.filepath is None

    def test_parse_upload_id_help(self):
        """parse --help shows --upload-id flag."""
        make_parser = _cli_ns["make_parser"]
        parser = make_parser()
        from contextlib import redirect_stdout
        from io import StringIO

        stdout = StringIO()
        with pytest.raises(SystemExit):
            with redirect_stdout(stdout):
                parser.parse_args(["parse", "--help"])
        help_text = stdout.getvalue()
        assert "--upload-id" in help_text


# ── cmd_monitor: run handler tests ────────────────────────────────────────────


class TestCmdMonitorRun:
    """Tests for the monitor run subcommand handler."""

    def test_run_calls_run_monitor(self):
        """monitor run calls client.run_monitor() with the correct ID."""
        cmd_monitor = _cli_ns["cmd_monitor"]

        mock_args = MagicMock()
        mock_args.command_action = "run"
        mock_args.id = "mon-abc123"
        mock_args.dry_run = False

        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.run_monitor.return_value = {
            "success": True,
            "id": "mon-abc123",
            "monitor_type": "scrape",
            "url": "http://example.com",
            "schedule": "0 */6 * * *",
            "last_checked": "2026-06-27T12:00:00Z",
            "last_result": "changed",
        }

        cmd_monitor(mock_client, mock_args)

        mock_client.run_monitor.assert_called_once_with("mon-abc123")

    def test_run_json_output(self):
        """monitor run with JSON_OUTPUT produces valid JSON."""
        cmd_monitor = _cli_ns["cmd_monitor"]

        mock_args = MagicMock()
        mock_args.command_action = "run"
        mock_args.id = "mon-xyz789"
        mock_args.dry_run = False

        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.run_monitor.return_value = {
            "success": True,
            "id": "mon-xyz789",
            "monitor_type": "search",
            "search_config": {"query": "latest AI news"},
            "schedule": "0 */6 * * *",
            "last_checked": "2026-06-27T12:00:00Z",
            "last_result": "unchanged",
        }

        original_json = _cli_ns["JSON_OUTPUT"]
        _cli_ns["JSON_OUTPUT"] = True
        try:
            stdout = _capture_stdout(cmd_monitor, mock_client, mock_args)
        finally:
            _cli_ns["JSON_OUTPUT"] = original_json

        output = stdout.strip()
        parsed = json.loads(output)
        assert parsed["id"] == "mon-xyz789"
        assert parsed["monitor_type"] == "search"

    def test_run_api_error_handled(self):
        """ApiError in monitor run exits with clean error message."""
        cmd_monitor = _cli_ns["cmd_monitor"]
        api_error_cls = _cli_ns["ApiError"]

        mock_args = MagicMock()
        mock_args.command_action = "run"
        mock_args.id = "mon-err-1"
        mock_args.dry_run = False

        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.run_monitor.side_effect = api_error_cls(
            "Cannot connect to http://test-server:8080: Connection refused"
        )

        stderr = _capture_stderr(cmd_monitor, mock_client, mock_args)
        assert "Error:" in stderr
        assert "Cannot connect" in stderr
        assert "Traceback" not in stderr

    def test_run_dry_run(self):
        """Dry-run monitor run emits message without calling API."""
        cmd_monitor = _cli_ns["cmd_monitor"]

        mock_args = MagicMock()
        mock_args.command_action = "run"
        mock_args.id = "mon-dry-1"
        mock_args.dry_run = False

        mock_client = MagicMock()
        mock_client.dry_run = True

        cmd_monitor(mock_client, mock_args)


# ── Image support tests ──────────────────────────────────────────────────────


class TestImageSupport:
    """Tests for image format, download, and display features."""

    def test_scrape_format_includes_images(self):
        """scrape --format includes 'images' in choices."""
        scrape_parser = None
        for action in _cli_ns["make_parser"]()._actions:
            if getattr(action, "dest", "") == "command":
                for choice, subparser in getattr(action, "choices", {}).items():
                    if choice == "scrape":
                        scrape_parser = subparser
                        break
        assert scrape_parser is not None
        # Verify --format choice includes "images"
        for action in scrape_parser._actions:
            if "--format" in action.option_strings:
                assert "images" in action.choices
                break

    def test_crawl_format_flag_accepted(self):
        """crawl --format flag passes scrape_options to client's extra kwargs."""
        cmd_crawl = _cli_ns["cmd_crawl"]

        mock_args = MagicMock()
        mock_args.url = "http://example.com"
        mock_args.limit = 10
        mock_args.max_depth = 2
        mock_args.include_paths = None
        mock_args.exclude_paths = None
        mock_args.max_pages = None
        mock_args.ignore_query_parameters = False
        mock_args.no_poll = True
        mock_args.dry_run = False
        mock_args.format = ["markdown", "images"]

        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.crawl.return_value = {"success": True, "id": "img-job-1"}

        cmd_crawl(mock_client, mock_args)

        mock_client.crawl.assert_called_once_with(
            url="http://example.com",
            limit=10,
            max_depth=2,
            include_paths=None,
            exclude_paths=None,
            max_pages=None,
            ignore_query_parameters=False,
            scrape_options={"formats": ["markdown", "images"]},
            retry=True,
        )

    def test_scrape_with_images_display(self):
        """cmd_scrape displays images when data.images is present."""
        cmd_scrape = _cli_ns["cmd_scrape"]

        mock_args = MagicMock()
        mock_args.url = "http://example.com"
        mock_args.format = ["markdown", "images"]
        mock_args.only_main_content = True
        mock_args.timeout = 30000
        mock_args.contents = None
        mock_args.output = None
        mock_args.dry_run = False
        mock_args.download_images = False

        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.scrape.return_value = {
            "success": True,
            "data": {
                "markdown": "# Test Page\n\nContent here.",
                "images": [
                    {
                        "url": "https://example.com/img1.png",
                        "alt": "Test image",
                        "width": 800,
                        "height": 600,
                        "position": 1,
                    },
                    {
                        "url": "https://example.com/img2.jpg",
                        "alt": "",
                        "width": None,
                        "height": None,
                        "position": 2,
                    },
                ],
            },
        }

        stdout = _capture_stdout(cmd_scrape, mock_client, mock_args)
        assert "# Test Page" in stdout
        assert "Images found on page: 2" in stdout
        assert "Test image" in stdout

    def test_agent_include_images_flag(self):
        """agent --include-images passes include_images to create_agent_stream."""
        cmd_agent = _cli_ns["cmd_agent"]

        mock_args = MagicMock()
        mock_args.prompt = "research images"
        mock_args.urls = None
        mock_args.sync = False
        mock_args.no_poll = False
        mock_args.pyramid = False
        mock_args.output_dir = ""
        mock_args.include_images = True
        mock_args.search_type = "deep"

        # Mock a stream response that returns one "done" event
        mock_resp = MagicMock()
        mock_resp.iter_lines.return_value = [
            "data: "
            + json.dumps(
                {
                    "type": "done",
                    "result": "test result",
                    "sources": [],
                    "latency_ms": 100,
                }
            ),
            "data: [DONE]",
        ]

        mock_client = MagicMock()
        mock_client.dry_run = False
        mock_client.create_agent_stream.return_value = {"_stream": mock_resp}

        cmd_agent(mock_client, mock_args)

        mock_client.create_agent_stream.assert_called_once_with(
            prompt="research images",
            urls=None,
            include_images=True,
            search_type="deep",
            retry=True,
        )


def test_agent_json_stream_emits_one_result_with_sources(monkeypatch, capsys):
    cmd_agent = _cli_ns["cmd_agent"]
    events = [
        {
            "type": "sources",
            "sources": ["https://example.test/a", "https://example.test/b"],
        },
        {"type": "token", "content": "First "},
        {"type": "token", "content": "second."},
        {
            "type": "done",
            "result": "First second.",
            "evidence_coverage": {"selected": 2},
        },
    ]
    response = MagicMock()
    response.iter_lines.return_value = [
        "data: " + json.dumps(event) for event in events
    ] + ["data: [DONE]"]
    client = MagicMock()
    client.dry_run = False
    client.create_agent_stream.return_value = {"_stream": response}
    args = MagicMock()
    args.prompt = "question"
    args.urls = None
    args.sync = False
    args.no_poll = False
    args.pyramid = False
    args.output_dir = ""
    args.include_images = False
    args.search_type = "focused"

    monkeypatch.setitem(_cli_ns, "JSON_OUTPUT", True)
    cmd_agent(client, args)

    output = capsys.readouterr().out
    assert json.loads(output) == {
        "result": "First second.",
        "sources": ["https://example.test/a", "https://example.test/b"],
        "evidence_coverage": {"selected": 2},
    }


def test_agent_json_stream_error_exits_nonzero_with_json(monkeypatch, capsys):
    cmd_agent = _cli_ns["cmd_agent"]
    response = MagicMock()
    response.iter_lines.return_value = [
        "data: "
        + json.dumps(
            {
                "type": "error",
                "content": "provider unavailable",
                "classification": "non_retryable",
                "error_code": "LLM_OUTPUT_TRUNCATED",
                "details": {"finish_reason": "length", "refusal_present": False},
            }
        )
    ]
    client = MagicMock()
    client.dry_run = False
    client.create_agent_stream.return_value = {"_stream": response}
    args = MagicMock()
    args.prompt = "question"
    args.urls = None
    args.sync = False
    args.no_poll = False
    args.pyramid = False
    args.output_dir = ""
    args.include_images = False
    args.search_type = "focused"

    monkeypatch.setitem(_cli_ns, "JSON_OUTPUT", True)
    with pytest.raises(SystemExit) as exc:
        cmd_agent(client, args)

    assert exc.value.code == 1
    assert json.loads(capsys.readouterr().out) == {
        "success": False,
        "error": "provider unavailable",
        "classification": "non_retryable",
        "error_code": "LLM_OUTPUT_TRUNCATED",
        "details": {"finish_reason": "length", "refusal_present": False},
    }

    def test_search_type_images_in_choices(self):
        """search --search-type includes 'images' in choices."""
        make_parser = _cli_ns["make_parser"]
        parser = make_parser()
        search_parser = None
        for action in parser._actions:
            if getattr(action, "dest", "") == "command":
                choices = getattr(action, "choices", {})
                if "search" in choices:
                    search_parser = choices["search"]
                    break
        assert search_parser is not None
        for action in search_parser._actions:
            if "--search-type" in action.option_strings:
                assert "images" in action.choices
                break


def test_search_json_keeps_media_and_engine_attribution(monkeypatch):
    media = {
        "media_type": "video",
        "url": "https://example.org/video.mp4",
        "duration": 90,
    }
    row = {
        "url": "https://example.org/watch",
        "title": "Video",
        "media": media,
        "engines": ["brave", "videos"],
    }
    args = _cli_ns["make_parser"]().parse_args(["search", "fixture"])
    client = MagicMock()
    client.dry_run = False
    client.search.return_value = {"success": True, "data": {"web": [row]}}
    output = []
    monkeypatch.setitem(_cli_ns, "JSON_OUTPUT", True)
    monkeypatch.setitem(_cli_ns, "emit", lambda _text, data: output.append(data))
    _cli_ns["cmd_search"](client, args)
    assert output[0]["results"][0] == row


class TestDocumentWorkflowCLI:
    def test_query_passes_explicit_refs_model_and_evidence_budget(self, client, capsys):
        parser = _cli_ns["make_parser"]()
        args = parser.parse_args(
            [
                "document",
                "query",
                "session",
                "Compare sources",
                "--ref",
                "doc_fixture",
                "--ref",
                "ref_1_2",
                "--model",
                "fixture",
                "--evidence-budget-chars",
                "32000",
            ]
        )
        with patch.object(
            client, "_request", return_value={"answer": "fixture"}
        ) as request:
            _cli_ns["cmd_document"](client, args)
        assert request.call_args.args == ("POST", "/session/session/step")
        assert request.call_args.kwargs["json_data"]["params"] == {
            "question": "Compare sources",
            "ref_ids": ["doc_fixture", "ref_1_2"],
            "model": "fixture",
            "evidence_budget_chars": 32000,
        }

    def test_local_document_bytes_use_api_auth_and_display_basename(
        self, client, tmp_path
    ):
        filepath = tmp_path / "private-report.txt"
        filepath.write_bytes(b"Private local bytes")
        response = MagicMock(status_code=200)
        response.json.return_value = {"ref_id": "doc_fixture"}
        client.api_key = "fixture-key"
        with patch("requests.post", return_value=response) as post:
            assert (
                client.document_attach("session", str(filepath))["ref_id"]
                == "doc_fixture"
            )
        assert post.call_args.kwargs["files"]["file"] == (
            "private-report.txt",
            b"Private local bytes",
            "text/plain",
        )
        assert post.call_args.kwargs["headers"] == {
            "Authorization": "Bearer fixture-key"
        }
        assert post.call_args.args[0].endswith("/v2/session/session/documents")

    def test_document_dry_run_never_opens_local_file(self):
        client_cls = _cli_ns["Client"]
        result = client_cls(server="http://fixture", dry_run=True).document_attach(
            "session", "/nonexistent/private.pdf"
        )
        assert result["dry_run"] is True
        assert result["url"] == "http://fixture/v2/session/session/documents"

    def test_document_exact_span_and_lifecycle_actions(self, client):
        parser = _cli_ns["make_parser"]()
        for action, expected_method, suffix in (
            ("show", "GET", "/documents/doc_fixture"),
            ("detach", "DELETE", "/documents/doc_fixture"),
            ("export-session", "POST", "/export"),
            ("delete-session", "DELETE", ""),
        ):
            arguments = ["document", action, "session"]
            if action in {"show", "detach"}:
                arguments.append("doc_fixture")
            if action == "show":
                arguments += ["--start", "1", "--end", "4"]
            with patch.object(
                client, "_request", return_value={"success": True}
            ) as request:
                _cli_ns["cmd_document"](client, parser.parse_args(arguments))
            assert request.call_args.args == (
                expected_method,
                "/session/session" + suffix,
            )
            if action == "show":
                assert request.call_args.kwargs["params"] == {"start": 1, "end": 4}


def test_search_forwards_date_controls(client):
    parser = _cli_ns["make_parser"]()
    args = parser.parse_args(
        [
            "search",
            "paper",
            "--date-from",
            "2026-01-01",
            "--date-to",
            "2026-01-31",
            "--engines",
            "openalex",
        ]
    )
    assert args.date_from == "2026-01-01" and args.engines == ["openalex"]
    with patch.object(
        client,
        "_request",
        return_value={
            "success": True,
            "date_filter": _bounded_cli_receipt(),
            "data": {"web": []},
        },
    ) as request:
        client.search(
            "paper",
            date_from=args.date_from,
            date_to=args.date_to,
            engines=args.engines,
        )
    body = request.call_args.kwargs["json_data"]
    assert body["date_from"] == "2026-01-01"
    assert body["date_to"] == "2026-01-31"
    assert body["engines"] == ["openalex"]


def test_search_stream_rejects_bounds_before_dispatch(client):
    with patch.object(client, "_post_stream_with_retry") as request:
        with pytest.raises(_cli_ns["ApiError"]):
            client.search_stream("paper", date_from="2026-01-01", engines=["openalex"])
    request.assert_not_called()


def _bounded_cli_receipt():
    bounds = {"date_from": "2026-01-01", "date_to": "2026-01-31"}
    return {
        "requested": {**bounds, "time_range": None},
        "applied": bounds,
        "status": "enforced",
        "engines": ["openalex"],
        "enforced_by": ["upstream:openalex"],
        "reason": "audited",
        "warnings": [],
    }


@pytest.mark.parametrize(
    "response",
    [
        {"success": True, "error": None, "data": {"web": []}},
        {"success": True, "error": "legacy", "data": {"web": []}},
        {
            "success": True,
            "error": "failure",
            "date_filter": _bounded_cli_receipt(),
            "data": {"web": []},
        },
        {"success": True, "data": {"web": []}},
        {"success": True, "date_filter": {"status": "enforced"}, "data": {"web": []}},
        {
            "success": True,
            "date_filter": _bounded_cli_receipt(),
            "data": {"web": [{"publishedDate": "2025-01-01"}]},
        },
        {
            "success": True,
            "date_filter": _bounded_cli_receipt(),
            "data": {"web": [{"publishedDate": None}]},
        },
        {"success": False, "date_filter": _bounded_cli_receipt(), "data": {"web": []}},
        {
            "success": True,
            "date_filter": _bounded_cli_receipt() | {"status": "partially_enforced"},
            "data": {"web": []},
        },
        {
            "success": True,
            "date_filter": _bounded_cli_receipt() | {"requested": {}},
            "data": {"web": []},
        },
        {
            "success": True,
            "date_filter": _bounded_cli_receipt() | {"engines": ["brave"]},
            "data": {"web": []},
        },
        {
            "success": True,
            "date_filter": _bounded_cli_receipt() | {"warnings": "bad"},
            "data": {"web": []},
        },
        {
            "success": True,
            "date_filter": _bounded_cli_receipt() | {"reason": None},
            "data": {"web": []},
        },
        {
            "success": True,
            "date_filter": _bounded_cli_receipt(),
            "data": {"web": [{"publishedDate": "2026-02-30"}]},
        },
        {
            "success": True,
            "date_filter": _bounded_cli_receipt(),
            "data": {"web": [{"publishedDate": "2026-01-01", "engine": "brave"}]},
        },
    ],
)
def test_bounded_cli_rejects_unproven_old_agent(client, response):
    client._request = MagicMock(return_value=response)
    with pytest.raises(_cli_ns["ApiError"]):
        client.search(
            "paper", date_from="2026-01-01", date_to="2026-01-31", engines=["openalex"]
        )


def test_bounded_cli_accepts_empty_with_exact_proof(client):
    response = {
        "success": True,
        "date_filter": _bounded_cli_receipt(),
        "data": {"web": []},
    }
    client._request = MagicMock(return_value=response)
    assert (
        client.search(
            "paper", date_from="2026-01-01", date_to="2026-01-31", engines=["openalex"]
        )
        == response
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"date_from": "bad"},
        {"date_to": "2025-01-01"},
        {"engines": ["arxiv"]},
        {"search_type": "deep"},
        {"retrieval_mode": "vector"},
        {"time_range": "week"},
        {"contents": {}},
        {"scrape": True},
    ],
)
def test_bounded_cli_validates_before_dispatch(client, changes):
    client._request = MagicMock()
    with pytest.raises(_cli_ns["ApiError"]):
        client.search(
            "paper",
            **(
                {
                    "date_from": "2026-01-01",
                    "date_to": "2026-01-31",
                    "engines": ["openalex"],
                }
                | changes
            ),
        )
    client._request.assert_not_called()


def test_bounded_cli_command_exits_on_old_agent(client):
    args = _cli_ns["make_parser"]().parse_args(
        ["search", "paper", "--date-from", "2026-01-01", "--engines", "openalex"]
    )
    client._request = MagicMock(return_value={"success": True, "data": {"web": []}})
    with pytest.raises(SystemExit) as exc:
        _cli_ns["cmd_search"](client, args)
    assert exc.value.code != 0


@pytest.mark.parametrize(
    "bounds",
    [
        {"date_from": "2026-01-01", "date_to": None},
        {"date_from": None, "date_to": "2026-01-01"},
        {"date_from": "2026-01-01", "date_to": "2026-01-01"},
    ],
)
def test_bounded_cli_accepts_inclusive_one_sided_results(client, bounds):
    proof = _bounded_cli_receipt() | {
        "requested": {**bounds, "time_range": None},
        "applied": bounds,
    }
    response = {
        "success": True,
        "data": {"web": [{"publishedDate": "2026-01-01", "engine": "openalex"}]},
        "date_filter": proof,
    }
    client._request = MagicMock(return_value=response)
    assert client.search("paper", engines=["openalex"], **bounds) == response
