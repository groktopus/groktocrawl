"""Verify the isolated scale-out benchmark shares the scraper credential."""

import subprocess
import sys
from io import BytesIO
from unittest.mock import Mock

import pytest
import yaml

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


def test_scaleout_host_probe_authenticates_with_compose_fixture_credential(
    monkeypatch, tmp_path
):
    token = "a" * 64
    token_file = tmp_path / "token"
    token_file.write_text(token)
    root = scraper_scaleout.ROOT
    overlay = (root / "tests/fixtures/compose.scaleout.yml").read_text()
    fixture = yaml.safe_load(overlay.replace("!reset null", "null"))["services"][
        "scraper-svc"
    ]
    for mount in fixture["volumes"]:
        source, target, _mode = mount.split(":")
        path = tmp_path / target.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(root / source)

    def exec_in_fixture(*args):
        return subprocess.check_output(
            [sys.executable, "-S", *args[6:]],
            cwd=tmp_path / fixture.get("working_dir", "/").lstrip("/"),
            env={"SCRAPER_SERVICE_TOKEN_FILE": str(token_file)},
            text=True,
            timeout=5,
        )

    run_compose = Mock(side_effect=exec_in_fixture)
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
    assert run_compose.call_args.args[:6] == (
        "exec",
        "-T",
        "--index",
        "1",
        "scraper-svc",
        "python",
    )
    fake_http.assert_called_once_with("127.0.0.1", 18091, timeout=30)
    assert connection.request.call_args.kwargs["headers"][SERVICE_AUTH_HEADER] == token
    connection.close.assert_called_once()
