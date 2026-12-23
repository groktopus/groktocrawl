"""Verify the isolated scale-out benchmark shares the scraper credential."""

from io import BytesIO
from unittest.mock import Mock

import pytest

from benchmarks import scraper_scaleout
from common.service_auth import SERVICE_AUTH_HEADER
from tests.fixtures import scaleout_server


@pytest.mark.parametrize("presented", [None, "b" * 64, "a" * 64])
def test_scaleout_fixture_authenticates_before_acquisition(
    monkeypatch, tmp_path, presented
):
    token = tmp_path / "token"
    token.write_text("a" * 64)
    monkeypatch.setenv("SCRAPER_SERVICE_TOKEN_FILE", str(token))
    acquire = Mock()
    monkeypatch.setattr(scaleout_server.time, "sleep", acquire)
    handler = scaleout_server.Handler.__new__(scaleout_server.Handler)
    handler.headers = {"Content-Length": "2"}
    if presented is not None:
        handler.headers[SERVICE_AUTH_HEADER] = presented
    handler.rfile = BytesIO(b"{}")
    handler.respond = Mock()
    handler.do_POST()
    if presented == "a" * 64:
        acquire.assert_called_once()
        assert handler.respond.call_args.args[0]["success"] is True
    else:
        acquire.assert_not_called()
        assert handler.rfile.tell() == 0
        assert handler.respond.call_args.kwargs["status"] == 401


def test_scaleout_host_probe_authenticates_with_compose_fixture_credential(monkeypatch):
    token = "a" * 64
    run_compose = Mock(return_value=f"{token}\n")
    monkeypatch.setattr(scraper_scaleout, "compose", run_compose)
    connection = Mock()
    body = BytesIO(b'{"backend":"fixture-scraper"}')
    body.status = 200
    connection.getresponse.return_value = body
    fake_http = Mock(return_value=connection)
    monkeypatch.setattr(scraper_scaleout.http.client, "HTTPConnection", fake_http)
    monkeypatch.setenv("SCRAPER_HOST_PORT", "18091")

    credential = scraper_scaleout.fixture_credential()
    _, backend = scraper_scaleout.request(credential)

    assert backend == "fixture-scraper"
    assert run_compose.call_args.args[:5] == (
        "exec",
        "-T",
        "--index",
        "1",
        "scraper-svc",
    )
    fake_http.assert_called_once_with("127.0.0.1", 18091, timeout=30)
    assert connection.request.call_args.kwargs["headers"][SERVICE_AUTH_HEADER] == token
    connection.close.assert_called_once()
