import json
from uuid import uuid4

import pytest
from agent.outputs.artifacts import PrivateDownload
from agent.outputs.config import load_configuration
from agent.outputs.service import OutputService


def test_private_file_publication(tmp_path):
    adapter = PrivateDownload("local", tmp_path / "exports", 4)
    identity = uuid4()
    ref = adapter.store(identity, b"test")
    assert ref == adapter.store(identity, b"test")
    with adapter.open_verified(ref) as stream:
        assert stream.read() == b"test"
    with pytest.raises(OSError, match="integrity"):
        adapter.store(identity, b"else")
    with pytest.raises(OSError, match="quota"):
        adapter.store(uuid4(), b"x")
    adapter.remove(identity)
    with pytest.raises(FileNotFoundError):
        adapter.open_verified(ref)
    adapter.directory.chmod(0o755)
    with pytest.raises(PermissionError):
        adapter.store(uuid4(), b"test")


def test_output_separation(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_OUTPUT", "fixture")
    raw = {
        "artifact_destination": {
            "type": "private_download",
            "name": "local",
            "directory": str(tmp_path),
        },
        "destinations": [
            {
                "type": "lightrag",
                "name": "index",
                "url": "https://example.org",
                "api_key_env": "TEST_OUTPUT",
            }
        ],
        "default_destinations": ["index"],
    }
    service = OutputService("redis://localhost", json.dumps(raw))
    assert service.artifact_destination.name == "local"
    assert [item.name for item in service.targets(service.defaults, "synthesis")] == [
        "index"
    ]
    with pytest.raises(ValueError, match="unsupported"):
        service.targets(service.defaults, "zip")
    with pytest.raises(ValueError, match="unknown"):
        load_configuration(json.dumps({**raw, "default_destinations": ["local"]}))
    with pytest.raises(ValueError, match="artifact_destination"):
        load_configuration(
            json.dumps({**raw, "artifact_destination": raw["destinations"][0]})
        )
    raw["destinations"][0]["content"] = {"zip": True}
    with pytest.raises(ValueError, match="content"):
        load_configuration(json.dumps(raw))
